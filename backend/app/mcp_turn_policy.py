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
    "inline_attachment_sources": {"artifacts"},
}
INLINE_ATTACHMENT_SCOPE = {"text": "documents", "pdf": "documents", "image": "images"}
CONTROLLER_REFERENCE_CHARS = 24000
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
    if (
        run is None
        or conversation is None
        or (run.owner_id, run.conversation_id) != (conversation.owner_id, conversation.id)
    ):
        return None
    tag = run.parameters.get("controller_tool_context") or {}
    if tag.get("tool") not in {"chat.reply", "audio.analyze"} or not tag.get("root_id"):
        return None
    root = session.get(Run, tag["root_id"])
    if (
        root is None
        or root.executor_type != "assistant_controller"
        or (root.owner_id, root.conversation_id) != (conversation.owner_id, conversation.id)
    ):
        return None
    if tag["tool"] == "chat.reply":
        return root

    # audio.analyze queues its Chat below the transcription, not directly below
    # the orchestrator. Resolve only that server-issued lineage, at both enqueue
    # (transcription) and dispatch (answer), not arbitrary audio descendants.
    source_id = run.parameters.get("audio_analysis_source_run_id")
    if run.executor_type == "chat" and source_id and source_id == run.parent_run_id:
        transcription = session.get(Run, source_id)
    elif run.executor_type == "whisper_transcribe":
        transcription = run
    else:
        return None
    if transcription is None or not (
        transcription.executor_type == "whisper_transcribe"
        and transcription.status == "succeeded"
        and transcription.parameters.get("answer_after_transcription") is True
    ):
        return None
    orchestrator = session.get(Run, transcription.parent_run_id) if transcription.parent_run_id else None
    if orchestrator is None or not (
        orchestrator.executor_type == "orchestrator"
        and orchestrator.status == "succeeded"
        and orchestrator.task_id == transcription.task_id == run.task_id
        and orchestrator.parameters.get("controller_parent_id") == root.id
        and orchestrator.metadata_json.get("plan", {}).get("action") == "audio.analyze"
        and orchestrator.metadata_json.get("child_run_id") == transcription.id
    ):
        return None
    setup = session.get(Run, orchestrator.parent_run_id) if orchestrator.parent_run_id else None
    if setup is None or not (
        setup.executor_type == "assistant_tool_setup"
        and setup.parent_run_id == root.id
        and setup.task_id == root.task_id
        and setup.metadata_json.get("child_run_id") == orchestrator.id
    ):
        return None
    if any(
        (node.owner_id, node.conversation_id) != (root.owner_id, root.conversation_id)
        or node.parameters.get("controller_tool_context") != tag
        for node in (run, transcription, orchestrator, setup)
    ):
        return None
    return root


def scoped_audio_answer_history(run):
    return (
        run.parameters.get("mcp_scoped_history") is True and run.parameters.get("mcp_plain_history") is True
    )


def audio_answer_has_proof(session, answer, conversation, controller):
    from app.audio_analysis import mcp_answer_source_available

    if not (
        controller is not None
        and controller.parameters.get("mcp_capabilities") is not None
        and (answer.parameters.get("controller_tool_context") or {}).get("tool") == "audio.analyze"
        and scoped_audio_answer_history(answer)
        and reply_controller(session, answer, conversation) is controller
        and mcp_answer_source_available(session, answer)
    ):
        return False
    transcription = session.get(Run, answer.parent_run_id)
    return (
        transcription.metadata_json.get("answer_run_id") == answer.id
        and answer.parameters["transcript_sources"][-1].get("current_root_id") == controller.id
        and answer.parameters["transcript_sources"][-1].get("artifact_id")
        == transcription.metadata_json.get("transcription", {}).get("artifacts", {}).get("txt")
    )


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


def inline_reply_sources(message) -> list[dict]:
    """Record only artifact receipts, never the text expanded into the prompt."""
    attachments = message.metadata_json.get("attachments") or ()
    if not attachments:
        return [{"available": False}]
    return [
        {
            "available": True,
            "kind": item["kind"],
            "artifacts": [{key: item[key] for key in ("id", "sha256", "size_bytes")}],
        }
        if isinstance(item, dict)
        and item.get("kind") in INLINE_ATTACHMENT_SCOPE
        and isinstance(item.get("id"), str)
        and isinstance(item.get("sha256"), str)
        and type(item.get("size_bytes")) is int
        else {"available": False}
        for item in attachments
    ]


