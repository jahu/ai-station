"""Reopenable owned timeline mixes for an existing film and its generated stem."""

from uuid import UUID

from app.models import CreativeSession, CreativeTurn, Run, TimelineRevision
from app.timeline_schema import Manifest
from app.timelines import RenderRequest, create_timeline_run, digest, snapshots


def require_score_sources(session, owner_id, video_id, score_id):
    from app.mcp_operations import library_artifacts_by_id

    selected = library_artifacts_by_id(session, owner_id, [video_id, score_id])
    if set(selected) != {video_id, score_id}:
        raise ValueError("Choose available video and score files from your Library")
    video, score = selected[video_id], selected[score_id]
    if (video.artifact_type, video.mime_type) != ("video", "video/mp4"):
        raise ValueError("Choose a completed Library film")
    music = session.get(Run, score.run_id) if score.run_id else None
    if (
        (score.artifact_type, score.mime_type) != ("audio", "audio/wav")
        or music is None
        or music.owner_id != owner_id
        or music.executor_type != "ace_step_music"
        or music.status != "succeeded"
    ):
        raise ValueError("Choose a completed generated music track")


def verify_score_render(session, run, manifest):
    anchor = session.get(Run, run.parent_run_id) if run.parent_run_id else None
    inputs = anchor.parameters.get("score_mix") if anchor is not None else None
    if (
        not inputs
        or anchor.executor_type != "assistant_tool_setup"
        or anchor.status != "succeeded"
        or anchor.task_id != run.task_id
        or anchor.owner_id != run.owner_id
        or anchor.conversation_id != run.conversation_id
        or anchor.metadata_json.get("child_run_id") != run.id
        or len(manifest.clips) != 1
        or len(manifest.tracks) != 1
    ):
        raise ValueError("The score mix has no valid originating tool")
    video_id, score_id = str(manifest.clips[0].artifact_id), str(manifest.tracks[0].artifact_id)
    if (video_id, score_id) != (inputs["video"]["id"], inputs["score"]["id"]):
        raise ValueError("The score mix sources changed")
    require_score_sources(session, run.owner_id, video_id, score_id)


def publish(session, run, artifact):
    prior = run.metadata_json.get("effects_preview_run_id")
    if prior:
        child = session.get(Run, prior)
        if (
            child is None
            or child.task_id != run.task_id
            or child.parent_run_id != run.id
            or child.executor_type != "timeline_render"
        ):
            raise ValueError("The saved sound mix belongs to another execution")
        return child
    mode = run.parameters.get("effects_mix")
    if not isinstance(mode, dict) or mode.get("preview_mode") != "mix":
        raise ValueError("A mixed preview requires its reviewed settings")
    v = run.parameters["video"]
    manifest = Manifest.model_validate(
        {
            "fps": v["fps"],
            "width": v["width"],
            "height": v["height"],
            "clips": [
                {
                    "artifact_id": run.parameters["video_artifact_id"],
                    "in_frame": 0,
                    "out_frame": v["frames"],
                    "gain": mode["original_gain"],
                }
            ],
            "tracks": [
                {"artifact_id": artifact.id, "duration_frames": v["frames"], "gain": mode["effects_gain"]}
            ],
        }
    )
    child, workspace = _publish_timeline(
        session, run, manifest, run.parameters["effects_mix_renderer"], "Film sound", run.parameters["prompt"]
    )
    run.metadata_json = {
        **run.metadata_json,
        "effects_preview_run_id": child.id,
        "effects_edit_session_id": workspace.id,
    }
    return child


def publish_score(session, run, observed_profile):
    from app.effects import video_snapshot

    inputs = run.parameters["score_mix"]
    video = video_snapshot(session, inputs["video"]["id"])
    manifest = Manifest.model_validate(
        {
            "fps": video["fps"],
            "width": video["width"],
            "height": video["height"],
            "clips": [{"artifact_id": inputs["video"]["id"], "out_frame": video["frames"], "gain": 1.0}],
            "tracks": [
                {"artifact_id": inputs["score"]["id"], "duration_frames": video["frames"], "gain": 0.65}
            ],
        }
    )
    child, _ = _publish_timeline(
        session, run, manifest, observed_profile, "Film score", run.parameters["content"]
    )
    return child


def _publish_timeline(session, run, manifest, profile, label, instruction):
    sources = snapshots(session, manifest)
    workspace = CreativeSession(capability="timeline", title=f"{label} · {instruction}"[:160], draft={})
    session.add(workspace)
    session.flush()
    value = manifest.model_dump(mode="json")
    revision = TimelineRevision(
        session_id=workspace.id,
        client_request_id=run.id,
        position=1,
        request_sha256=digest({"manifest": value, "parent_revision_id": None}),
        manifest=value,
        sources=sources,
    )
    session.add(revision)
    session.flush()
    render = RenderRequest(revision_id=UUID(revision.id), manifest=manifest)
    child = create_timeline_run(
        session,
        render,
        task=run.task,
        parent_run_id=run.id,
        observed_profile=profile,
    )
    child.parameters = {**child.parameters, "execution_deadline_at": run.parameters["execution_deadline_at"]}
    saved_request = render.model_dump(mode="json")
    session.add(
        CreativeTurn(
            session_id=workspace.id,
            task_id=run.task_id,
            run_id=child.id,
            client_request_id=run.id,
            position=1,
            feedback=instruction,
            request_sha256=digest(
                {"parameters": saved_request, "parent_turn_id": None, "feedback": instruction}
            ),
            request_parameters={**saved_request, "_creative_request_kind": "direct"},
        )
    )
    workspace.draft = {
        "formState": {"manifest": value, "revision_id": revision.id, "preview_run_id": child.id}
    }
    from app.dependencies import depend_on
    from app.events import append_event

    depend_on(session, child, run)
    append_event(
        session,
        run.id,
        "workflow.step.queued",
        {"run_id": child.id, "capability": child.capability, "edit_session_id": workspace.id},
    )
    return child, workspace
