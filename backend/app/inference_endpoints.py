"""Durable managed inference aliases backed by the station model registry."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.db import utcnow
from app.models import InferenceEndpoint, ModelDefinition, ModelFile, Setting
from app.registered_embeddings import frozen as freeze_embedding

ENABLED_KEY = "inference.enabled"
ALIAS_PATTERN = r"^[a-z0-9][a-z0-9-]{0,98}[a-z0-9]$|^[a-z0-9]$"
Alias = Annotated[str, Field(pattern=ALIAS_PATTERN, max_length=100)]
DeviceIdentity = Annotated[str, Field(min_length=1, max_length=128)]


class QueuePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    depth: int = Field(default=4, ge=0, le=64)
    wait_seconds: int = Field(default=90, ge=1, le=300)
    inference_seconds: int = Field(default=180, ge=1, le=900)


class ChatProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["chat"] = "chat"
    context_size: int = Field(default=4096, ge=512, le=262144, multiple_of=256)
    max_output_tokens: int = Field(default=1024, ge=1)
    execution: Literal["cuda", "cpu"] = "cuda"
    cache_type: Literal["f16", "q8_0"] = "f16"
    device_identities: tuple[DeviceIdentity, ...] = Field(default=(), strict=False)
    placement: Literal["dynamic", "reserved"] = "dynamic"
    priority: Literal["normal", "interactive"] = "interactive"
    idle_timeout_seconds: int = Field(default=300, ge=0, le=3600)
    residency: Literal["ordinary", "prefer_warm"] = "ordinary"
    vision: bool = False
    local_only: Literal[True] = True
    # The owned llama.cpp adapter currently starts exactly one inference slot.
    max_concurrent_requests: Literal[1] = 1

    @model_validator(mode="after")
    def validate_policy(self):
        if self.max_output_tokens >= self.context_size:
            raise ValueError("Maximum output must leave room for input within the context window")
        if len(set(self.device_identities)) != len(self.device_identities):
            raise ValueError("Device identities must be distinct")
        if self.execution == "cpu" and (
            self.device_identities or self.placement == "reserved" or self.vision
        ):
            raise ValueError("The supported CPU profiles do not accept CUDA reservations or vision")
        if self.placement == "reserved" and not self.device_identities:
            raise ValueError("Choose the devices to reserve")
        return self


class EmbeddingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["embedding"]
    local_only: Literal[True] = True


class EndpointChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    model_definition_id: UUID
    enabled: Annotated[bool, Field(strict=True)] = False
    profile: Annotated[ChatProfile | EmbeddingProfile, Field(discriminator="kind")]
    queue: QueuePolicy = Field(default_factory=QueuePolicy)


class EndpointCreate(EndpointChange):
    alias: Alias


class EndpointUpdate(EndpointChange):
    expected_revision: int = Field(ge=1, strict=True)


def enabled(session):
    setting = session.get(Setting, ENABLED_KEY)
    return setting is not None and setting.value.get("enabled") is True


def endpoint_config(endpoint):
    return EndpointChange.model_validate(
        {
            **endpoint.configuration,
            "name": endpoint.name,
            "model_definition_id": endpoint.model_definition_id,
            "enabled": endpoint.enabled,
        }
    )


def model_source(session, config):
    """Resolve installed models through existing definitions without accepting paths."""
    from app.llama import LoadModel, loadable_model, vision_projector
    from app.model_definitions import preset_of
    from app.model_selection import definition_id

    definition = session.get(ModelDefinition, str(config.model_definition_id))
    if definition is None or definition.status == "removed":
        raise HTTPException(422, "Choose an installed model definition from the model registry")
    if isinstance(config.profile, EmbeddingProfile):
        return definition, freeze_embedding(session, definition.id)
    file = session.get(ModelFile, definition.file_id) if definition.file_id else None
    if not loadable_model(file):
        raise HTTPException(422, "This definition does not reference an available language-model GGUF")
    profile = config.profile
    if profile.execution == "cpu":
        preset = preset_of(definition)
        if not preset.get("runtime_profile") or not file.relative_path:
            raise HTTPException(422, "Choose a prepared, app-owned CPU model")
        if (
            preset.get("context_size") != profile.context_size
            or preset.get("cache_type") != profile.cache_type
        ):
            raise HTTPException(422, "Use the context and cache type configured for the prepared CPU model")
        return definition, LoadModel.model_validate(
            {**preset, "model_file_id": file.id, "model_definition_id": definition_id(definition)}
        )
    projector = vision_projector(session, file) if profile.vision else None
    if profile.vision and projector is None:
        raise HTTPException(422, "Install this model's supported vision companion before enabling vision")
    return definition, (file, projector)


def save(session, config: EndpointCreate | EndpointUpdate, *, endpoint=None):
    from app.inference_resources import validate_reservation

    model_source(session, config)
    if config.enabled:
        validate_reservation(session, config.profile, endpoint.id if endpoint else None)
    if endpoint is None:
        if not isinstance(config, EndpointCreate):
            raise TypeError("Endpoint creation requires an alias")
        if session.scalar(select(InferenceEndpoint.id).where(InferenceEndpoint.alias == config.alias)):
            raise HTTPException(409, "This alias is already registered")
        endpoint = InferenceEndpoint(alias=config.alias, revision=1)
        session.add(endpoint)
    else:
        if endpoint.archived_at is not None:
            raise HTTPException(404, "Managed endpoint does not exist")
        if not isinstance(config, EndpointUpdate) or endpoint.revision != config.expected_revision:
            raise HTTPException(409, "Endpoint configuration has changed. Reload it before saving.")
        endpoint.revision += 1
    endpoint.name = config.name
    endpoint.model_definition_id = str(config.model_definition_id)
    endpoint.enabled = config.enabled
    endpoint.configuration = config.model_dump(mode="json", include={"profile", "queue"})
    endpoint.updated_at = utcnow()
    session.flush()
    return endpoint


def archive(endpoint, expected_revision):
    if endpoint.archived_at is not None:
        raise HTTPException(404, "Managed endpoint does not exist")
    if endpoint.revision != expected_revision:
        raise HTTPException(409, "Endpoint configuration has changed. Reload it before deleting.")
    endpoint.enabled = False
    endpoint.revision += 1
    endpoint.archived_at = endpoint.updated_at = utcnow()
