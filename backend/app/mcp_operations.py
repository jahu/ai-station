"""Accept durable integration operations using the existing application services."""

import hashlib
import json
import logging
from contextlib import closing, contextmanager, nullcontext
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from app.artifacts import PendingArtifactFiles
from app.backup_access import station_backup_artifact
from app.chat import ChatPreferences, MessageBody, conversation, submit_message
from app.chat_providers import (
    BUILTIN_KEY,
    BUILTIN_PROVIDER_KEYS,
    find_provider,
    get_provider,
    normalize_provider_key,
    provider_reference,
)
from app.config import get_settings
from app.data_access import DataScope, ScopedSession
from app.data_context import bind_data_scope
from app.db import control_session_factory, read_projection
from app.mcp_credentials import INTEGRATION_SECRET, audit, authenticate
from app.mcp_turn_policy import ExternalTurn
from app.models import (
    Artifact,
    ChatProvider,
    Conversation,
    IntegrationCredential,
    McpMutationReceipt,
    McpOperation,
    Run,
    Task,
)
from app.personal_settings import preference_row
from app.secrets import secret_present
from app.state import TERMINAL
from app.task_control import forwarded_controller_tasks
from app.web_search import SearchOptions

log = logging.getLogger("uvicorn.error.mcp")
MCP_UPLOAD_FILES = "mcp_upload_files"
MAX_OPERATION_WAIT = 25
MAX_PAGE_OFFSET = 50_000
MAX_ACTIVE_OPERATIONS = 4
MAX_ACTIVE_PER_OWNER = 12
DIRECT_MEDIA_TOOLS = {"generate_video", "animate_image", "generate_avatar"}
DIRECT_RETRY_TOOLS = DIRECT_MEDIA_TOOLS | {
    "generate_image",
    "edit_image",
    "recompose_image",
    "upscale_image",
    "generate_music",
    "generate_sound_effects",
}
SAME_TASK_WORKFLOW_TOOLS = {"run_agent", "generate_sound_effects", "generate_avatar"}
TASK_SCOPED_TOOLS = DIRECT_RETRY_TOOLS | SAME_TASK_WORKFLOW_TOOLS


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def next_page_offset(offset: int, returned: int) -> int | None:
    offset += returned
    return offset if offset <= MAX_PAGE_OFFSET else None


class Preferences(ToolArguments):
    model: str | None = Field(default=None, min_length=1, max_length=200)
    provider: str | None = Field(default=None, min_length=1, max_length=80)
    local_only: bool = True
    web_search: bool | None = None

    @property
    def selects_managed_model(self):
        return self.model is not None and self.model.startswith("llamacpp:")

    @property
    def explicit_provider(self):
        if self.provider is not None:
            return normalize_provider_key(self.provider)
        return BUILTIN_KEY if self.selects_managed_model else None


class Mutation(ToolArguments):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)
    wait_seconds: float = Field(default=0, ge=0, le=MAX_OPERATION_WAIT, allow_inf_nan=False)

    def idempotency_fields(self):
        return None


class Chat(Mutation):
    message: str = Field(min_length=1, max_length=32_000)
    conversation_id: UUID | None = None
    input_artifact_ids: list[UUID] = Field(default_factory=list, max_length=8)
    preferences: Preferences = Field(default_factory=Preferences)

    @model_validator(mode="after")
    def keep_credentials_out_of_conversation(self):
        if any(INTEGRATION_SECRET.search(value) for value in (self.message, self.preferences.model or "")):
            raise ValueError("Remove credentials from the request")
        return self


@contextmanager
def _uploaded_files():
    pending = PendingArtifactFiles()
    try:
        yield pending
    except BaseException:
        if artifact_ids := pending.artifact_ids:
            try:
                # The writer has exited. Use a fresh view to distinguish rollback from a lost commit reply.
                with control_session_factory()() as check:
                    read_projection(check)
                    committed = set(check.scalars(select(Artifact.id).where(Artifact.id.in_(artifact_ids))))
                pending.discard_uncommitted(committed)
            except (OSError, SQLAlchemyError) as exc:
                log.warning("MCP upload cleanup could not confirm or reclaim files (%s)", type(exc).__name__)
        raise
    finally:
        try:
            pending.close()
        except OSError as exc:
            log.warning("MCP upload could not close its file handles (%s)", type(exc).__name__)


