"""Account- and integration-scoped projection of canonical Task and Run state."""

import hashlib
import json
from contextlib import closing
from itertools import batched
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, Field, model_validator
from sqlalchemy import and_, or_, select

from app.agent_outcome import alert_check_runs, alert_outcome, final_runs, superseded_failures
from app.assistant_controller import missing_outcomes, project_controller_results, verify_wrapper
from app.assistant_controller_tools import subtree
from app.dependencies import failed_prerequisites
from app.image_models import LEGACY as BUILTIN_IMAGE_MODELS
from app.mcp_operations import (
    DIRECT_MEDIA_TOOLS,
    DIRECT_RETRY_TOOLS,
    MAX_OPERATION_WAIT,
    SAME_TASK_WORKFLOW_TOOLS,
    TASK_SCOPED_TOOLS,
    ToolArguments,
    library_artifacts,
    recorded_library_artifacts,
)
from app.mcp_transfer import artifact_metadata
from app.mcp_turn_policy import reply_sources_visible, saved_reply_source_record, scoped_prerequisite_text
from app.media_retry_projection import (
    canonical_audio_run_id,
    current_recorded_attempt,
    is_registered_media_run,
    registered_media_stages,
    retire_attempts,
    retired_revision_runs,
)
from app.models import (
    Approval,
    Artifact,
    Conversation,
    McpOperation,
    Message,
    Run,
    RunDependency,
    RunEvent,
    Task,
)
from app.redact import redact, redact_obj
from app.resources import latest_resource_wait
from app.runtime_coordination import (
    SHARED_STARTUP_RESOURCE_OBSERVED_AT,
    managed_startup_waiting_for_resources,
)
from app.serialize import iso
from app.state import TERMINAL
from app.studio_assistant import NAME as STUDIO_ASSISTANT
from app.studio_assistant import child_tasks as assistant_studio_children
from app.studio_assistant import stage_runs as assistant_studio_runs
from app.studio_production import NAME as STUDIO_PRODUCTION
from app.studio_production import all_runs as studio_runs
from app.studio_production import production_progress
from app.task_control import cancel_task, forwarded_controller_tasks, stopped_task, unconfirmed_stop_run
from app.web_search import public_link

MAX_INLINE_TEXT_CHARS = 32_000
MAX_ARTIFACT_PAGE_ITEMS = 100
MAX_ARTIFACT_PAGE_BYTES = 128 * 1024
MEDIA_MODEL_PARAMETERS = ("image_model", "video_model", "speech_model", "avatar_model", "music_model")
MEDIA_MODEL_SETTINGS = ("width", "height", "steps", "frames", "duration_seconds")
FAILURE_STATUSES = {"failed", "interrupted", "partially_completed"}
_UNAVAILABLE_ASSISTANT_TEXT = object()


class OperationRequest(ToolArguments):
    operation_id: UUID


class OperationArtifactCursor(ToolArguments):
    after: AwareDatetime | None = None
    after_id: UUID | None = None

    @model_validator(mode="after")
    def validate_position(self):
        if (self.after is None) != (self.after_id is None):
            raise ValueError("Supply both after and after_id from next_artifact_cursor")
        return self


class StatusRequest(OperationRequest):
    artifact_limit: int = Field(default=MAX_ARTIFACT_PAGE_ITEMS, ge=1, le=MAX_ARTIFACT_PAGE_ITEMS)
    artifact_offset: int = Field(default=0, ge=0, le=2**31 - 1)
    artifact_cursor: OperationArtifactCursor | None = Field(
        default=None, description="Pass {} for the first chronological page, then use next_artifact_cursor"
    )
    assistant_message_offset: int | None = Field(
        default=None, ge=0, le=2**31 - 1, description="Continue at the reply's next_assistant_message_offset"
    )

    @model_validator(mode="after")
    def validate_artifact_paging(self):
        if self.artifact_cursor is not None and self.artifact_offset:
            raise ValueError("Use the operation artifact cursor or an offset")
        return self


class WaitRequest(StatusRequest):
    wait_seconds: float = Field(default=15, ge=0, le=MAX_OPERATION_WAIT, allow_inf_nan=False)


def current_media_attempt(session, root):
    try:
        return current_recorded_attempt(session, root)
    except ValueError as exc:
        raise HTTPException(409, "The current media attempt requires inspection in AI Station") from exc


def retired_avatar_attempts(session, speech, rows):
    child_id = speech.metadata_json.get("avatar_run_id")
    if child_id is None:
        return set()
    source = session.get(Run, child_id) if isinstance(child_id, str) else None
    if (
        source is None
        or source.parent_run_id != speech.id
        or source.owner_id != speech.owner_id
        or source.task_id != speech.task_id
        or source.conversation_id != speech.conversation_id
        or source.executor_type != "echomimic"
        or source.capability != "avatar.animate"
    ):
        raise HTTPException(409, "The current avatar render requires inspection in AI Station")
    _, chain = current_media_attempt(session, source)
    retired = set()
    retire_attempts(session, rows, chain, retired)
    return retired


def resolve_operation(session, control, identity, operation_id):
    operation = control.get(McpOperation, str(operation_id))
    if operation is None or operation.integration_id != identity.id:
        raise HTTPException(404, "Operation not found")
    root = session.get(Run, operation.run_id)
    if root is None or root.owner_id != identity.owner_id or root.task_id != operation.task_id:
        raise HTTPException(404, "Operation not found")
    if operation.tool in DIRECT_MEDIA_TOOLS and root.task.metadata_json.get("media_revisions"):
        from app.whole_avatar_jobs import final_run_id

        # A browser Resume publishes a new revision on the same Task. The
        # receipt still binds the integration to its original Run and Task.
        plan = root.task.metadata_json["media_plan"]
        target = final_run_id(plan) or plan.get("planner_run_id")
        current = session.get(Run, target) if target else None
        if (
            current is None
            or current.task_id != root.task_id
            or current.owner_id != root.owner_id
            or current.conversation_id != root.conversation_id
        ):
            raise HTTPException(409, "The current media revision requires inspection in AI Station")
        return operation, current, False
    if operation.tool in DIRECT_RETRY_TOOLS:
        current, _ = current_media_attempt(session, root)
        return operation, current, current.id != root.id
    return operation, root, False


