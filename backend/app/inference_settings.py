"""Browser-authenticated administration for the managed inference gateway."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import inference_credentials as credentials
from app import inference_endpoints as endpoints
from app.config import get_settings
from app.db import control_session_scope, read_projection, utcnow
from app.mcp_credentials import SwitchBody, audit, rotate
from app.mcp_settings import actor
from app.models import (
    InferenceEndpoint,
    InferenceRequest,
    ModelDefinition,
    ModelFile,
    RuntimeInstance,
    Setting,
    User,
)
from app.private_access import access_origins

router = APIRouter(prefix="/api/inference", tags=["Managed inference settings"])
DB = Annotated[Session, Depends(control_session_scope, scope="function")]


class CredentialCreate(credentials.CredentialCreate):
    owner_id: UUID | None = None


def administrator(session, request):
    owner_id, admin, binding = actor(session, request, mutate=True)
    if not admin:
        raise HTTPException(403, "Administrator access required")
    return owner_id, binding


def describe_endpoint(row):
    return {
        "id": row.id,
        "alias": row.alias,
        "name": row.name,
        "model_definition_id": row.model_definition_id,
        "enabled": row.enabled,
        "revision": row.revision,
        **row.configuration,
    }


@router.get("/settings")
def settings(request: Request, response: Response, session: DB):
    read_projection(session)
    owner_id, admin, binding = actor(session, request)
    response.headers["Cache-Control"] = "no-store"
    owner = session.get(User, owner_id) if owner_id else None
    authorized = owner is not None or binding is not None
    rows = (
        list(
            session.scalars(
                credentials.credentials_for(owner_id)
                .order_by(credentials.IntegrationCredential.created_at.desc())
                .limit(100)
            )
        )
        if authorized
        else []
    )
    grants = [credentials.describe(session, row, owner=owner, binding=binding) for row in rows]
    aliases = select(InferenceEndpoint).where(InferenceEndpoint.archived_at.is_(None))
    if not admin:
        aliases = aliases.where(
            InferenceEndpoint.id.in_(
                {
                    item
                    for row in grants
                    for item in row["endpoint_ids"]
                    if not (row["revoked_at"] or row["expired"] or row["requires_rotation"])
                }
            )
        )
    mode = get_settings()
    return {
        "enabled": authorized and endpoints.enabled(session),
        "can_manage_endpoints": admin,
        "loopback_base_url": None if mode.lan_host else f"http://127.0.0.1:{mode.port}/v1",
        "private_base_urls": sorted(
            f"{origin}/v1" for origin in access_origins(session) if origin.startswith("https://")
        ),
        "endpoints": [
            describe_endpoint(row) for row in session.scalars(aliases.order_by(InferenceEndpoint.alias))
        ],
        "credentials": grants,
        "requests": [
            {
                "id": item.id,
                "alias": alias,
                "state": item.state,
                "kind": item.kind,
                "revision": item.endpoint_revision,
                "created_at": item.created_at,
                "finished_at": item.finished_at,
                "error_code": item.error_code,
                "statistics": item.statistics,
                "runtime": (
                    {
                        "id": runtime.id,
                        "status": runtime.status,
                        "devices": runtime.metadata_json.get("gpus", []),
                    }
                    if runtime is not None
                    else None
                ),
            }
            for item, alias, runtime in session.execute(
                select(InferenceRequest, InferenceEndpoint.alias, RuntimeInstance)
                .join(InferenceEndpoint, InferenceEndpoint.id == InferenceRequest.endpoint_id)
                .outerjoin(RuntimeInstance, RuntimeInstance.id == InferenceRequest.runtime_id)
                .where(InferenceRequest.credential_id.in_([row.id for row in rows]))
                .order_by(
                    InferenceRequest.state.in_(("queued", "active", "draining")).desc(),
                    InferenceRequest.created_at.desc(),
                )
                .limit(25)
            )
        ],
    }


@router.get("/models")
def model_choices(request: Request, response: Response, session: DB):
    from app.llama import loadable_model, vision_companions, vision_projector
    from app.model_definitions import preset_of
    from app.registered_embeddings import choices

    read_projection(session)
    _, admin, _ = actor(session, request)
    if not admin:
        raise HTTPException(403, "Administrator access required")
    response.headers["Cache-Control"] = "no-store"
    companions = vision_companions(session)
    result = []
    for definition, file in session.execute(
        select(ModelDefinition, ModelFile)
        .join(ModelFile, ModelDefinition.file_id == ModelFile.id)
        .where(
            ModelDefinition.status != "removed",
            ModelFile.category == "llm",
            ModelFile.availability == "present",
            ModelFile.format == "gguf",
        )
        .order_by(ModelDefinition.name, ModelDefinition.id)
    ):
        if not loadable_model(file):
            continue
        preset = preset_of(definition)
        cpu = (
            {"context_size": preset["context_size"], "cache_type": preset["cache_type"]}
            if preset.get("runtime_profile") == "llamacpp-cpu-linux-amd64-v1"
            else None
        )
        result.append(
            {
                "id": definition.id,
                "name": definition.name,
                "kind": "chat",
                "size_bytes": file.size_bytes,
                "vision": vision_projector(session, file, companions) is not None,
                "cpu": cpu,
            }
        )
    return {
        "models": result,
        "embedding_models": [row for row in choices(session) if row["available"]],
    }


@router.put("/settings")
def set_enabled(body: SwitchBody, request: Request, session: DB):
    owner_id, _ = administrator(session, request)
    row = session.get(Setting, endpoints.ENABLED_KEY)
    value = {"enabled": body.enabled}
    if row is None:
        session.add(Setting(key=endpoints.ENABLED_KEY, value=value))
    else:
        row.value = value
    audit(session, "server_enabled" if body.enabled else "server_disabled", owner_id, inference=True)
    session.commit()
    return value


@router.post("/endpoints", status_code=201)
def create(body: endpoints.EndpointCreate, request: Request, session: DB):
    owner_id, _ = administrator(session, request)
    row = endpoints.save(session, body)
    audit(session, "endpoint_created", owner_id, inference=True, endpoint_id=row.id, revision=row.revision)
    session.commit()
    return describe_endpoint(row)


def get_endpoint(session, endpoint_id):
    row = session.get(InferenceEndpoint, str(endpoint_id))
    if row is None or row.archived_at is not None:
        raise HTTPException(404, "Managed endpoint does not exist")
    return row


@router.put("/endpoints/{endpoint_id}")
def update(endpoint_id: UUID, body: endpoints.EndpointUpdate, request: Request, session: DB):
    owner_id, _ = administrator(session, request)
    row = endpoints.save(session, body, endpoint=get_endpoint(session, endpoint_id))
    audit(session, "endpoint_updated", owner_id, inference=True, endpoint_id=row.id, revision=row.revision)
    session.commit()
    return describe_endpoint(row)


@router.delete("/endpoints/{endpoint_id}", status_code=204)
def archive(
    endpoint_id: UUID,
    expected_revision: int,
    request: Request,
    session: DB,
):
    owner_id, _ = administrator(session, request)
    row = get_endpoint(session, endpoint_id)
    endpoints.archive(row, expected_revision)
    audit(session, "endpoint_archived", owner_id, inference=True, endpoint_id=row.id, revision=row.revision)
    session.commit()


@router.post("/credentials", status_code=201)
def issue(body: CredentialCreate, request: Request, response: Response, session: DB):
    actor_id, binding = administrator(session, request)
    owner_id = str(body.owner_id) if body.owner_id else actor_id
    owner = session.get(User, owner_id) if owner_id and actor_id else None
    if owner_id and (owner is None or not owner.enabled or owner.bootstrap_pending):
        raise HTTPException(422, "Choose an enabled account on this station")
    row, token = credentials.issue(session, body, owner=owner, binding=binding, actor_id=actor_id)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"credential": credentials.describe(session, row, owner=owner, binding=binding), "token": token}


def owned_credential(session, request, credential_id):
    owner_id, _, binding = actor(session, request, mutate=True)
    row = session.scalar(
        credentials.credentials_for(owner_id).where(
            credentials.IntegrationCredential.id == str(credential_id)
        )
    )
    if row is None:
        raise HTTPException(404, "Inference credential does not exist")
    return row, session.get(User, owner_id) if owner_id else None, binding


@router.post("/credentials/{credential_id}/rotate")
def rotate_credential(credential_id: UUID, request: Request, response: Response, session: DB):
    row, owner, binding = owned_credential(session, request, credential_id)
    now = utcnow()
    if row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= now):
        raise HTTPException(409, "Create a replacement for this revoked or expired credential")
    token = rotate(row, binding, now, password_changed_at=owner.password_changed_at if owner else None)
    audit(session, "credential_rotated", row.owner_id, inference=True, integration_id=row.id)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"credential": credentials.describe(session, row, owner=owner, binding=binding), "token": token}


@router.delete("/credentials/{credential_id}", status_code=204)
def revoke(credential_id: UUID, request: Request, response: Response, session: DB):
    row, _, _ = owned_credential(session, request, credential_id)
    if row.revoked_at is None:
        row.revoked_at = row.updated_at = utcnow()
        audit(session, "credential_revoked", row.owner_id, inference=True, integration_id=row.id)
        session.commit()
    response.headers["Cache-Control"] = "no-store"
