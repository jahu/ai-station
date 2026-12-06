"""Bounded MCP views of conversations and configured local models."""

import json
from itertools import islice
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, ConfigDict, Field, TypeAdapter, model_validator
from sqlalchemy import and_, func, or_, select

from app.chat_providers import BUILTIN_KEY
from app.config import get_settings
from app.conversation_assets import attached_artifact_ids
from app.mcp_operations import (
    MAX_PAGE_OFFSET,
    ToolArguments,
    configured_text_models,
    first_usable_local_provider,
    integration_conversation,
    library_artifacts,
    next_page_offset,
    preferred_local_model,
    ready_managed_chat_model,
    require,
    usable_managed_chat_model,
    usable_text_model,
)
from app.mcp_turn_policy import reply_sources_visible, saved_reply_source_record, scoped_prerequisite_text
from app.models import Artifact, Conversation, McpOperation, Message, ModelDefinition, Run
from app.redact import redact
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.serialize import iso

CATEGORIES = {"llm": "text", "image": "images", "video": "video", "audio": "audio"}
# MCP emits structured data and its text equivalent in one event. Allow for
# both copies, escaping the text copy, and the envelope under the 1 MiB limit.
MAX_HISTORY_PAGE_BYTES = 256 * 1024
MAX_HISTORY_MESSAGE_CHARS = 4000

RuntimeCheck = Literal[
    "image",
    "krea2",
    "video",
    "svi",
    "avatar",
    "whole_avatar",
    "speech",
    "transcription",
    "music",
    "sound_effects",
]
AVATAR_SCOPES = {"video", "audio", "artifacts"}
SVI_SCOPES = {"video", "artifacts"}
RUNTIME_CHECKS = {
    "image": ("/v1/photo/capabilities", {"images"}),
    "krea2": ("/v1/krea2/capabilities", {"images"}),
    "video": ("/v1/video/capabilities", {"video"}),
    "svi": ("/v1/video/svi/capabilities", SVI_SCOPES),
    "avatar": ("/v1/avatar/capabilities", AVATAR_SCOPES),
    "whole_avatar": ("/v1/avatar/whole-capabilities", AVATAR_SCOPES),
    "speech": ("/v1/audio/capabilities", {"audio"}),
    "transcription": ("/v1/transcription/capabilities", {"audio", "artifacts"}),
    "music": ("/v1/music/capabilities", {"audio"}),
    "sound_effects": ("/v1/audio/effects/capabilities", {"audio", "video", "artifacts"}),
}


class CapabilityRequest(ToolArguments):
    check_runtime: RuntimeCheck | None = None


class Page(ToolArguments):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=MAX_PAGE_OFFSET)


class ConversationPage(Page):
    before: AwareDatetime | None = None
    before_id: UUID | None = None

    @model_validator(mode="after")
    def validate_cursor(self):
        if (self.before is None) != (self.before_id is None):
            raise ValueError("Supply both before and before_id from the conversation cursor")
        if self.before is not None and self.offset:
            raise ValueError("Use the conversation cursor or an offset")
        return self


class ConversationList(ConversationPage):
    archived: bool | None = Field(default=None, description="Filter archived or active conversations")


class ConversationDetail(ConversationPage):
    conversation_id: UUID
    message_id: UUID | None = Field(default=None, description="Read one visible message by ID")
    character_offset: int = Field(
        default=0, ge=0, le=2**31 - 1, description="Start at the message's next_character_offset"
    )

    @model_validator(mode="after")
    def validate_message_paging(self):
        if self.message_id is not None:
            if self.before is not None or self.offset or "limit" in self.model_fields_set:
                raise ValueError("Use message_id without the conversation history pagination fields")
        elif self.character_offset:
            raise ValueError("Supply message_id when continuing a message")
        return self


class ModelPrefixCursor(ToolArguments):
    model_config = ConfigDict(str_strip_whitespace=False)
    id: str = Field(min_length=1, max_length=200)
    provider: str | None = Field(default=None, max_length=80)


class ModelRegistryCursor(ToolArguments):
    model_config = ConfigDict(str_strip_whitespace=False)
    id: UUID
    name: str | None = Field(max_length=200)


class ModelList(Page):
    category: Literal["llm", "image", "video", "audio"] | None = None
    cursor: ModelRegistryCursor | ModelPrefixCursor | None = None

    @model_validator(mode="after")
    def validate_pagination(self):
        if self.cursor is not None and self.offset:
            raise ValueError("Use the model cursor or an offset")
        return self