def same_task_run_query(root):
    return select(Run).where(
        Run.task_id == root.task_id,
        Run.owner_id == root.owner_id,
        Run.conversation_id == root.conversation_id,
    )


def same_task_runs_by_id(session, root, identifiers):
    query = same_task_run_query(root)
    for group in batched(sorted(identifiers), 256):
        yield from session.scalars(query.where(Run.id.in_(group)))


def media_revision_history(session, root, original_run_id):
    task = root.task
    try:
        stage_ids = registered_media_stages(task)
    except ValueError as exc:
        raise HTTPException(409, "The media revision history requires inspection in AI Station") from exc
    if speech_id := canonical_audio_run_id(session, task, task.metadata_json["media_plan"]):
        stage_ids.add(speech_id)
    registered = {
        run.id: run
        for run in same_task_runs_by_id(session, root, stage_ids | {original_run_id})
        if run.id == original_run_id or is_registered_media_run(run, stage_ids, {})
    }
    prompt_run_ids = {
        receipt[key]
        for run in registered.values()
        if (receipt := run.metadata_json.get("prompt_translation"))
        for key in ("preparation_run_id", "review_run_id")
        if receipt.get(key)
    }
    prompt_runs = same_task_runs_by_id(session, root, prompt_run_ids)
    # The review must match its already verified preparation parent.
    for run in sorted(prompt_runs, key=lambda run: run.executor_type == "media_translation_apply"):
        if is_registered_media_run(run, stage_ids, registered):
            registered[run.id] = run
    return registered.values()


def operation_runs(session, root):
    if root.executor_type == STUDIO_PRODUCTION:
        rows = studio_runs(session, root)
        return [root, *(run for run in rows if run.id != root.id)]
    rows = {root.id: root}
    task_runs = session.scalars(
        same_task_run_query(root)
        .order_by(Run.status.in_(TERMINAL), Run.created_at.desc(), Run.id.desc())
        .limit(1024)
    )
    # Prefer active and recent Runs in a Task with many attempts, then present
    # the retained history chronologically after the current root.
    rows.update((run.id, run) for run in sorted(task_runs, key=lambda run: (run.created_at, run.id)))
    if root.executor_type == "assistant_controller":
        for step in root.metadata_json.get("controller_steps", []):
            for run in subtree(session, root, step["run_id"]):
                rows[run.id] = run
                if run.executor_type == STUDIO_ASSISTANT:
                    # The planner sees one final-output tool. Status follows its
                    # verified child registry, as the canonical Stop service does.
                    verify_wrapper(session, run)
                    for kind, primary in assistant_studio_children(session, run):
                        for child in assistant_studio_runs(session, kind, primary):
                            if child.owner_id == root.owner_id:
                                rows[child.id] = child
        if root.status == "canceled":
            # Stop also reaches Task-local Runs without controller parentage,
            # such as a model loader created for one of the tool's Runs.
            cleanup = session.scalars(
                select(Run)
                .join(Task, Task.id == Run.task_id)
                .where(
                    Run.task_id.in_(forwarded_controller_tasks(root.id)),
                    Run.owner_id == root.owner_id,
                    Task.owner_id == root.owner_id,
                    Run.conversation_id == root.conversation_id,
                    Run.cancellation_requested_at.is_not(None),
                )
                .order_by(Run.status.in_(TERMINAL), Run.created_at.desc(), Run.id.desc())
                .limit(1024)
            )
            rows.update((run.id, run) for run in sorted(cleanup, key=lambda run: (run.created_at, run.id)))
    return list(rows.values())


def operation_resource_wait(session, rows, owner_id):
    own = latest_resource_wait(rows)
    observations = [own] if own else []
    for run in rows:
        if run.executor_type == "llama_wait" and run.status == "queued":
            checked_at = run.metadata_json.get(SHARED_STARTUP_RESOURCE_OBSERVED_AT)
            if isinstance(checked_at, str):
                observations.append({"run_id": run.id, "reason": "model_startup", "checked_at": checked_at})
    if observations:
        return max(observations, key=lambda value: value.get("checked_at") or "")
    consumers = [
        run.id
        for run in rows
        if run.status == "queued"
        and isinstance(endpoint := run.parameters.get("endpoint"), str)
        and endpoint.startswith("llamacpp:")
    ]
    if not consumers:
        return None
    # Same-account consumers can directly depend on a load outside this operation.
    # Select only an owned consumer ID, using the same parked-load test as the readiness worker.
    consumer = session.scalar(
        select(RunDependency.run_id)
        .join(Run, Run.id == RunDependency.prerequisite_id)
        .where(
            RunDependency.run_id.in_(consumers),
            RunDependency.require_success.is_(True),
            Run.owner_id == owner_id,
            Run.task_id.not_in({run.task_id for run in rows}),
            Run.executor_type == "llama_load",
            managed_startup_waiting_for_resources(),
        )
        .order_by(RunDependency.run_id)
        .limit(1)
    )
    return {"run_id": consumer, "reason": "model_startup"} if consumer else None