@contextmanager
def integration_session(application, token, *, write=False):
    """Share the credential check and scoped mutations in one SQLite transaction."""
    accounts_active = getattr(application.state, "account_access_enabled", False)
    with _uploaded_files() if write else nullcontext() as pending, control_session_factory()() as control:
        if write:
            control.info[MCP_UPLOAD_FILES] = pending
        if not write:
            read_projection(control)
        identity = authenticate(control, token, accounts_active=accounts_active)
        if identity is None:
            raise HTTPException(401, "An active integration credential is required")
        if identity.owner_id is None:
            yield control, control, identity
        else:
            scope = DataScope(identity.owner_id, read_only=not write)
            with (
                bind_data_scope(scope),
                ScopedSession(
                    bind=control.connection(),
                    scope=scope,
                    expire_on_commit=False,
                    join_transaction_mode="rollback_only",
                ) as scoped,
            ):
                yield scoped, control, identity
                if write:
                    scoped.flush()
        if write:
            control.commit()


def require(identity, *capabilities):
    if not identity.capabilities.issuperset(capabilities):
        raise HTTPException(403, "This integration is missing a required capability")


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _request_fingerprint(tool, args):
    return _digest(json.dumps([tool, args], sort_keys=True, separators=(",", ":")))


def _studio_chat_task(root):
    # Match the wrapper and production links written by the canonical Studio
    # coordinators. This predicate counts work. Stop uses the verified graph.
    wrapper, production = aliased(Run), aliased(Run)
    wrappers = (
        select(wrapper.id)
        .where(
            wrapper.task_id == root.task_id,
            wrapper.parent_run_id == root.id,
            wrapper.executor_type == "assistant_studio",
            wrapper.owner_id.is_not_distinct_from(root.owner_id),
        )
        .correlate(root)
    )
    productions = (
        select(production.id)
        .where(
            production.parent_run_id.in_(wrappers),
            production.executor_type == "studio_production_step",
            production.owner_id.is_not_distinct_from(root.owner_id),
            production.parameters["studio_production_root_id"].as_string() == production.id,
        )
        .correlate(root)
    )
    return Task.metadata_json["studio_assistant_parent_id"].as_string().in_(wrappers) | Task.metadata_json[
        "studio_production_root_id"
    ].as_string().in_(productions)


def active_operation():
    root = aliased(Run)
    active = (
        select(Run.id)
        .where(Run.status.not_in(TERMINAL), Run.owner_id.is_not_distinct_from(root.owner_id))
        .correlate(root)
    )
    same_task = active.where(
        Run.task_id == root.task_id, Run.conversation_id.is_not_distinct_from(root.conversation_id)
    )
    owned_task_runs = active.join(Task, Task.id == Run.task_id).where(
        Task.owner_id.is_not_distinct_from(root.owner_id)
    )
    direct_studio = owned_task_runs.where(
        Task.metadata_json["studio_production_root_id"].as_string() == root.id
    )
    # Stop records the child Tasks reached through the verified controller graph.
    # The receipt is written for both browser and MCP Stop in the same transaction.
    forwarded_tasks = forwarded_controller_tasks(root.id).correlate(root)
    chat_cleanup = owned_task_runs.where(
        Run.cancellation_requested_at.is_not(None),
        _studio_chat_task(root)
        | (Run.conversation_id.is_not_distinct_from(root.conversation_id) & Run.task_id.in_(forwarded_tasks)),
    )
    same_task_cleanup = same_task.where(Run.cancellation_requested_at.is_not(None))
    return (
        select(root.id)
        .where(
            root.id == McpOperation.run_id,
            root.task_id == McpOperation.task_id,
            root.status.not_in(TERMINAL)
            | (McpOperation.tool.in_(TASK_SCOPED_TOOLS) & same_task.exists())
            | ((McpOperation.tool == "execute_creative_workflow") & direct_studio.exists())
            | (
                (root.status == "canceled")
                & (same_task_cleanup.exists() | ((McpOperation.tool == "chat") & chat_cleanup.exists()))
            ),
        )
        .correlate(McpOperation)
        .exists()
    )


