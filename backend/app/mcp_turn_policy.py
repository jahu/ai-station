"""Server-issued capability boundary for calls through the canonical controller."""

import json
import re
from dataclasses import dataclass

from sqlalchemy import select

from app.dependencies import FAILED_PREREQUISITES_PREFIX
from app.models import Message, Run

# A saved observation can end partway through the scheduler's last listed UUID.
_PREREQUISITE_DETAILS = re.compile(
    re.escape(FAILED_PREREQUISITES_PREFIX) + r"[0-9a-f-]+(?:, [0-9a-f-]*)*,?", re.IGNORECASE
)
_LEGACY_TASK_HISTORY = re.compile(r"\nRecorded task results: \[[^\n]*")
REPLY_SOURCE_GRANTS = {
    "transcript_sources": {"artifacts", "audio"},
    "agent_result_sources": {"artifacts", "agents"},
    "document_read_sources": {"artifacts", "documents"},
}
REPLY_SOURCE_UNAVAILABLE = "A previous result is no longer available. Submit the follow-up again."

TOOL_SCOPES = {
    "chat.reply": {"text"},
    "web.search": {"research"},
    "web.read": {"research"},
    "web.image_search": {"research", "images"},
    "web.image_import": {"research", "images", "artifacts"},
    "image.describe": {"images"},
    "image.generate": {"images"},
    "image.edit": {"images"},
    "image.recompose": {"images"},
    "image.upscale": {"images"},
    "video.generate": {"video"},
    "avatar.animate": {"video", "audio"},
    "audio.speech": {"audio"},
    "audio.transcribe": {"audio"},
    "audio.analyze": {"audio"},
    "audio.music": {"audio"},
    "audio.effects": {"audio", "video"},
    "audio.mix_score": {"audio", "video"},
    "artifact.read": {"artifacts", "documents"},
    "data.create": {"documents"},
    "studio.produce": {"studio", "images", "audio", "video"},
    "agent.create": {"agents"},
    "project.create": {"coding"},
    "project.create_code": {"coding"},
    "coding.local": {"coding"},
}

OUTCOME_SCOPES = {
    "text": {"text"},
    "image": {"images"},
    "video": {"video"},
    "audio": {"audio"},
    "avatar": {"video", "audio"},
    "agent_draft": {"agents"},
    "files": {"documents"},
    "project": {"coding"},
    "local_changes": {"coding"},
    "studio_material": {"studio", "images", "video", "audio"},
}


@dataclass(frozen=True)
class ExternalTurn:
    integration_id: str
    capabilities: frozenset[str]
    input_ids: tuple[str, ...]
    local_only: bool


def scoped_prerequisite_text(text):
    return _PREREQUISITE_DETAILS.sub("A required Run did not succeed", text)


def scoped_prerequisite_observation(observation):
    projected = {**observation}
    for key in ("summaries", "responses"):
        if key in observation:
            projected[key] = [scoped_prerequisite_text(text) for text in observation[key]]
    for key in ("errors", "recovered_errors"):
        if key in observation:
            projected[key] = [
                {**error, "error": scoped_prerequisite_text(error.get("error") or "")}
                for error in observation[key]
            ]
    return projected


def scoped_prerequisite_history(messages, *, roles=("assistant",)):
    result = []
    for message in messages:
        content = message.get("content")
        if message.get("role") in roles and isinstance(content, str):
            message = {**message, "content": scoped_prerequisite_text(content)}
        result.append(message)
    return result


def scoped_prerequisite_decision_context(context):
    return {
        **context,
        "recent_context": scoped_prerequisite_history(context.get("recent_context", [])),
        "observations": [scoped_prerequisite_observation(item) for item in context.get("observations", [])],
    }


def eligible_artifact_refs(session, owner_id, capabilities, references, *, current_results=False):
    """Apply Library eligibility to every MCP reference and require a grant for prior files."""
    if capabilities is None or not references:
        return references
    if not current_results and "artifacts" not in capabilities:
        return []

    from app.mcp_operations import library_artifacts_by_id

    ids = {item["snapshot"]["id"] for item in references}
    allowed = library_artifacts_by_id(session, owner_id, ids)
    return [item for item in references if item["snapshot"]["id"] in allowed]


def reply_controller(session, run, conversation):
    if run is None or conversation is None or run.owner_id != conversation.owner_id:
        return None
    tag = run.parameters.get("controller_tool_context") or {}
    if tag.get("tool") != "chat.reply" or not tag.get("root_id"):
        return None
    root = session.get(Run, tag["root_id"])
    if (
        root is not None
        and root.executor_type == "assistant_controller"
        and root.owner_id == conversation.owner_id
        and root.conversation_id == conversation.id
    ):
        return root
    return None