class ModelDetail(ToolArguments):
    model_id: str = Field(min_length=1, max_length=200)
    check_svi_format: Literal["landscape", "portrait"] | None = None


def image_generation_choices(session, _control, identity, _args, _origin):
    """The same bounded choices that new assistant turns freeze for image generation."""
    from app.assistant_image_profiles import inventory

    require(identity, "images")
    catalog = inventory(session)
    choices = [
        {"id": alias, "name": redact(item["name"])}
        for alias, item in catalog["models"].items()
        if "t2i" in item["modes"]
    ]
    default = catalog["defaults"]["choices"]["t2i"]
    return {
        "default_model_id": default if any(choice["id"] == default for choice in choices) else None,
        "models": choices,
        "usage": (
            "For automatic selection, send the original image instruction to chat without adding a model. "
            "For an explicitly requested render model, use its exact listed ID or unique name in the message. "
            "The chat preferences.model field selects the language model."
        ),
    }, None


def _conversation(row):
    return {
        "id": row.id,
        "title": redact(row.title),
        "provider": redact(row.provider),
        "model": redact(row.model),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "archived_at": iso(row.archived_at),
    }


def list_conversations(session, _control, identity, args, _origin):
    require(identity, "text")
    statement = select(Conversation).where(
        Conversation.owner_id == identity.owner_id, Conversation.mcp_integration_id == identity.id
    )
    if args.archived is not None:
        statement = statement.where(
            Conversation.archived_at.is_not(None) if args.archived else Conversation.archived_at.is_(None)
        )
    if args.before is not None:
        statement = statement.where(
            or_(
                Conversation.updated_at < args.before,
                and_(Conversation.updated_at == args.before, Conversation.id > str(args.before_id)),
            )
        )
    rows = list(
        session.scalars(
            statement.order_by(Conversation.updated_at.desc(), Conversation.id)
            .offset(args.offset)
            .limit(args.limit + 1)
        )
    )
    page = rows[: args.limit]
    has_more = len(rows) > args.limit
    result = {
        "conversations": [_conversation(row) for row in page],
        "next_offset": next_page_offset(args.offset, len(page)) if has_more and args.before is None else None,
    }
    if has_more:
        last = page[-1]
        result["next_before"] = {"before": iso(last.updated_at), "before_id": last.id}
    elif args.before is not None:
        result["next_before"] = None
    return result, None


def _history_attachments(session, conversation, identity, page, operations):
    if "artifacts" not in identity.capabilities:
        return {}
    attachments = {item.id: attached_artifact_ids(item) for item in page if item.role == "user"}
    candidate_ids = {artifact_id for ids in attachments.values() for artifact_id in ids}
    if not candidate_ids:
        return {}
    available = set(
        session.scalars(
            library_artifacts(identity.owner_id)
            .with_only_columns(Artifact.id)
            .where(Artifact.id.in_(candidate_ids))
        )
    )
    attachments = {key: [aid for aid in ids if aid in available] for key, ids in attachments.items()}
    message_ids = {
        item.run_id: item.id
        for item in page
        if item.run_id in operations and len(attachments.get(item.id, ())) > 1
    }
    if message_ids:
        rows = session.execute(
            select(Run.id, Run.parameters["controller_inputs"]).where(
                Run.id.in_(message_ids),
                Run.owner_id == identity.owner_id,
                Run.conversation_id == conversation.id,
                Run.executor_type == "assistant_controller",
            )
        )
        for run_id, inputs in rows:
            if not isinstance(inputs, list):
                continue
            message_id = message_ids[run_id]
            positions = {}
            # Browser history stores images and documents in separate fields.
            # The accepted Run retains the original order across those fields.
            for index, item in enumerate(inputs):
                if not isinstance(item, dict) or item.get("origin") != "current_attachment":
                    continue
                if item.get("source_message_id") != message_id:
                    continue
                snapshot = item.get("snapshot")
                if isinstance(snapshot, dict) and isinstance(artifact_id := snapshot.get("id"), str):
                    positions.setdefault(artifact_id, index)
            ids = attachments[message_id]
            if positions.keys() >= set(ids):
                ids.sort(key=positions.__getitem__)
    return attachments