def _require_matching_request(receipt, tool, args, fingerprint, canonical_fields, legacy_fields=()):
    if receipt.request_hash == fingerprint:
        return
    if canonical_fields is None or not any(
        receipt.request_hash == _request_fingerprint(tool, args | fields) for fields in ({}, *legacy_fields)
    ):
        raise HTTPException(409, "This idempotency key was used for a different request")
    # A known equivalent spelling can update a receipt saved before normalization.
    receipt.request_hash = fingerprint


def reservation(
    control, identity, tool, body, *, canonical_fields=None, legacy_fields=(), replay_fields=None
):
    key = _digest(body.idempotency_key) if body.idempotency_key is not None else None
    args = body.model_dump(mode="json", exclude={"wait_seconds", "idempotency_key"})
    if canonical_fields is None:
        canonical_fields = body.idempotency_fields()
    fingerprint = _request_fingerprint(tool, args | (canonical_fields or {}))
    if key is not None:
        if control.get(McpMutationReceipt, (identity.id, key)) is not None:
            raise HTTPException(409, "This idempotency key was used for a different request")
        existing = control.scalar(
            select(McpOperation).where(
                McpOperation.integration_id == identity.id, McpOperation.key_hash == key
            )
        )
        if existing is not None:
            if replay_fields is not None and existing.tool == tool and existing.request_hash != fingerprint:
                legacy_fields = (*legacy_fields, *replay_fields(existing))
            _require_matching_request(existing, tool, args, fingerprint, canonical_fields, legacy_fields)
            return existing, key, fingerprint
    running = select(func.count()).select_from(McpOperation).where(active_operation())
    by_integration = control.scalar(running.where(McpOperation.integration_id == identity.id))
    by_owner = control.scalar(
        running.join(IntegrationCredential, IntegrationCredential.id == McpOperation.integration_id).where(
            IntegrationCredential.owner_id == identity.owner_id
        )
    )
    if by_integration >= MAX_ACTIVE_OPERATIONS or by_owner >= MAX_ACTIVE_PER_OWNER:
        raise HTTPException(429, "Too many active operations. Wait for an existing operation to finish")
    return None, key, fingerprint


def entity_mutation(control, identity, tool, idempotency_key, inputs, create, *, canonical_fields=None):
    """Atomically deduplicate a mutation that creates or edits a stored entity."""
    if idempotency_key is None:
        return create()
    key = _digest(idempotency_key)
    fingerprint = _request_fingerprint(
        tool, inputs if canonical_fields is None else inputs | canonical_fields
    )
    conflict = control.scalar(
        select(McpOperation.id).where(
            McpOperation.integration_id == identity.id, McpOperation.key_hash == key
        )
    )
    existing = control.get(McpMutationReceipt, (identity.id, key))
    if conflict is not None:
        raise HTTPException(409, "This idempotency key was used for a different request")
    if existing:
        _require_matching_request(existing, tool, inputs, fingerprint, canonical_fields)
        return existing.entity_id
    entity_id = create()
    control.add(
        McpMutationReceipt(
            integration_id=identity.id, key_hash=key, request_hash=fingerprint, entity_id=entity_id
        )
    )
    return entity_id


def integration_conversation(session, identity, conversation_id):
    row = conversation(session, conversation_id)
    if row.owner_id != identity.owner_id or row.mcp_integration_id != identity.id:
        raise HTTPException(404, "Conversation not found")
    return row