def operation_status(root, rows, resource_wait):
    if root.status == "succeeded" and root.metadata_json.get("controller_outcome") == "clarify":
        return "waiting_for_clarification"
    if root.status in TERMINAL:
        return root.status
    # Recovery may queue an owned process for inspection while Stop is pending.
    if any(
        run.status not in TERMINAL
        and (
            run.status == "cancel_requested"
            or run.cancellation_requested_at is not None
            or run.metadata_json.get("cancel_on_resume") is True
        )
        for run in rows
    ):
        return "cancel_requested"
    if any(run.status == "waiting_for_approval" for run in rows):
        return "waiting_for_approval"
    if any(run.status == "running" for run in rows):
        return "running"
    if any(run.status in {"claimed", "preparing"} for run in rows):
        return "preparing"
    if resource_wait is not None:
        return "waiting_for_resources"
    if root.status == "waiting_for_tool":
        # The coordinator needs a new claim even when its last stage has finished.
        return "queued"
    return root.status


def operation_artifact_scope(root, rows, *, artifact_ids=None, complete_only=False, historical=False):
    query = recorded_library_artifacts(root.owner_id) if historical else library_artifacts(root.owner_id)
    if artifact_ids is not None:
        return query.where(Artifact.id.in_(artifact_ids))
    if root.executor_type == STUDIO_PRODUCTION:
        run_ids = [run.id for run in rows if not complete_only or run.status == "succeeded"]
    else:
        # Artifact paging uses the full scoped Task history.
        run_ids = same_task_run_query(root).with_only_columns(Run.id)
        if complete_only:
            run_ids = run_ids.where(Run.status == "succeeded")
    query = query.where(Artifact.run_id.in_(run_ids))
    if root.executor_type == "agent_workflow":
        metadata = Artifact.metadata_json
        query = query.where(
            metadata["workflow"].as_boolean().is_not(True),
            metadata["document_extract"].as_boolean().is_not(True),
            metadata["tool"].as_string().is_distinct_from("read_documents"),
            metadata["agent_media"].as_boolean().is_not(True),
        )
    if complete_only:
        query = query.where(Artifact.metadata_json["partial"].as_boolean().is_not(True))
    return query


def has_recorded_output(session, root, rows, controller, completed_studio_steps):
    artifact_ids = None
    if root.executor_type == "assistant_controller":
        if controller is None:
            controller, completed_studio_steps = project_controller_results(session, root, all_artifacts=True)
        artifact_ids = {item["id"] for item in controller["artifacts"]}
        artifact_ids.update(item["artifact_id"] for item in completed_studio_steps.values())
        for step in root.metadata_json.get("controller_steps", []):
            artifact_ids.update(item["snapshot"]["id"] for item in step.get("artifacts", []))
    query = operation_artifact_scope(
        root,
        rows,
        artifact_ids=artifact_ids,
        complete_only=root.executor_type == STUDIO_PRODUCTION,
        historical=True,
    )
    return session.scalar(select(query.exists()))


def operation_artifact_page(session, query, *, offset, limit, cursor=None, controller=None):
    if query is None:
        return []
    if controller is not None and cursor is None:
        allowed = {artifact.id: artifact for artifact in session.scalars(query)}
        artifacts = [allowed[item["id"]] for item in controller["artifacts"] if item["id"] in allowed]
        return artifacts[offset : offset + limit + 1]
    if cursor is not None and cursor.after is not None:
        query = query.where(
            or_(
                Artifact.created_at > cursor.after,
                and_(Artifact.created_at == cursor.after, Artifact.id > str(cursor.after_id)),
            )
        )
    return list(
        session.scalars(query.order_by(Artifact.created_at, Artifact.id).offset(offset).limit(limit + 1))
    )


def linked_artifacts(session, query, ids):
    if query is None or not ids:
        return {}
    return {artifact.id: artifact for artifact in session.scalars(query.where(Artifact.id.in_(ids)))}


def soundtrack_mixes(session, owner_id, query, artifacts):
    if query is None:
        return []
    renders = select(Run.id).where(
        Run.owner_id == owner_id,
        Run.status == "succeeded",
        Run.executor_type.in_(("effects_preview", "timeline_render")),
    )
    mixes = list(
        session.scalars(
            query.where(
                Artifact.artifact_type == "video", renders.where(Run.id == Artifact.run_id).exists()
            ).order_by(Artifact.created_at, Artifact.id)
        )
    )
    if not mixes:
        return []
    render_ids = {artifact.run_id for artifact in mixes}
    parent_runs = renders.with_only_columns(Run.parent_run_id).where(Run.id.in_(render_ids))
    runs = {
        run.id: run
        for run in session.scalars(
            select(Run).where(Run.owner_id == owner_id, or_(Run.id.in_(render_ids), Run.id.in_(parent_runs)))
        )
    }
    # Put this page's renders first so a compact receipt still indexes the current page.
    page_order = {artifact.id: index for index, artifact in enumerate(artifacts)}
    mixes.sort(key=lambda artifact: page_order.get(artifact.id, len(page_order)))
    visible = {artifact.id: artifact for artifact in artifacts}
    parent_ids = {parent for artifact in mixes for parent in artifact.parent_artifact_ids}
    if off_page := parent_ids - visible.keys():
        # A verified mix can use a Library source from another operation.
        visible.update(linked_artifacts(session, library_artifacts(owner_id), off_page))
    result = []
    for artifact in mixes:
        mix = runs[artifact.run_id]
        stem = runs.get(mix.parent_run_id)
        if (
            stem is None
            or stem.status != "succeeded"
            or stem.task_id != mix.task_id
            or stem.conversation_id != mix.conversation_id
        ):
            continue
        if (
            mix.executor_type == "timeline_render"
            and stem.executor_type == "assistant_tool_setup"
            and stem.metadata_json.get("child_run_id") == mix.id
            and (score_mix := stem.parameters.get("score_mix"))
        ):
            source = score_mix["video"]["id"]
            score = score_mix["score"]["id"]
            if set(artifact.parent_artifact_ids) == {source, score}:
                result.append(
                    {
                        "kind": "music",
                        "video_artifact_id": artifact.id,
                        "run_id": mix.id,
                        "source_video_artifact_id": source if source in visible else None,
                        "soundtrack_artifact_id": score if score in visible else None,
                    }
                )
            continue
        if (
            stem.executor_type != "mmaudio_effects"
            or stem.metadata_json.get("effects_preview_run_id") != mix.id
        ):
            continue
        parents = [visible[identity] for identity in artifact.parent_artifact_ids if identity in visible]
        source = next(
            (parent.id for parent in parents if parent.id == stem.parameters.get("video_artifact_id")), None
        )
        sound = next(
            (parent.id for parent in parents if parent.artifact_type == "audio" and parent.run_id == stem.id),
            None,
        )
        result.append(
            {
                "video_artifact_id": artifact.id,
                "run_id": mix.id,
                "source_video_artifact_id": source,
                "soundtrack_artifact_id": sound,
            }
        )
    return result