def reply_artifact_visible(session, owner_id, artifact_id):
    from app.mcp_operations import library_artifacts_by_id

    return bool(library_artifacts_by_id(session, owner_id, [artifact_id]))


def merged_reply_sources(records):
    """Carry recorded source provenance without storing another copy of the quoted text."""
    groups = {}
    for record in records:
        inherited = record.get("inherited_reply_sources", {})
        for key in REPLY_SOURCE_GRANTS:
            for source in (*record.get(key, ()), *inherited.get(key, ())):
                groups.setdefault(key, {})[json.dumps(source, sort_keys=True)] = source
    return {key: list(sources.values()) for key, sources in groups.items()}


def reply_sources_visible(session, owner_id, capabilities, parameters, *, current_root_id=None):
    from app.mcp_operations import library_artifacts_by_id

    references = []
    for key, sources in merged_reply_sources([parameters]).items():
        for source in sources:
            required = REPLY_SOURCE_GRANTS[key]
            if (
                key == "transcript_sources"
                and current_root_id is not None
                and source.get("current_root_id") == current_root_id
            ):
                # Current audio output can be read inline without the Library grant.
                required = {"audio"}
            if not required.issubset(capabilities) or not source.get("available"):
                return False
            artifacts = source.get("artifacts")
            if key == "transcript_sources":
                artifacts = [{"id": source.get("artifact_id"), "sha256": source.get("sha256")}]
            if not artifacts:
                return False
            references.extend(artifacts)
    if not references:
        return True
    allowed = library_artifacts_by_id(session, owner_id, {item.get("id") for item in references})
    return all(
        (artifact := allowed.get(item.get("id"))) is not None
        and artifact.sha256 == item.get("sha256")
        and all(getattr(artifact, key) == item[key] for key in ("relative_path", "size_bytes") if key in item)
        for item in references
    )


def controller_reply_sources_visible(session, root):
    capabilities = root.parameters.get("mcp_capabilities")
    return capabilities is None or reply_sources_visible(
        session, root.owner_id, capabilities, root.parameters
    )


def scope_legacy_task_history(messages):
    # Legacy Chat appended a single Python representation of browser Run
    # projections to each eligible assistant message. These were never scoped.
    return [
        {**message, "content": _LEGACY_TASK_HISTORY.sub("", message["content"])}
        if message["role"] == "assistant" and isinstance(message["content"], str)
        else message
        for message in messages
    ]


def scope_legacy_attachment_history(session, run, messages):
    from app.chat_attachments import ATTACHMENT_CONTEXT_SEPARATOR, inline_attachment_context

    marker = ATTACHMENT_CONTEXT_SEPARATOR.strip()
    if not any(message["role"] == "user" and marker in message["content"] for message in messages):
        return messages
    sources = session.scalars(
        select(Message)
        .where(
            Message.conversation_id == run.conversation_id,
            Message.role == "user",
            Message.created_at <= run.created_at,
            Message.metadata_json["user_text"].as_string().is_not(None),
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(200)
    )
    # Match the server's recorded expansion so ordinary typed text is retained.
    suffixes = {suffix for source in sources if (suffix := inline_attachment_context(source))}
    if not suffixes:
        return messages
    escaped = {json.dumps(suffix, ensure_ascii=False)[1:-1] for suffix in suffixes}
    suffixes = sorted(suffixes | escaped, key=len, reverse=True)
    result = []
    for message in messages:
        content = message["content"]
        if message["role"] == "user":
            for suffix in suffixes:
                content = content.replace(suffix, "")
        result.append({**message, "content": content})
    return result


def permitted_tool(name, capabilities):
    required = TOOL_SCOPES.get(name)
    return required is not None and required.issubset(capabilities)


def check_outcomes(outcomes, capabilities):
    from app.providers import ProviderError

    for outcome in outcomes:
        required = OUTCOME_SCOPES.get(outcome.kind)
        if required is None:
            raise ProviderError(f"MCP integrations cannot request the {outcome.kind} outcome")
        if outcome.kind == "audio" and outcome.soundtrack is not None:
            required = required | {"video"}
        missing = required.difference(capabilities)
        if missing:
            raise ProviderError(
                "This integration requires the "
                + ", ".join(sorted(missing))
                + " capability for the requested work"
            )