def recorded_library_artifacts(owner_id):
    """Published, owner-scoped records, including unavailable historical outputs."""
    from app.image_edits import published_artifact_filter

    # Missing, null and false are public defaults. Unrecognized flag values
    # stay private, including values carried by old artifact records.
    public_flags = [
        func.coalesce(func.json_type(Artifact.metadata_json, f"$.{field}"), "null").in_(("null", "false"))
        for field in ("internal_media", "internal_data_output")
    ]
    return select(Artifact).where(
        Artifact.owner_id == owner_id,
        Artifact.relative_path.startswith("artifacts/"),
        *public_flags,
        published_artifact_filter(),
        ~station_backup_artifact(),
    )


def library_artifacts(owner_id):
    return recorded_library_artifacts(owner_id).where(
        Artifact.trashed_at.is_(None),
        Artifact.purged_at.is_(None),
        Artifact.purge_run_id.is_(None),
    )


def library_artifacts_by_id(session, owner_id, ids):
    return {
        artifact.id: artifact
        for artifact in session.scalars(library_artifacts(owner_id).where(Artifact.id.in_(ids)))
    }


def library_artifact(session, identity, artifact_id):
    identifier = str(artifact_id)
    artifact = library_artifacts_by_id(session, identity.owner_id, [identifier]).get(identifier)
    if artifact is None:
        raise HTTPException(404, "Artifact not found")
    return artifact


def configured_local_providers():
    return (
        select(ChatProvider)
        .where(
            ChatProvider.enabled.is_(True),
            ChatProvider.location == "local",
            ChatProvider.builtin.is_(False),
            ChatProvider.default_model != "",
            ~ChatProvider.default_model.startswith("llamacpp:"),
        )
        .order_by(ChatProvider.name, ChatProvider.key)
    )


def provider_credentials_available(provider):
    return not provider.secret_ref or secret_present(provider.secret_ref)


def first_usable_local_provider(session):
    candidates = configured_local_providers().execution_options(yield_per=100)
    with closing(session.scalars(candidates)) as providers:
        return next((provider for provider in providers if provider_credentials_available(provider)), None)


def stored_chat_preferences(session):
    saved = preference_row(session, "conversation_preferences")
    return ChatPreferences.model_validate(saved.value if saved else {})


def usable_managed_chat_model(session, model, definition):
    from app.gguf_bindings import binding_of
    from app.llama import loadable_model
    from app.model_selection import definition_id

    if not loadable_model(model):
        return False
    if definition is not None and (definition.metadata_json or {}).get("model_bundle") is not None:
        try:
            binding_of(session, model, definition_id(definition))
        except ValueError:
            return False
    return True


def usable_text_model(session, provider, model):
    if not model:
        return False
    if not model.startswith("llamacpp:"):
        return True
    if provider != BUILTIN_KEY:
        return False
    from app.model_selection import resolve

    return usable_managed_chat_model(session, *resolve(session, model))


def preferred_local_model(session, *, require_credentials=False):
    saved = stored_chat_preferences(session)
    if not saved.model:
        return None
    provider = normalize_provider_key(saved.provider)
    if provider != BUILTIN_KEY:
        row = find_provider(session, provider)
        if row is None or not row.enabled or row.location != "local":
            return None
        if require_credentials and not provider_credentials_available(row):
            return None
        provider = provider_reference(row)
    return (provider, saved.model) if usable_text_model(session, provider, saved.model) else None


def configured_text_models(session, model_id=None):
    """Configured local choices in the same order used for MCP discovery."""
    preferred = preferred_local_model(session)
    builtin = get_settings().llm_model
    if builtin and not builtin.startswith("llamacpp:") and model_id in (None, builtin):
        yield BUILTIN_KEY, builtin
        if preferred == (BUILTIN_KEY, builtin):
            preferred = None
    providers = configured_local_providers()
    if model_id is not None:
        providers = providers.where(ChatProvider.default_model == model_id)
    for row in session.scalars(providers.execution_options(yield_per=100)):
        choice = provider_reference(row), row.default_model
        yield choice
        if preferred == choice:
            preferred = None
    if (
        preferred is not None
        and not preferred[1].startswith("llamacpp:")
        and model_id in (None, preferred[1])
    ):
        yield preferred