def get_conversation(session, control, identity, args, _origin):
    require(identity, "text")
    row = integration_conversation(session, identity, args.conversation_id)
    statement = (
        select(Message)
        .where(Message.conversation_id == row.id, Message.role.in_(["user", "assistant"]))
        .where(Message.metadata_json["controller_internal"].as_boolean().is_not(True))
        .where(Message.metadata_json["controller_reply_delivered"].as_boolean().is_not(True))
        .where(Message.metadata_json["superseded"].as_boolean().is_not(True))
        .where(Message.metadata_json["partial"].as_boolean().is_not(True))
    )
    if args.message_id is not None:
        statement = statement.where(Message.id == str(args.message_id))
    elif args.before is not None:
        statement = statement.where(
            or_(
                Message.created_at < args.before,
                and_(Message.created_at == args.before, Message.id < str(args.before_id)),
            )
        )
    latest = list(
        session.scalars(
            statement.order_by(Message.created_at.desc(), Message.id.desc())
            .offset(args.offset)
            .limit(args.limit + 1)
        )
    )
    page = latest[: args.limit]
    if args.message_id is not None and not page:
        raise HTTPException(404, "Message not found")
    readable = {item.id: item.metadata_json for item in page if isinstance(item.metadata_json, dict)}
    # Older controller replies can belong to a child Run. Its root owns the receipt.
    roots = {item.id: readable.get(item.id, {}).get("controller_root_id") or item.run_id for item in page}
    root_ids = set(roots.values()) - {None}
    operations = {}
    if root_ids:
        operations = dict(
            control.execute(
                select(McpOperation.run_id, McpOperation.id).where(
                    McpOperation.integration_id == identity.id,
                    McpOperation.conversation_id == row.id,
                    McpOperation.run_id.in_(root_ids),
                )
            ).all()
        )
    attachments = _history_attachments(
        session, row, identity, [item for item in page if item.id in readable], operations
    )
    messages = []
    remaining = MAX_HISTORY_PAGE_BYTES
    start = args.character_offset
    for item in page:
        metadata = readable.get(item.id)
        source_unavailable = metadata is None or (
            item.role == "assistant"
            and not reply_sources_visible(
                session, row.owner_id, identity.capabilities, saved_reply_source_record(session, row, item)
            )
        )
        text = ""
        if not source_unavailable:
            text = metadata.get("user_text", item.content)
            if item.role == "assistant":
                text = scoped_prerequisite_text(text)
            text = redact(text)
        if not source_unavailable and start > len(text):
            raise HTTPException(422, "Character offset exceeds the available message text")
        end = start + MAX_HISTORY_MESSAGE_CHARS
        message = {
            "id": item.id,
            "role": item.role,
            "message": text[start:end],
            "created_at": iso(item.created_at),
            "run_id": item.run_id,
        }
        if source_unavailable:
            message["source_unavailable"] = True
        if args.message_id is not None:
            message["character_offset"] = start
        if end < len(text):
            message["next_character_offset"] = end
        operation_id = operations.get(roots[item.id])
        if operation_id:
            message["operation_id"] = operation_id
        if input_ids := attachments.get(item.id):
            message["input_artifact_ids"] = input_ids
        size = len(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if size > remaining:
            break
        messages.append(message)
        remaining -= size
    messages.reverse()
    has_more = len(latest) > len(messages)
    oldest = latest[len(messages) - 1] if messages and has_more else None
    return {
        "conversation": _conversation(row),
        "messages": messages,
        "next_offset": next_page_offset(args.offset, len(messages))
        if has_more and args.before is None
        else None,
        "next_before": {"before": iso(oldest.created_at), "before_id": oldest.id} if oldest else None,
    }, None


def _configured_text_model(provider, model):
    return {"id": model, "name": model, "category": "llm", "provider": provider, "availability": "configured"}


def _model_categories(identity, category=None):
    return {
        name
        for name, scope in CATEGORIES.items()
        if scope in identity.capabilities and category in (name, None)
    }


def _llama_models(session, model_id):
    from app import model_selection
    from app.llama import instances, loadable_model, vision_companions, vision_projector
    from app.model_sources import label_of

    if model_id is not None and not model_id.startswith("llamacpp:"):
        return
    candidates = (
        model_selection.choices(session, limit=None)
        if model_id is None
        else (model_selection.resolve(session, model_id),)
    )
    ready = [row.metadata_json or {} for row in instances(session) if row.status == "ready"]
    companions = vision_companions(session)
    for model, definition in candidates:
        if not loadable_model(model):
            continue
        key = f"llamacpp:{model_selection.selection_id(model, definition)}"
        if not usable_managed_chat_model(session, model, definition):
            status = "unavailable"
        elif any(model_selection.matches(meta, model, definition) for meta in ready):
            status = "ready"
        else:
            status = "registered"
        yield {
            "id": key,
            "name": redact(definition.name if definition else label_of(model)),
            "category": "llm",
            "provider": BUILTIN_KEY,
            "availability": status,
            "vision": vision_projector(session, model, companions) is not None,
        }


def _model_prefix(session, allowed, model_id=None, *, identity=None):
    from app.image_models import LEGACY

    if "llm" in allowed:
        if identity is not None and identity.local_endpoint_id is not None:
            from app.mcp_local_inference import selected_model

            allowed_model = selected_model(session, identity)
            if model_id in (None, allowed_model):
                yield from _llama_models(session, allowed_model)
        else:
            for provider, model in configured_text_models(session, model_id):
                # Configured model IDs and provider keys must keep their exact spellings.
                if redact(model) == model and redact(provider) == provider:
                    yield _configured_text_model(provider, model)
            yield from _llama_models(session, model_id)
    if "image" in allowed:
        for name, item in LEGACY.items():
            if model_id in (None, name):
                yield {
                    "id": name,
                    "name": item["name"],
                    "category": "image",
                    **{key: item[key] for key in ("modes", "backend", "maximum_references")},
                    "availability": "requires_runtime",
                }


def _definition_query(identity, allowed):
    statement = (
        select(ModelDefinition)
        .where(ModelDefinition.category.in_(allowed - {"llm"}), ModelDefinition.status != "removed")
        .order_by(ModelDefinition.name, ModelDefinition.id)
    )
    if "video" in allowed and not identity.capabilities.issuperset(AVATAR_SCOPES):
        statement = statement.where(
            or_(
                ModelDefinition.category != "video",
                func.json_type(ModelDefinition.metadata_json, "$.avatar").is_(None),
            )
        )
    return statement


def _definition_entry(session, row, identity):
    if row.category == "image":
        details, available = _image_details(session, row.id)
        details["availability"] = "registered" if available else "unavailable"
        if available and details["backend"] == "krea2":
            details["runtime_check"] = "krea2"
    else:
        details = _media_model_details(session, row, identity)
    return {"id": row.id, "name": redact(row.name), "category": row.category, **details}


def _media_model_details(session, row, identity):
    from app import audio_models, avatar_models, music_models, video_models
    from app.svi_models import CHECKPOINT_PROFILE as SVI_CHECKPOINT_PROFILE

    validators = (
        (("speech", audio_models.frozen_model), ("music", music_models.frozen_model))
        if row.category == "audio"
        else (("avatar", avatar_models.frozen_model), ("video", video_models.frozen_model))
    )
    for workload, freeze in validators:
        if workload not in row.metadata_fields:
            continue
        try:
            model = freeze(session, row.id)
        except (HTTPException, AttributeError, KeyError, TypeError):
            return {"workload": workload, "availability": "unavailable"}
        details = {"workload": workload, "availability": "registered"}
        if workload == "video" and model["binding"]["checkpoint_profile"] == SVI_CHECKPOINT_PROFILE:
            details["operation_recipe"] = video_models.recurrent_recipe()
            if identity.capabilities.issuperset(SVI_SCOPES):
                details["runtime_check"] = "svi"
        return details
    return {"availability": "unavailable"}


def _image_details(session, model_id):
    from app.image_models import choice, frozen_model

    details = {}
    try:
        selected = choice(session, model_id)
        details = {key: selected[key] for key in ("modes", "maximum_references", "backend")}
        if selected["available"]:
            frozen_model(session, model_id, selected["modes"][0])
            return details, True
    except (HTTPException, TypeError, KeyError):
        pass
    return details, False


def _image_render_limits(model):
    from app.image_schema import (
        KREA_CFG_MAX,
        KREA_CFG_MIN,
        KREA_MAX_PIXELS,
        KREA_MAX_STEPS,
        ImageCfg,
        ImageDimension,
        ImageMaxSide,
        ImageSteps,
    )

    def constraints(annotation):
        schema = TypeAdapter(annotation).json_schema()
        return {key: schema[key] for key in ("minimum", "maximum", "multipleOf") if key in schema}

    dimensions = constraints(ImageDimension)
    steps = constraints(ImageSteps)
    cfg = constraints(ImageCfg)
    generation = {"width": dimensions, "height": dimensions, "steps": steps, "cfg": cfg}
    if model["backend"] == "krea2":
        steps["maximum"] = KREA_MAX_STEPS
        cfg.update(minimum=KREA_CFG_MIN, maximum=KREA_CFG_MAX)
        generation["maximum_pixels"] = KREA_MAX_PIXELS
    by_mode = {
        "t2i": generation,
        "recompose": generation,
        "img2img": {"max_side": constraints(ImageMaxSide), "steps": steps},
    }
    return {mode: by_mode[mode] for mode in model["modes"] if mode in by_mode}


def list_models(session, _control, identity, args, _origin):
    allowed = _model_categories(identity, args.category)
    entries = []
    registry_rows = []
    seen = 0
    count = args.limit + 1
    cursor = args.cursor
    if not isinstance(cursor, ModelRegistryCursor):
        prefix = _model_prefix(session, allowed, identity=identity)
        if cursor is not None:
            for entry in prefix:
                if entry["id"] == cursor.id and entry.get("provider") == cursor.provider:
                    break
            else:
                raise HTTPException(409, "The model catalog changed. Restart listing without a cursor.")
        for seen, entry in enumerate(islice(prefix, args.offset + count), 1):
            if seen > args.offset:
                entries.append(entry)
    prefix_count = len(entries)
    if prefix_count < count and allowed - {"llm"}:
        statement = _definition_query(identity, allowed)
        if isinstance(cursor, ModelRegistryCursor):
            name = cursor.name
            if name is None:
                # Resolve a redacted label within the same scoped catalog.
                name = session.scalar(
                    statement.with_only_columns(ModelDefinition.name).where(
                        ModelDefinition.id == str(cursor.id)
                    )
                )
                if name is None:
                    raise HTTPException(409, "The model catalog changed. Restart listing without a cursor.")
            statement = statement.where(
                or_(
                    ModelDefinition.name > name,
                    and_(ModelDefinition.name == name, ModelDefinition.id > str(cursor.id)),
                )
            )
        registry_rows = list(
            session.scalars(statement.offset(max(0, args.offset - seen)).limit(count - prefix_count))
        )
        entries.extend(_definition_entry(session, row, identity) for row in registry_rows)
    page = entries[: args.limit]
    has_more = len(entries) > len(page)
    next_cursor = None
    if has_more:
        last = page[-1]
        if len(page) <= prefix_count:
            next_cursor = {key: last[key] for key in ("id", "provider") if key in last}
        else:
            saved_name = registry_rows[len(page) - prefix_count - 1].name
            next_cursor = {"id": last["id"], "name": saved_name if saved_name == last["name"] else None}
    return {
        "models": page,
        "next_offset": next_page_offset(args.offset, len(page)) if has_more and cursor is None else None,
        "next_cursor": next_cursor,
    }, None


def get_model_info(session, _control, identity, args, _origin):
    allowed = _model_categories(identity)
    matches = list(_model_prefix(session, allowed, args.model_id, identity=identity))
    if allowed - {"llm"}:
        registry_id = args.model_id
        try:
            registry_id = str(UUID(registry_id))
        except ValueError:
            pass
        row = session.scalar(_definition_query(identity, allowed).where(ModelDefinition.id == registry_id))
        if row is not None:
            matches.append(_definition_entry(session, row, identity))
    if not matches:
        raise HTTPException(404, "Model not found in this integration's catalog")
    for model in matches:
        if model["category"] == "image" and model["availability"] != "unavailable":
            if limits := _image_render_limits(model):
                model["render_limits"] = limits
    if args.check_svi_format is not None:
        require(identity, *SVI_SCOPES)
        svi = next((entry for entry in matches if entry.get("runtime_check") == "svi"), None)
        if svi is None:
            raise HTTPException(422, "Choose a registered SVI Pro model to check its format")
        svi["runtime_observation"] = _observe_svi_model(session, svi["id"], args.check_svi_format)
    return {"models": matches}, None


def _observe_svi_model(session, model_id, format_name):
    from app.svi_executor import RESOLUTIONS
    from app.video_models import VideoProfileUnobserved, profile_for

    width, height = RESOLUTIONS[format_name]
    try:
        profile_for(session, model_id, requested_geometry=(width, height), probe_timeout=2.0)
    except VideoProfileUnobserved:
        status = "unknown"
    except HTTPException:
        status = "unavailable"
    else:
        status = "available"
    return {"format": format_name, "width": width, "height": height, "status": status}


def readiness(session, identity, check_runtime):
    allowed = identity.capabilities
    checks = [name for name, (_, scopes) in RUNTIME_CHECKS.items() if allowed.issuperset(scopes)]
    observation = None
    if check_runtime is not None:
        endpoint, scopes = RUNTIME_CHECKS[check_runtime]
        require(identity, *scopes)
        observation = _observe_runtime(check_runtime, endpoint, reference_allowed="artifacts" in allowed)
    language_choice = None
    if "text" in allowed:
        language_choice = (
            usable_text_model(session, BUILTIN_KEY, get_settings().llm_model)
            or preferred_local_model(session, require_credentials=True) is not None
            or first_usable_local_provider(session) is not None
            or ready_managed_chat_model(session) is not None
        )
    return {
        "conversation_model_configured": language_choice,
        "search_configured": bool(get_settings().web_search_url) if "research" in allowed else None,
        "runtime_checks": checks,
        "runtime_observation": observation,
    }


def _speech_observation(report, reference_allowed):
    from app.fish_speech import fish_supports_generated_voice, validate_fish_profile
    from app.runtime_readiness import CapabilityChecking

    fish = {"status": "unavailable", "voice_sources": []}
    try:
        profile = validate_fish_profile(report)
    except CapabilityChecking:
        fish["status"] = "unknown"
    except HTTPException:
        pass
    else:
        if reference_allowed:
            fish["voice_sources"].append("reference")
        if fish_supports_generated_voice(profile):
            fish["voice_sources"].append("model")
        if fish["voice_sources"]:
            fish["status"] = "available"
    engines = {"fish_s2_pro": fish}
    if reference_allowed:
        available = report.get("available")
        engines["chatterbox"] = {
            "status": {True: "available", False: "unavailable"}[available]
            if type(available) is bool
            else "unknown",
            "voice_sources": ["reference"] if available is True else [],
        }
    states = {engine["status"] for engine in engines.values()}
    status = next(state for state in ("available", "unknown", "unavailable") if state in states)
    return {"runtime": "speech", "status": status, "engines": engines}


def _observe_runtime(runtime, endpoint, *, reference_allowed):
    observation = {"runtime": runtime, "status": "unknown"}
    try:
        report = RunnerClient(timeout=2.0).request("GET", endpoint)
    except (RunnerError, RunnerUnavailable, ValueError):
        return observation
    if not isinstance(report, dict) or report.get("readiness") == "checking":
        return observation
    if runtime == "speech":
        return _speech_observation(report, reference_allowed)
    available = report.get("available")
    if runtime == "video" and available is True and report.get("configuration_source") == "managed":
        from app.video import managed_video_limits

        try:
            observation["managed_settings"] = managed_video_limits(report)
        except HTTPException:
            available = False
    elif runtime == "whole_avatar" and available is True:
        from app.whole_avatars import verify_recipe

        try:
            verify_recipe(report, report.get("recipe"))
        except HTTPException:
            available = False
    elif runtime == "transcription" and available is True:
        from app.recordings import FORMATS
        from app.transcription import supported_recording_formats

        try:
            formats = supported_recording_formats(report)
        except HTTPException:
            formats = []
        available = bool(formats)
        if available:
            observation["input_mime_types"] = [FORMATS[fmt][0] for fmt in formats]
    elif runtime == "music" and available is True:
        from app.music import validate_music_profile

        try:
            _, _, maximum = validate_music_profile(report)
        except HTTPException:
            available = False
        else:
            observation["maximum_duration_seconds"] = maximum
    elif runtime == "sound_effects" and available is True:
        from app.effects import validate_effects_profile

        try:
            validate_effects_profile(report)
        except HTTPException:
            available = False
    elif runtime == "svi" and available is True:
        from app.executors import EXECUTORS
        from app.svi_executor import NAME, geometry
        from app.video_models import recurrent_recipe, validate_recurrent_observation

        try:
            validate_recurrent_observation(report, geometry())
        except ValueError:
            available = False
        else:
            available = NAME in EXECUTORS
            if available:
                recipe = recurrent_recipe(report)
                observation["resolutions"] = recipe.get(
                    "resolutions", [{"width": recipe["width"], "height": recipe["height"]}]
                )
    if type(available) is bool:
        observation["status"] = "available" if available else "unavailable"
    return observation