def failed_controller_steps(root, completed_studio_steps):
    failures = []
    for step in root.metadata_json.get("controller_steps", []):
        observation = step.get("observation") or {}
        if observation.get("status") != "failed" or step["index"] in completed_studio_steps:
            continue
        failures.append(
            {
                "tool": step["tool"],
                "run_id": (observation.get("studio_stop") or {}).get("run_id", step["run_id"]),
                "errors": [
                    {
                        "capability": error["capability"],
                        "status": error["status"],
                        "message": redact(scoped_prerequisite_text(error.get("error") or ""))[:1000],
                    }
                    for error in observation.get("errors", [])[:4]
                ],
            }
        )
    return failures


def remaining_controller_outcomes(root, completed_studio_steps):
    outcomes = root.metadata_json.get("controller_outcomes", [])
    if not outcomes:
        return []
    observations = []
    for step in root.metadata_json.get("controller_steps", []):
        observed = step.get("observation") or {}
        completed = completed_studio_steps.get(step["index"])
        if completed and observed.get("status") != "succeeded":
            observed = {
                "tool": "studio.produce",
                "status": "succeeded",
                "produced_types": ["video"],
                "studio_outcome_index": completed["outcome_index"],
            }
        if observed:
            observations.append(observed)
    return [
        {key: item[key] for key in ("kind", "remaining", "soundtrack") if key in item}
        for item in missing_outcomes(observations, outcomes)
    ]


def media_scene_progress(session, scenes, runs_by_id):
    result = []
    for scene in scenes:
        item = {
            key: scene[key]
            for key in ("index", "duration_seconds", "status", "completed_segments", "total_segments")
        }
        if wait := scene.get("resource_wait"):
            item["resource_wait"] = {"run_id": wait["run_id"], "reason": wait.get("reason")}
        if failed := runs_by_id.get(scene.get("failed_run_id")):
            item["error"] = execution_error(session, causal_failure(session, failed, runs_by_id.values()))
        result.append(item)
    return result


def media_job_progress(session, query, rows, artifacts):
    from app.media_jobs import job_view

    visible_ids = {artifact.id for artifact in artifacts}
    runs_by_id = {run.id: run for run in rows}
    tasks = session.scalars(
        select(Task)
        .where(
            Task.id.in_({run.task_id for run in rows}),
            Task.metadata_json["media_plan"].as_string().is_not(None),
        )
        .order_by(Task.created_at, Task.id)
    )
    results = []
    for task in tasks:
        job = job_view(session, task)
        digest = {
            key: job[key]
            for key in (
                "task_id",
                "revision",
                "kind",
                "status",
                "duration_seconds",
                "completed_segments",
                "total_segments",
            )
        }
        if job.get("mode") == "whole_recording":
            digest.update({key: job[key] for key in ("mode", "completed_stages", "total_stages")})
        if scenes := job.get("scenes"):
            digest["scenes"] = media_scene_progress(session, scenes, runs_by_id)
        final_id = job.get("final_artifact_id")
        if final_id:
            digest["final_artifact_id"] = final_id
        results.append(digest)
    final_ids = {item["final_artifact_id"] for item in results if "final_artifact_id" in item}
    visible_ids.update(linked_artifacts(session, query, final_ids - visible_ids))
    for item in results:
        if item.get("final_artifact_id") not in visible_ids:
            item.pop("final_artifact_id", None)
    return results


def public_sources(sources):
    return [
        redact_obj(source)
        for source in sources[:6]
        if (url := public_link(source.get("url"))) is not None and redact(url) == url
    ]


def research_output(session, identity, operation, root, controller, artifact_query):
    if "research" not in identity.capabilities:
        return {}
    if operation.tool == "web_research":
        observed = root.metadata_json.get("web_search")
        if observed is None:
            return {"web_research": None}
        result = {
            key: redact_obj(observed[key])
            for key in ("query", "provider", "searched_at", "partial")
            if key in observed
        }
        result["sources"] = public_sources(observed["sources"])
        artifact_id = observed.get("artifact_id")
        if artifact_id and linked_artifacts(session, artifact_query, [artifact_id]):
            result["artifact_id"] = artifact_id
        return {"web_research": result}
    steps = [
        {"tool": step["tool"], "run_id": step["run_id"], "sources": links}
        for step in (controller or {}).get("controller_steps", [])
        if step["status"] == "succeeded"
        and step["tool"] in {"web.search", "web.read", "web.image_search", "web.image_import"}
        and (links := public_sources(step["sources"]))
    ]
    return {"research_steps": steps} if steps else {}