def ready_managed_chat_model(session):
    from app import model_selection
    from app.llama import instances

    choices = []
    for instance in instances(session):
        metadata = instance.metadata_json
        if instance.status != "ready" or not isinstance(metadata, dict) or not metadata.get("model_file_id"):
            continue
        reference = metadata.get("model_definition_id") or metadata["model_file_id"]
        model, definition = model_selection.resolve(session, reference)
        if usable_managed_chat_model(session, model, definition) and model_selection.matches(
            metadata, model, definition
        ):
            choices.append(model_selection.selection_id(model, definition))
    return f"llamacpp:{min(choices)}" if choices else None


def conversation_selection(session, row, preferences):
    if row is not None:
        default = ChatPreferences(provider=row.provider, model=row.model)
    else:
        default = stored_chat_preferences(session)
    selected_provider = preferences.explicit_provider
    candidate = selected_provider or default.provider
    provider_selected = selected_provider is not None or row is not None
    matching_providers = (
        {key for key, _ in configured_text_models(session, preferences.model)}
        if selected_provider is None and preferences.model is not None
        else set()
    )
    try:
        provider = get_provider(session, candidate)
    except HTTPException as exc:
        if (
            exc.status_code != 404
            or selected_provider is not None
            or (row is not None and not matching_providers)
        ):
            raise
        provider = None
    if matching_providers and (provider is None or provider_reference(provider) not in matching_providers):
        if len(matching_providers) != 1:
            raise HTTPException(
                409,
                "More than one configured local provider offers this model. Pass preferences.provider from list_models.",
            )
        [provider_key] = matching_providers
        provider = get_provider(session, provider_key)
    if provider is None:
        provider = get_provider(session, BUILTIN_KEY)
    if not provider_selected and (
        provider.location != "local"
        or not provider.enabled
        or (preferences.model is None and not provider_credentials_available(provider))
    ):
        provider = get_provider(session, BUILTIN_KEY)
    if provider.location != "local":
        if preferences.local_only:
            raise HTTPException(403, "Choose a configured local conversation provider")
        if selected_provider is None:
            raise HTTPException(403, "Select an external provider explicitly with preferences.provider")
    previous_model = (
        default.model if normalize_provider_key(default.provider) in {provider.key, provider.id} else ""
    )
    requested_model = preferences.model or (previous_model if row is not None else None)
    if requested_model and not usable_text_model(session, provider.key, requested_model):
        raise HTTPException(409, "The selected conversation model is unavailable")
    model = requested_model or next(
        (
            choice
            for choice in (previous_model, provider.default_model)
            if usable_text_model(session, provider.key, choice)
        ),
        None,
    )
    if not model and not provider_selected and provider.key != BUILTIN_KEY:
        provider = get_provider(session, BUILTIN_KEY)
        if usable_text_model(session, provider.key, provider.default_model):
            model = provider.default_model
    if not model and provider.key == BUILTIN_KEY:
        model = ready_managed_chat_model(session)
    if not model and not provider_selected:
        fallback = first_usable_local_provider(session)
        if fallback is not None:
            provider, model = fallback, fallback.default_model
    if not model:
        raise HTTPException(
            409, "Choose a local conversation model in AI Station Settings or provide a model"
        )
    return provider_reference(provider), model


def record_operation(control, identity, tool, key, fingerprint, run_id, task_id, conversation_id):
    operation = McpOperation(
        integration_id=identity.id,
        tool=tool,
        key_hash=key,
        request_hash=fingerprint,
        task_id=task_id,
        run_id=run_id,
        conversation_id=conversation_id,
    )
    control.add(operation)
    control.flush()
    # Persist the original request link before any waits or progress delivery.
    correlation_id = control.info.get("mcp_correlation")
    audit(
        control,
        "operation_accepted",
        identity.owner_id,
        integration_id=identity.id,
        operation_id=operation.id,
        conversation_id=conversation_id,
        task_id=task_id,
        run_id=run_id,
        tool=tool,
        **({"correlation_id": correlation_id} if correlation_id else {}),
    )
    return operation