def summary_inline_sources_unknown(session, conversation, summary_id):
    from app.conversation_summary import source_summary_runs, summary_uses_inline_attachments

    runs = source_summary_runs(session, conversation, summary_id)
    return runs is None or any(summary_uses_inline_attachments(session, run) for run in runs)


def _controller_inline_sources(session, run):
    from app.chat_attachments import ATTACHMENT_CONTEXT_SEPARATOR, inline_attachment_context

    unavailable = [{"available": False}]
    request = run.parameters.get("controller_request")
    user_id = request.get("user_message_id") if isinstance(request, dict) else None
    user = session.get(Message, user_id) if user_id else None
    if user is None or (user.run_id, user.conversation_id) != (run.id, run.conversation_id):
        return unavailable
    expanded = inline_attachment_context(user)
    if not expanded or expanded[:CONTROLLER_REFERENCE_CHARS] != run.parameters["reference_text"]:
        return unavailable
    # Read the full saved expansion, not the planner's possibly truncated copy.
    try:
        manifest = json.loads(expanded.removeprefix(ATTACHMENT_CONTEXT_SEPARATOR))
    except ValueError:
        return unavailable
    attachments = user.metadata_json.get("attachments") or []
    if not isinstance(manifest, list) or not manifest or len(manifest) != len(attachments):
        return unavailable
    snapshots = {
        snapshot["id"]: snapshot
        for item in run.parameters.get("controller_inputs") or ()
        if isinstance(item, dict)
        and item.get("origin") == "current_attachment"
        and item.get("source_message_id") == user.id
        and isinstance(snapshot := item.get("snapshot"), dict)
        and isinstance(snapshot.get("id"), str)
    }
    sources = inline_reply_sources(user)
    for entry, attachment, source in zip(manifest, attachments, sources, strict=True):
        if (
            not source["available"]
            or not isinstance(entry, dict)
            or any(entry.get(key) != attachment.get(key) for key in ("name", "kind"))
        ):
            return unavailable
        [reference] = source["artifacts"]
        snapshot = snapshots.get(reference["id"], {})
        if any(snapshot.get(key) != value for key, value in reference.items()):
            return unavailable
    return sources


def saved_reply_source_record(session, conversation, message):
    """Carry inline source receipts, or fail closed for identifiable legacy input."""
    metadata = message.metadata_json
    if not isinstance(metadata, dict):
        return {"inline_attachment_sources": [{"available": False}]}
    if not message.run_id or conversation.mcp_integration_id is None:
        return metadata
    run = session.get(Run, message.run_id)
    if run is None or (run.owner_id, run.conversation_id) != (conversation.owner_id, conversation.id):
        return {**metadata, "inline_attachment_sources": [{"available": False}]}
    from app.chat_attachments import ATTACHMENT_CONTEXT_SEPARATOR

    params = run.parameters
    if run.executor_type == "chat" and (
        params.get("audio_analysis_source_run_id")
        or (params.get("controller_tool_context") or {}).get("tool") == "audio.analyze"
    ):
        controller = reply_controller(session, run, conversation)
        if not audio_answer_has_proof(session, run, conversation, controller):
            return {**metadata, "transcript_sources": [{"available": False}]}
        metadata = {**metadata, "inherited_reply_sources": merged_reply_sources([params, metadata])}
    elif run.executor_type in {"chat", "assistant_controller"}:
        from app.assistant_controller_tools import saved_audio_observations_current

        if not saved_audio_observations_current(session, run, conversation):
            return {**metadata, "transcript_sources": [{"available": False}]}
    marker = ATTACHMENT_CONTEXT_SEPARATOR.strip()
    inline = merged_reply_sources([params, metadata]).get("inline_attachment_sources", [])
    if run.executor_type == "chat" and not params.get("reply_history_sources_version"):
        summary_id = (params.get("summary_source") or {}).get("id")
        if any(
            item.get("role") == "user" and marker in item.get("content", "")
            for item in params.get("messages", ())
            if isinstance(item, dict) and isinstance(item.get("content"), str)
        ) or (summary_id and summary_inline_sources_unknown(session, conversation, summary_id)):
            inline.append({"available": False})
    if run.executor_type == "assistant_controller" and marker in (params.get("reference_text") or ""):
        inline.extend(_controller_inline_sources(session, run))
    return {**metadata, "inline_attachment_sources": inline} if inline else metadata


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
            if key == "inline_attachment_sources":
                kind_scope = INLINE_ATTACHMENT_SCOPE.get(source.get("kind"))
                if kind_scope is None:
                    return False
                required = required | {kind_scope}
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