def transcription_outputs(session, query, runs, owner_id):
    reports = {
        run.id: report
        for run in runs
        if run.status == "succeeded" and (report := run.metadata_json.get("transcription")) is not None
    }
    saved_files = {
        run_id: {
            kind: identity
            for kind, identity in report.get("artifacts", {}).items()
            if kind in {"txt", "srt", "json"}
        }
        for run_id, report in reports.items()
    }
    available = linked_artifacts(
        session, query, {identity for files in saved_files.values() for identity in files.values()}
    )
    # An audio grant can deliver current inline text without granting file transfers.
    text_sources = (
        available
        if query is not None
        else linked_artifacts(
            session,
            library_artifacts(owner_id),
            {files["txt"] for files in saved_files.values() if "txt" in files},
        )
    )
    remaining = MAX_INLINE_TEXT_CHARS
    outputs = {}
    for run_id, report in reports.items():
        files = {
            kind: identity
            for kind, identity in saved_files[run_id].items()
            if identity in available and available[identity].run_id == run_id
        }
        source = text_sources.get(saved_files[run_id].get("txt"))
        text_available = (
            source is not None
            and source.run_id == run_id
            and source.artifact_type == "text"
            and source.mime_type == "text/plain"
            and source.sha256 == hashlib.sha256(report["text"].encode("utf-8")).hexdigest()
        )
        text = redact(report["text"]) if text_available else ""
        if not text_available:
            files.pop("txt", None)
        outputs[run_id] = {
            "text": text[:remaining],
            "language": report["language"],
            "duration_seconds": report["duration_seconds"],
            "truncated": len(text) > remaining,
            **({"source_unavailable": True} if not text_available else {}),
            **({"artifact_ids": files} if files else {}),
        }
        remaining -= len(outputs[run_id]["text"])
    return outputs


def chat_transcriptions(session, root, query):
    runs = (
        run
        for step in root.metadata_json.get("controller_steps", [])
        if step["tool"] == "audio.transcribe"
        for run in subtree(session, root, step["run_id"])
        if run.executor_type == "whisper_transcribe"
    )
    return [
        {"run_id": run_id, **result}
        for run_id, result in transcription_outputs(session, query, runs, root.owner_id).items()
    ]