def enqueue_chat(session, control, identity, body):
    require(identity, "text")
    if identity.local_endpoint_id is not None:
        from app.mcp_local_inference import enforce

        body = body.model_copy(update={"preferences": enforce(session, identity, body.preferences)})
    if body.input_artifact_ids:
        require(identity, "artifacts")
    if body.preferences.web_search:
        require(identity, "research")
    if not body.preferences.local_only:
        require(identity, "external_ai")
    submitted_inputs = [str(item) for item in body.input_artifact_ids]
    inputs = tuple(dict.fromkeys(submitted_inputs))
    preferences = body.preferences.model_dump(mode="json")
    provider = body.preferences.explicit_provider
    canonical_fields = {
        "input_artifact_ids": list(inputs),
        "preferences": {**preferences, "provider": provider},
    }
    legacy_fields = []
    if provider == BUILTIN_KEY:
        spellings = BUILTIN_PROVIDER_KEYS
        if body.preferences.selects_managed_model:
            spellings = (*spellings, None)
        # Earlier receipts may have kept the provider spelling, repeated inputs, or both.
        legacy_fields = [
            {"preferences": {**preferences, "provider": spelling}, "input_artifact_ids": artifact_ids}
            for spelling in spellings
            for artifact_ids in (submitted_inputs, canonical_fields["input_artifact_ids"])
        ]

    def provider_replay_fields(operation):
        # The live provider registry can change while the accepted turn is waiting.
        root = session.get(Run, operation.run_id)
        snapshot = root.parameters.get("controller_provider") if root is not None else None
        if not isinstance(snapshot, dict):
            return ()
        saved_key, saved_id = snapshot.get("provider"), snapshot.get("provider_id")
        names = (saved_key, saved_id)
        if provider not in names:
            return ()
        if saved_key and saved_key != saved_id and session.get(ChatProvider, saved_key) is not None:
            return ()
        return [
            {"preferences": {**preferences, "provider": name}, "input_artifact_ids": artifact_ids}
            for name in names
            if name and name != provider
            for artifact_ids in (submitted_inputs, canonical_fields["input_artifact_ids"])
        ]

    existing, key, fingerprint = reservation(
        control,
        identity,
        "chat",
        body,
        canonical_fields=canonical_fields,
        legacy_fields=legacy_fields,
        replay_fields=provider_replay_fields if provider is not None else None,
    )
    if existing is not None:
        return existing
    for artifact_id in inputs:
        library_artifact(session, identity, artifact_id)
    row = integration_conversation(session, identity, body.conversation_id) if body.conversation_id else None
    provider, model = conversation_selection(session, row, body.preferences)
    if row is None:
        memory_granted = "personal_memory" in identity.capabilities
        row = Conversation(
            provider=provider,
            model=model,
            execution_mode="assistant",
            mcp_integration_id=identity.id,
            mcp_integration_name=identity.name,
            personal_memory=memory_granted,
            mcp_personal_memory_granted=memory_granted,
        )
        session.add(row)
        session.flush()
    elif (row.provider, row.model) != (provider, model):
        row.provider, row.model = provider, model
        row.settings_version += 1
    message = MessageBody(
        content=body.message,
        execution_mode="assistant",
        web_search=SearchOptions(enabled=web_allowed(session, identity, body.preferences)),
    )
    policy = ExternalTurn(identity.id, identity.capabilities, inputs, body.preferences.local_only)
    run = submit_message(row.id, message, session, commit=False, external=policy)
    session.flush()
    return record_operation(control, identity, "chat", key, fingerprint, run["id"], run["task_id"], row.id)


def web_allowed(session, identity, preferences):
    if "research" not in identity.capabilities:
        return False
    if preferences.web_search is not None:
        return preferences.web_search
    return stored_chat_preferences(session).web_search_enabled