def assistant_text(session, root, rows, capabilities):
    if root.conversation_id is None:
        return None
    conversation = None
    if any(step["tool"] == "audio.analyze" for step in root.metadata_json.get("controller_steps", ())):
        conversation = session.get(Conversation, root.conversation_id)
        if conversation is None or conversation.owner_id != root.owner_id:
            return _UNAVAILABLE_ASSISTANT_TEXT
    uses_child_reply = root.metadata_json.get("controller_outcome") == "replied"
    original_response = Message.run_id == root.id
    response = original_response
    if uses_child_reply:
        response = or_(original_response, Message.metadata_json["controller_root_id"].as_string() == root.id)
    statement = (
        select(Message)
        .where(
            Message.conversation_id == root.conversation_id,
            Message.run_id.in_([run.id for run in rows]),
            Message.role == "assistant",
            Message.content != "",
            response,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .execution_options(yield_per=30)
    )
    with closing(session.scalars(statement)) as responses:
        for message in responses:
            metadata = message.metadata_json
            if not isinstance(metadata, dict):
                return _UNAVAILABLE_ASSISTANT_TEXT
            if any(metadata.get(key) for key in ("superseded", "controller_internal", "partial")):
                continue
            if metadata.get("controller_reply_delivered") and not (
                uses_child_reply and metadata.get("controller_root_id") == root.id
            ):
                continue
            if not reply_sources_visible(
                session,
                root.owner_id,
                capabilities,
                saved_reply_source_record(session, conversation, message)
                if conversation is not None
                else metadata,
                current_root_id=root.id,
            ):
                return _UNAVAILABLE_ASSISTANT_TEXT
            return redact(scoped_prerequisite_text(message.content))
    return _UNAVAILABLE_ASSISTANT_TEXT if uses_child_reply else None


def assistant_reply_page(message, offset):
    start = offset or 0
    result = {"assistant_message_offset": start} if offset is not None else {}
    if message is _UNAVAILABLE_ASSISTANT_TEXT:
        return {**result, "assistant_message": None, "assistant_message_source_unavailable": True}
    if start > len(message or ""):
        raise HTTPException(422, "Character offset exceeds the saved assistant reply")
    end = start + MAX_INLINE_TEXT_CHARS
    result["assistant_message"] = message[start:end] if message is not None else None
    if message and end < len(message):
        result.update(assistant_message_truncated=True, next_assistant_message_offset=end)
    return result


def model_snapshot(run, key):
    parameters = run.parameters
    snapshot = parameters.get(key)
    if (
        snapshot is not None
        or key != "image_model"
        or run.executor_type != "photo_pipe"
        or parameters.get("model_id") is not None
    ):
        return snapshot
    # Built-in photo Runs record backend and mode instead of a registry snapshot.
    for identifier, choice in BUILTIN_IMAGE_MODELS.items():
        if choice["backend"] == parameters.get("backend") and parameters.get("mode") in choice["modes"]:
            return {"definition_id": identifier, "name": choice["name"]}
    return None


def selected_model(root):
    for key in ("controller_request", *MEDIA_MODEL_PARAMETERS, "definition"):
        item = model_snapshot(root, key)
        if isinstance(item, dict):
            model = item.get("model") or item.get("name")
            if isinstance(model, str) and model:
                return redact(model)[:200]
    name = root.parameters.get("model")
    return redact(name)[:200] if isinstance(name, str) and name else None


def media_models(rows):
    result = []
    for run in rows:
        for key in MEDIA_MODEL_PARAMETERS:
            snapshot = model_snapshot(run, key)
            if not isinstance(snapshot, dict):
                continue
            model_id, name = snapshot.get("definition_id"), snapshot.get("name")
            if not isinstance(model_id, str) or not isinstance(name, str):
                continue
            result.append(
                {
                    "run_id": run.id,
                    "capability": run.capability,
                    "model_id": model_id,
                    "model": redact(name)[:200],
                    "settings": {
                        field: run.parameters[field]
                        for field in MEDIA_MODEL_SETTINGS
                        if type(run.parameters.get(field)) is int
                    },
                }
            )
    return result


def model_startup_failure(run):
    if run.executor_type == "llama_load":
        return True
    if run.executor_type == "llama_wait":
        return run.parameters.get("target", "ready") == "ready"
    model = run.parameters.get("model")
    return (
        run.executor_type == "assistant_decision"
        and run.error_type == "PrerequisiteFailed"
        and isinstance(model, str)
        and model.startswith("llamacpp:")
    )


def has_failure(run):
    return bool(run.error_type) or run.status == "interrupted"


def causal_failure(session, failure, rows):
    if failure is None:
        return None
    owned = {run.id: run for run in rows if has_failure(run)}
    if failure.executor_type == "assistant_controller" and failure.status == "interrupted":
        stopped = owned.get(failure.metadata_json.get("controller_studio_stop_run_id"))
        if stopped and unconfirmed_stop_run(failure, (stopped,)) is not None:
            return stopped
    if (
        failure.executor_type == "assistant_controller"
        and failure.error_type == "ValueError"
        and failure.metadata_json.get("controller_phase") == "decision"
    ):
        decision = owned.get(failure.metadata_json.get("decision_run_id"))
        if (
            decision is not None
            and decision.parent_run_id == failure.id
            and decision.executor_type == "assistant_decision"
            and model_startup_failure(decision)
        ):
            failure = decision
    if failure.error_type != "PrerequisiteFailed":
        return failure
    pending = [failure]
    visited = {failure.id}
    for candidate in pending:
        if candidate.error_type != "PrerequisiteFailed":
            return candidate
        for identity in failed_prerequisites(session, candidate):
            if identity in owned and identity not in visited:
                pending.append(owned[identity])
                visited.add(identity)
    return failure


def interruption_reason(session, run):
    # A Run can retain interruption events from an earlier execution.
    event = session.execute(
        select(RunEvent.event_type, RunEvent.payload["reason"].as_string().label("reason"))
        .where(RunEvent.run_id == run.id, RunEvent.event_type.in_(("run.interrupted", "run.requeued")))
        .order_by(RunEvent.sequence.desc())
        .limit(1)
    ).first()
    if (
        event is not None
        and event.event_type == "run.interrupted"
        and isinstance(event.reason, str)
        and event.reason.strip()
    ):
        return event.reason
    return "The Run was interrupted. Inspect this Run in AI Station."


def execution_error(session, run):
    failure = {"type": run.error_type or "Interrupted", "run_id": run.id}
    if run.error_type == "ImageModelSelectionError":
        failure.update(
            code="invalid_image_model",
            stage="image_model_selection",
            retryable=False,
            message=redact(run.error_message or "The requested image model could not be verified.")[:2000],
            guidance=(
                "Report the unavailable or ambiguous choice. Use list_image_generation_models to check the catalog. "
                "Only submit a new request after the model choice is corrected or the user delegates it. "
                "Do not replace a requested model with guesses."
            ),
        )
    elif model_startup_failure(run):
        failure.update(
            stage="model_startup",
            message="The selected model did not start. Inspect its setup in AI Station.",
        )
    elif run.error_type == "PrerequisiteFailed":
        # The scheduler records prerequisite IDs, including shared Runs in other operations.
        failure["message"] = "A required Run did not succeed. Inspect this Run in AI Station."
    elif not run.error_message and run.metadata_json.get("cleanup_requires_inspection") is True:
        failure["message"] = "Cleanup could not be confirmed. Inspect this Run in AI Station."
    else:
        message = run.error_message
        if not message and run.status == "interrupted":
            message = interruption_reason(session, run)
        failure["message"] = redact(scoped_prerequisite_text(message or ""))[:2000]
    return failure


def task_operation_status(root, rows, resource_wait, *, alert_runs=()):
    active = [run for run in rows if run.status not in TERMINAL]
    # The Task can be stopped while a notification check follows a completed report.
    if root.task.metadata_json.get("stop_requested_at") and (active or not alert_runs):
        return ("cancel_requested" if active else "canceled"), not active
    if active:
        return operation_status(active[0], rows, resource_wait), False
    failed = next((run for run in rows if run.status in {"failed", "interrupted"}), None)
    canceled = next((run for run in rows if run.status == "canceled"), None)
    return operation_status(failed or canceled or root, rows, resource_wait), True


def denied_approval_runs(session, owner_id, rows):
    canceled = [run.id for run in rows if run.status == "canceled"]
    if not canceled:
        return []
    denied = set(
        session.scalars(
            select(Approval.run_id).where(
                Approval.owner_id == owner_id,
                Approval.run_id.in_(canceled),
                Approval.resolution == "denied",
            )
        )
    )
    return [run_id for run_id in canceled if run_id in denied]


def pending_approval_details(session, owner_id, runs):
    if not runs:
        return []
    actions = dict(
        session.execute(
            select(Approval.run_id, Approval.action)
            .where(
                Approval.owner_id == owner_id,
                Approval.run_id.in_([run.id for run in runs]),
                Approval.resolution == "pending",
            )
            .order_by(Approval.requested_at, Approval.id)
        ).all()
    )
    return [
        {"run_id": run.id, "action": actions[run.id], "capability": run.capability}
        for run in runs
        if run.id in actions
    ]


def operation_poll_action(operation_id):
    return {"tool": "get_status", "operation_id": operation_id, "suggested_poll_interval_seconds": 3}


def run_timing(run):
    started, finished = run.started_at, run.finished_at
    execution_ms = None
    if started is not None and finished is not None and finished >= started:
        execution_ms = round((finished - started).total_seconds() * 1000)
    return {
        "run_id": run.id,
        "queued_at": iso(run.queued_at),
        "started_at": iso(started),
        "finished_at": iso(finished),
        "execution_ms": execution_ms,
    }


def get_operation(session, control, identity, operation_id, *, origin=None, page=None):
    operation, root, retried = resolve_operation(session, control, identity, operation_id)
    rows = operation_runs(session, root)
    resumed_media = operation.tool in DIRECT_MEDIA_TOOLS and bool(
        root.task.metadata_json.get("media_revisions")
    )
    if resumed_media:
        history = {run.id: run for run in rows}
        history.update((run.id, run) for run in media_revision_history(session, root, operation.run_id))
        history.pop(root.id)
        rows = [root, *sorted(history.values(), key=lambda run: (run.created_at, run.id))]
    outcome_runs = rows
    agent_runs = None
    alert_runs = []
    retired_runs = set()
    if retried:
        # Keep older attempts in the receipt's history while deriving the
        # outcome from the current attempt and its owned child Runs.
        current_ids = {run.id for run in subtree(session, root, root.id) if run.task_id == root.task_id}
        outcome_runs = [run for run in rows if run.id in current_ids]
    elif resumed_media:
        retired_runs = retired_revision_runs(session, root.task, rows)
        outcome_runs = [run for run in rows if run.id not in retired_runs]
    elif (
        operation.tool == "generate_avatar"
        and root.executor_type == "chatterbox"
        and root.parameters.get("avatar_after_speech")
    ):
        # Speech stays at the head of the receipt, while a render can be retried on its Task.
        retired_runs = retired_avatar_attempts(session, root, rows)
        outcome_runs = [run for run in rows if run.id not in retired_runs]
    elif operation.tool == "run_agent":
        agent_runs = [run for run in rows if run.agent_id == root.agent_id]
        alert_runs = alert_check_runs(session, agent_runs)
        check_ids = {run.id for run in alert_runs}
        agent_runs = [run for run in agent_runs if run.id not in check_ids]
        retired_runs = superseded_failures(session, agent_runs)
        agent_runs = [run for run in agent_runs if run.id not in retired_runs]
        outcome_runs = [run for run in rows if run.id not in check_ids and run.id not in retired_runs]
    resource_wait = operation_resource_wait(session, outcome_runs, identity.owner_id)
    controller, completed_studio_steps = (
        project_controller_results(session, root, all_artifacts=True)
        if root.executor_type == "assistant_controller" and identity.capabilities & {"artifacts", "research"}
        else (None, {})
    )
    if has_failure(root):
        failure = root
    else:
        failure = next((run for run in reversed(outcome_runs) if has_failure(run)), None)
    offset = page.artifact_offset if page else 0
    limit = page.artifact_limit if page else MAX_ARTIFACT_PAGE_ITEMS
    cursor = page.artifact_cursor if page else None
    reply_offset = page.assistant_message_offset if page else None
    can_deliver = "artifacts" in identity.capabilities
    query = None
    if root.executor_type == STUDIO_PRODUCTION:
        status, published, studio_failure = production_progress(session, root, rows)
        failure = studio_failure or failure
        done = not any(run.status not in TERMINAL for run in rows)
        if not done and status != "cancel_requested":
            status = operation_status(
                next(run for run in rows if run.status not in TERMINAL), rows, resource_wait
            )
        if published is not None and can_deliver:
            query = library_artifacts(identity.owner_id).where(Artifact.id == published.id)
        elif can_deliver and (
            status == "cancel_requested" or (done and status in {"failed", "interrupted", "canceled"})
        ):
            query = operation_artifact_scope(root, rows, complete_only=True)
    else:
        if can_deliver:
            artifact_ids = (
                [item["id"] for item in controller["artifacts"]] if controller is not None else None
            )
            query = operation_artifact_scope(root, rows, artifact_ids=artifact_ids)
        if operation.tool in SAME_TASK_WORKFLOW_TOOLS and (root.id == operation.run_id or retried):
            status, done = task_operation_status(root, outcome_runs, resource_wait, alert_runs=alert_runs)
        else:
            status = operation_status(root, outcome_runs, resource_wait)
            done = root.status in TERMINAL
    # A successful agent coordinator only confirms that its steps were published.
    missing_agent_result = (
        status == "succeeded" and agent_runs is not None and not final_runs(root, agent_runs)
    )
    if missing_agent_result:
        status = "interrupted"
    candidates = operation_artifact_page(
        session, query, offset=offset, limit=limit, cursor=cursor, controller=controller
    )
    if status == "canceled" and any(
        run.cancellation_requested_at is not None and run.status not in TERMINAL for run in rows
    ):
        status, done = "cancel_requested", False
    if done:
        if status == "canceled":
            unconfirmed = unconfirmed_stop_run(root, rows, exclude_run_ids=retired_runs)
            if unconfirmed is not None:
                status, failure = "interrupted", unconfirmed
        if status in {"failed", "interrupted"} and (
            candidates or has_recorded_output(session, root, rows, controller, completed_studio_steps)
        ):
            status = "partially_completed"
        cause = causal_failure(session, failure, outcome_runs)
        # A dependent can record a prerequisite failure after a Run is interrupted.
        if (
            status == "failed"
            and (failure is root or root.executor_type == STUDIO_PRODUCTION)
            and cause is not None
            and cause.status == "interrupted"
        ):
            status = "interrupted"
        failure = cause
    next_action = None
    waiting = [run for run in outcome_runs if run.status == "waiting_for_approval"]
    approval_runs = [run.id for run in waiting]
    pending_approvals = pending_approval_details(session, identity.owner_id, waiting)
    denied_runs = denied_approval_runs(session, identity.owner_id, rows)
    if status == "waiting_for_clarification":
        next_action = {"tool": "chat", "conversation_id": root.conversation_id}
    elif status == "waiting_for_approval":
        next_action = {"action": "review_approval_in_ai_station", "run_ids": approval_runs}
    elif (
        done
        and status in FAILURE_STATUSES
        and failure is not None
        and failure.error_type == "ImageModelSelectionError"
        and "images" in identity.capabilities
    ):
        next_action = {"tool": "list_image_generation_models"}
    elif done and status in FAILURE_STATUSES and failure is not None and model_startup_failure(failure):
        next_action = {"action": "inspect_model_setup_in_ai_station", "run_id": failure.id}
    elif not done:
        next_action = operation_poll_action(operation.id)
        if cursor is not None:
            next_action.update(
                artifact_cursor=cursor.model_dump(mode="json", exclude_none=True), artifact_limit=limit
            )
        elif offset or limit != MAX_ARTIFACT_PAGE_ITEMS:
            next_action.update(artifact_offset=offset, artifact_limit=limit)
        if reply_offset is not None:
            next_action["assistant_message_offset"] = reply_offset
    metadata = []
    remaining = MAX_ARTIFACT_PAGE_BYTES
    for artifact in candidates[:limit]:
        item = artifact_metadata(
            artifact, origin=origin, operation_id=operation.id, conversation_id=operation.conversation_id
        )
        remaining -= len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if metadata and remaining < 0:
            break
        metadata.append(item)
    artifacts = candidates[: len(metadata)]
    has_more = len(metadata) < len(candidates)
    paging = {}
    if cursor is not None:
        last = metadata[-1] if has_more else None
        paging["next_artifact_cursor"] = (
            {"after": last["created_at"], "after_id": last["id"]} if last else None
        )
    elif has_more or offset or limit < MAX_ARTIFACT_PAGE_ITEMS:
        paging["next_artifact_offset"] = offset + len(metadata) if has_more else None
    mixes = soundtrack_mixes(session, identity.owner_id, query, artifacts)
    media = media_job_progress(session, query, rows, artifacts) if "video" in identity.capabilities else []
    transcripts = (
        chat_transcriptions(session, root, query)
        if root.executor_type == "assistant_controller" and "audio" in identity.capabilities
        else []
    )
    failed_steps, remaining_outcomes = [], []
    if root.executor_type == "assistant_controller" and status != "succeeded":
        remaining_outcomes = remaining_controller_outcomes(root, completed_studio_steps)
        if done:
            failed_steps = failed_controller_steps(root, completed_studio_steps)
    reply = assistant_reply_page(assistant_text(session, root, rows, identity.capabilities), reply_offset)
    error = None
    if missing_agent_result:
        error = {
            "type": "IncompleteAgentWorkflow",
            "run_id": root.id,
            "message": "The agent workflow has no final result. Inspect its Runs in AI Station.",
        }
    elif failure and status in FAILURE_STATUSES:
        error = execution_error(session, failure)
    model = selected_model(root)
    return {
        "operation_id": operation.id,
        "conversation_id": operation.conversation_id,
        "task_id": operation.task_id,
        "run_ids": [run.id for run in rows],
        "status": status,
        "run_status": root.status,
        "run_timing": run_timing(root),
        "terminal": done,
        **alert_outcome(alert_runs),
        "approval_run_ids": approval_runs,
        **({"pending_approvals": pending_approvals} if pending_approvals else {}),
        **({"denied_approval_run_ids": denied_runs} if denied_runs else {}),
        "resource_wait": resource_wait,
        "model": model,
        **({"model_role": "language"} if model and operation.tool == "chat" else {}),
        "media_models": media_models(rows),
        **reply,
        **research_output(session, identity, operation, root, controller, query),
        **({"soundtrack_mixes": mixes} if mixes else {}),
        **({"media_jobs": media} if media else {}),
        **({"failed_steps": failed_steps} if failed_steps else {}),
        **({"remaining_outcomes": remaining_outcomes} if remaining_outcomes else {}),
        **({"transcriptions": transcripts} if transcripts else {}),
        **(
            {"transcription": transcription_outputs(session, query, [root], identity.owner_id).get(root.id)}
            if operation.tool == "transcribe_audio" and "audio" in identity.capabilities
            else {}
        ),
        "error": error,
        "artifacts": metadata,
        **paging,
        "next_action": next_action,
    }


def request_operation_stop(session, control, identity, operation_id):
    operation, root, _ = resolve_operation(session, control, identity, operation_id)
    follows_children = root.executor_type == STUDIO_PRODUCTION or operation.tool in TASK_SCOPED_TOOLS
    if root.status in TERMINAL and not follows_children:
        return operation
    task = session.get(Task, operation.task_id)
    if task is None:
        raise HTTPException(404, "Operation not found")
    if not stopped_task(session, task) and (
        root.status not in TERMINAL
        or any(run.status not in TERMINAL for run in operation_runs(session, root))
    ):
        cancel_task(session, task)
        session.flush()
    return operation


def cancel_operation(session, control, identity, operation_id, *, origin=None):
    operation = request_operation_stop(session, control, identity, operation_id)
    return get_operation(session, control, identity, operation.id, origin=origin)
