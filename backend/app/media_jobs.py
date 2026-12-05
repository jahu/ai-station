"""Durable segmented video jobs built from existing Runs, dependencies and artifacts."""

import json
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.avatar_schema import FullAvatarSettings
from app.config import get_settings
from app.db import session_scope, utcnow
from app.dependencies import depend_on
from app.generation_progress import active_progress
from app.host_media_executor import HostMediaExecutor
from app.media_plan import MAX_MEDIA_REVISIONS, duration_frames, timeline
from app.models import Artifact, Run, Task
from app.paths import safe_join
from app.resources import RESOURCE_WAIT_KEY, latest_resource_wait
from app.runs import create_run, run_dict
from app.state import TERMINAL
from app.task_control import cancel_task, lock_task
from app.video import (
    VideoRequest,
    capabilities,
    create_video_run,
    managed_native_budget,
    managed_parameters,
    memory_reservation,
    native_window_frames,
    valid_guidance_observation,
)
from app.video_schema import LongVideoSettings
from app.video_schema import VideoScene as VideoScene
from app.voice_level_dsp import PROFILE as VOICE_LEVEL_PROFILE

router = APIRouter(prefix="/api/media/jobs", tags=["media jobs"])
DB = Annotated[Session, Depends(session_scope, scope="function")]


class LongVideoRequest(LongVideoSettings):
    client_request_id: UUID


def video_request(body):
    # Preserve receipt identity for requests saved before storyboards existed.
    return body.model_dump(mode="json", exclude={"frames"} | ({"scenes"} if body.scenes is None else set()))


def job(session, task_id):
    task = session.get(Task, str(task_id))
    if not task or not task.metadata_json.get("media_plan"):
        raise HTTPException(404, "Media job not found")
    return task


MAX_MEDIA_WORKFLOW_RUNTIME = 24 * 3600


def execution_budget(execution_deadline_at):
    if execution_deadline_at is None:
        return {}
    from datetime import datetime

    deadline = datetime.fromisoformat(execution_deadline_at)
    if deadline.tzinfo is None or not 0 < (deadline - utcnow()).total_seconds() <= MAX_MEDIA_WORKFLOW_RUNTIME:
        raise ValueError("Media expiry must be within the next twenty-four hours with an explicit time zone")
    return {"execution_deadline_at": execution_deadline_at}


def publish_video(
    session,
    body,
    *,
    task=None,
    parent_run_id=None,
    observed_profile=None,
    execution_deadline_at=None,
    _prepare_translation=True,
):
    budget = execution_budget(execution_deadline_at)
    prior = session.get(Task, str(body.client_request_id)) if task is None else None
    if prior:
        expected = video_request(body)
        if prior.metadata_json.get("media_plan", {}).get("request") != expected:
            raise HTTPException(409, "Request ID already belongs to a different media job")
        return job_view(session, prior)
    # Avoid Runner HTTP inside the caller's locked agent publication.
    observed_profile = capabilities() if observed_profile is None else observed_profile
    if body.model_id:
        from app.video_models import profile_for

        observed_profile = profile_for(
            session, body.model_id, observed_profile, requested_geometry=(body.width, body.height)
        )
    recurrent = observed_profile.get("backend") == "wan22-svi-pro-q4"
    if recurrent:
        from app.svi_runs import checked_profile

        checked_profile(body, observed_profile, long=True)
    if task is None:
        task = Task(
            id=str(body.client_request_id),
            title=body.prompt[:80],
            prompt=body.prompt,
            capability="video.long",
            metadata_json={},
        )
        session.add(task)
        session.flush()
    lock_task(session, task)
    if task.metadata_json.get("media_plan"):
        plan = task.metadata_json["media_plan"]
        if budget and (
            plan.get("execution_deadline_at") != execution_deadline_at
            or plan.get("agent_media_parent_run_id") != parent_run_id
            or plan.get("request") != video_request(body)
        ):
            raise HTTPException(409, "Media plan belongs to a different reviewed publication")
        return job_view(session, task)
    if recurrent:
        from app.svi_executor import RAM_MIB

        reservation = RAM_MIB
        managed = checked_profile(body, observed_profile, long=True)
    else:
        reservation = memory_reservation(body, observed_profile)
        managed = managed_parameters(body, observed_profile)
    if managed and not budget:
        execution_deadline_at = (utcnow() + timedelta(hours=72)).isoformat()
        # Manual long films previously had no whole-film expiry. Bound the
        # managed route while preserving any explicit reviewed agent budget.
        budget = {"execution_deadline_at": execution_deadline_at}
    # Freeze conditioning with the timeline. Old Runners and saved/resumed plans
    # retain their original prefix; a capable Runner never silently changes it.
    prefixes = observed_profile.get("continuation_frames")
    single_anchor = isinstance(prefixes, list) and any(
        type(value) is int and value == 1 for value in prefixes
    )
    continuation_strategy = "last_frame_v1" if single_anchor else "cached_latents_v1"
    guidance_modes = observed_profile.get("continuation_guidance")
    guidance_source = observed_profile.get("guidance_observation")
    if single_anchor and isinstance(guidance_modes, list) and "apg_v1" in guidance_modes:
        if not valid_guidance_observation(guidance_source):
            raise HTTPException(409, "The Runner advertised APG without a valid implementation observation")
        continuation_strategy = "last_frame_apg_v1"
    guidance_snapshot = (
        {"guidance_observation": dict(guidance_source)}
        if continuation_strategy == "last_frame_apg_v1"
        else {}
    )
    if recurrent:
        continuation_strategy = "svi_original_anchor_v1"
    fps = 15 if recurrent else 24
    window_frames = 81 if recurrent else native_window_frames(body, observed_profile)
    timing = timeline(
        frames=duration_frames(body.duration_seconds, fps),
        fps=fps,
        seed=body.seed,
        mode=body.composition_mode,
        scene_frames=[scene.duration_seconds * fps for scene in body.scenes] if body.scenes else None,
        context_frames=4
        if recurrent
        else 1
        if continuation_strategy in ("last_frame_v1", "last_frame_apg_v1")
        else 17,
        window_frames=window_frames,
        fixed_windows=recurrent,
        continue_within_scenes=recurrent,
    )
    scene_index = 0
    scene_end = body.scenes[0].duration_seconds * fps if body.scenes else 0
    runs = []
    previous = None
    for segment in timing.segments:
        if body.scenes:
            while segment.start_frame >= scene_end:
                scene_index += 1
                scene_end += body.scenes[scene_index].duration_seconds * fps
        settings = VideoRequest.model_validate(
            {
                **body.model_dump(
                    exclude={"duration_seconds", "composition_mode", "frames", "client_request_id", "scenes"}
                ),
                "prompt": body.prompt + "\n\n" + body.scenes[scene_index].prompt
                if body.scenes
                else body.prompt,
                "frames": segment.generated_frames,
                "seed": segment.seed,
            }
        )
        run = create_video_run(
            session,
            settings,
            task=task,
            parent_run_id=parent_run_id,
            observed_profile=observed_profile,
            _prepare_translation=False,
        )
        run.requested_resources = {"ram_mib": reservation}
        run.operation_key = f"media:1:segment:{segment.index}:attempt:1"
        run.parameters = {
            **run.parameters,
            **budget,
            "media_segment": segment.model_dump(),
            "internal_media": True,
            "continuation_strategy": continuation_strategy,
            **guidance_snapshot,
            "profile_observation": observed_profile.get("profile_observation"),
        }
        if body.scenes:
            run.parameters = {**run.parameters, "scene_index": scene_index}
        if previous and (
            body.composition_mode == "continuous"
            or recurrent
            and body.scenes
            and previous.parameters.get("scene_index") == scene_index
        ):
            if recurrent:
                from app.svi_runs import bind_previous

                bind_previous(run, previous)
            else:
                run.parameters = {**run.parameters, "previous_video_run_id": previous.id}
            depend_on(session, run, previous)
        runs.append(run)
        previous = run
    from app.media_translation import enqueue_groups

    translation_ids = (
        enqueue_groups(
            session,
            [(run, body.translation.model_dump() if body.translation else None, None) for run in runs],
        )
        if _prepare_translation
        else []
    )
    compose = create_run(
        session,
        task,
        run_type="video",
        capability="media.compose",
        executor_type="media_compose",
        execution_target="host",
        requested_resources={"ram_mib": 4096} if managed else {},
        operation_key="media:1:compose:attempt:1",
        parameters={
            **budget,
            "stage_run_ids": [run.id for run in runs],
            **({"managed_runtime": managed["managed_runtime"]} if managed else {}),
            "timeline": timing.model_dump(mode="json"),
            "width": body.width,
            "height": body.height,
            "backend": "wan22-svi-pro-q4" if recurrent else "wan2.2-5b",
            "composition_mode": body.composition_mode,
            "continuation_strategy": continuation_strategy,
            **guidance_snapshot,
            **({"memory_profile": body.memory_profile} if body.memory_profile != "default" else {}),
            **(
                {"prompt": body.prompt, "scenes": [scene.model_dump() for scene in body.scenes]}
                if body.scenes
                else {}
            ),
        },
        permissions=["filesystem_read", "workspace_write"],
        retry_class="inspect",
        parent_run_id=parent_run_id,
    )
    for run in runs:
        depend_on(session, compose, run)
    task.metadata_json = {
        **task.metadata_json,
        "media_plan": {
            **budget,
            **({"agent_media_parent_run_id": parent_run_id} if budget else {}),
            "version": 1,
            **({"video_model": managed["video_model"]} if managed.get("video_model") else {}),
            **({"managed_runtime": managed["managed_runtime"]} if managed else {}),
            "profile_observation": observed_profile.get("profile_observation"),
            "revision": 1,
            "kind": "video",
            "mode": body.composition_mode,
            "continuation_strategy": continuation_strategy,
            **guidance_snapshot,
            "timing": timing.model_dump(mode="json"),
            "segment_run_ids": [r.id for r in runs],
            **({"translation_consumer_run_ids": translation_ids} if translation_ids else {}),
            "compose_run_id": compose.id,
            "request": video_request(body),
            "final_artifact_id": None,
        },
    }
    session.flush()
    return job_view(session, task)


def preview_artifact(session, plan):
    return session.scalar(
        select(Artifact.id)
        .join(Run, Run.id == Artifact.run_id)
        .where(
            Artifact.run_id.in_(plan.get("segment_run_ids", [])),
            Artifact.artifact_type == "video",
            Artifact.trashed_at.is_(None),
            Run.status == "succeeded",
        )
        .order_by(Run.finished_at.desc(), Artifact.created_at.desc(), Artifact.id.desc())
        .limit(1)
    )


def job_view(session, task):
    from app.film_sound import overlay

    return overlay(session, task, video_job_view(session, task))


def video_job_view(session, task):
    plan = task.metadata_json["media_plan"]
    if plan.get("version") == 2 and plan.get("kind") == "avatar":
        from app.whole_avatar_jobs import view

        return view(session, task)
    if plan.get("timing") is None:
        ids = [plan["speech_run_id"], plan["planner_run_id"]]
        stages = list(session.scalars(select(Run).where(Run.id.in_(ids))))
        failed = next((r for r in stages if r.status in {"failed", "interrupted", "canceled"}), None)
        active = [r.id for r in stages if r.status not in TERMINAL]
        return {
            "task_id": task.id,
            "active_generation_progress": active_progress(stages),
            "request": plan["request"],
            "preview_artifact_id": None,
            "revision": plan["revision"],
            "kind": "avatar",
            "mode": "continuous",
            "status": "cancel_requested"
            if task.metadata_json.get("stop_requested_at") and active
            else "canceled"
            if task.metadata_json.get("stop_requested_at")
            else "failed"
            if failed
            else "preparing",
            "duration_seconds": None,
            "completed_segments": 0,
            "total_segments": 0,
            "running_segments": 0,
            "queued_segments": 0,
            "active_segments": [],
            "active_run_ids": active,
            "resource_wait": latest_resource_wait(stages),
            "final_artifact_id": None,
            "resume_allowed": not active
            and not (task.agent_id and plan.get("execution_deadline_at"))
            and bool(failed or task.metadata_json.get("stop_requested_at")),
            "error_message": failed.error_message if failed else "",
        }
    ids = [*plan["segment_run_ids"], plan["compose_run_id"]]
    stages = {r.id: r for r in session.scalars(select(Run).where(Run.id.in_(ids)))}
    compose = stages[plan["compose_run_id"]]
    active = [r for r in stages.values() if r.status not in TERMINAL]
    prompt_states = [
        r.metadata_json["prompt_translation"]["status"]
        for r in stages.values()
        if r.status == "queued"
        and r.metadata_json.get("prompt_translation")
        and r.metadata_json["prompt_translation"]["status"] not in {"ready", "original"}
    ]
    stopping = bool(task.metadata_json.get("stop_requested_at"))
    if compose.status == "succeeded" and plan.get("final_artifact_id"):
        status = "succeeded"
    elif stopping:
        status = "cancel_requested" if active else "canceled"
    elif any(r.status in {"failed", "interrupted", "canceled"} for r in stages.values()):
        status = "failed"
    elif compose.status in {"claimed", "preparing", "running"}:
        status = "composing"
    elif any(r.status == "running" for r in stages.values()):
        status = "generating"
    elif prompt_states:
        status = "preparing"
    else:
        status = "queued"
    return {
        "task_id": task.id,
        "active_generation_progress": active_progress(stages.values()),
        "request": plan["request"],
        "preview_artifact_id": preview_artifact(session, plan),
        "revision": plan["revision"],
        "kind": plan["kind"],
        "mode": plan["mode"],
        **(
            {"translation_consumer_run_ids": plan["translation_consumer_run_ids"]}
            if plan.get("translation_consumer_run_ids")
            else {}
        ),
        "scenes": scene_progress(plan, stages),
        "status": status,
        **(
            {
                "prompt_preparation_status": "review"
                if "waiting_for_review" in prompt_states
                else "translating"
            }
            if prompt_states
            else {}
        ),
        "duration_seconds": plan["timing"]["target_frames"] / plan["timing"]["fps"],
        "completed_segments": sum(stages[rid].status == "succeeded" for rid in plan["segment_run_ids"]),
        "total_segments": len(plan["segment_run_ids"]),
        "running_segments": sum(stages[rid].status == "running" for rid in plan["segment_run_ids"]),
        "queued_segments": sum(stages[rid].status == "queued" for rid in plan["segment_run_ids"]),
        "active_segments": [
            {"run_id": rid, "index": index, "status": stages[rid].status, "gpu": stages[rid].actual_gpu}
            for index, rid in enumerate(plan["segment_run_ids"])
            if stages[rid].status not in TERMINAL and stages[rid].status != "queued"
        ],
        "active_run_ids": [r.id for r in active],
        "resource_wait": latest_resource_wait(active),
        "final_artifact_id": plan.get("final_artifact_id"),
        "resume_allowed": not active
        and not (task.agent_id and plan.get("execution_deadline_at"))
        and status in {"failed", "canceled"},
        "error_message": next((r.error_message for r in stages.values() if r.error_message), ""),
    }


def scene_progress(plan, stages):
    result = []
    for index, scene in enumerate(plan["request"].get("scenes") or []):
        selected = [
            stages[rid]
            for rid in plan["segment_run_ids"]
            if stages[rid].parameters.get("scene_index") == index
        ]
        states = {run.status for run in selected}
        status = (
            "succeeded"
            if states == {"succeeded"}
            else "failed"
            if states & {"failed", "interrupted"}
            else "cancel_requested"
            if "cancel_requested" in states
            else "canceled"
            if "canceled" in states
            else "running"
            if states & {"running", "preparing", "claimed"}
            else "queued"
        )
        item = {
            **scene,
            "index": index,
            "status": status,
            "completed_segments": sum(r.status == "succeeded" for r in selected),
            "total_segments": len(selected),
        }
        if failure := next(
            (r for r in selected if r.status == "interrupted" or (r.status == "failed" and r.error_type)),
            None,
        ):
            item["failed_run_id"] = failure.id
        if wait := latest_resource_wait(selected):
            item["resource_wait"] = wait
        result.append(item)
    return result


@router.post("/video", status_code=202)
def generate(body: LongVideoRequest, session: DB):
    from app.video_models import profile_for

    profile = (
        profile_for(session, body.model_id, requested_geometry=(body.width, body.height))
        if body.model_id
        else capabilities()
    )
    if not profile.get("available"):
        raise HTTPException(409, "Configure the existing local Wan runtime")
    result = publish_video(session, body, observed_profile=profile)
    session.commit()
    return result


@router.get("/{task_id}")
def detail(task_id: UUID, session: DB):
    return job_view(session, job(session, task_id))


@router.get("/{task_id}/stages")
def stages(task_id: UUID, session: DB, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
    task = job(session, task_id)
    return [
        run_dict(run)
        for run in session.scalars(
            select(Run)
            .where(Run.task_id == task.id)
            .order_by(Run.created_at, Run.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.post("/{task_id}/cancel")
def stop(task_id: UUID, session: DB):
    task = job(session, task_id)
    cancel_task(session, task)
    session.commit()
    return job_view(session, task)


class CompositionExecutor(HostMediaExecutor):
    name = "media_compose"
    requires_gpu = False
    suffix = ".mp4"
    artifact_type = "video"
    mime_type = "video/mp4"

    def _start(self, runner, run, allocated, output):
        from app.db import session_factory

        clips = []
        parents = []
        with session_factory()() as session:
            for index, rid in enumerate(run.parameters["stage_run_ids"]):
                source = session.get(Run, rid)
                artifact = session.scalar(
                    select(Artifact).where(Artifact.run_id == rid, Artifact.artifact_type == "video")
                )
                if (
                    not source
                    or source.status != "succeeded"
                    or not artifact
                    or artifact.trashed_at is not None
                ):
                    raise ValueError("A successful adopted segment is unavailable")
                segment = run.parameters["timeline"]["segments"][index]
                clips.append(
                    {
                        "relative_path": artifact.relative_path,
                        "sha256": artifact.sha256,
                        "size_bytes": artifact.size_bytes,
                        "expected_frames": segment["generated_frames"],
                        "frames": segment["output_frames"],
                        "first_frame": segment.get("first_frame", 0),
                    }
                )
                parents.append(artifact.id)
        sound = None
        if run.parameters.get("canonical_audio_id"):
            with session_factory()() as session:
                artifact = session.get(Artifact, run.parameters["canonical_audio_id"])
                if not artifact or artifact.trashed_at is not None:
                    raise ValueError("Canonical audio is unavailable")
                sound = {
                    "relative_path": artifact.relative_path,
                    "sha256": artifact.sha256,
                    "size_bytes": artifact.size_bytes,
                    "samples": run.parameters["audio_samples"],
                    "sample_rate": run.parameters["audio_rate"],
                }
        return runner.request(
            "POST",
            "/v1/runs/media-compose",
            {
                "run_id": run.id,
                **(
                    {"managed_runtime": run.parameters["managed_runtime"]}
                    if run.parameters.get("managed_runtime")
                    else {}
                ),
                **managed_native_budget(run),
                **({"audio": sound} if sound else {}),
                "permissions": run.effective_permissions,
                "clips": clips,
                "fps": run.parameters["timeline"]["fps"],
                "target_frames": run.parameters["timeline"]["target_frames"],
                "width": run.parameters["width"],
                "height": run.parameters["height"],
            },
        )

    def output_metadata(self, output):
        report = json.loads(safe_join(get_settings().data_dir, output).with_suffix(".json").read_text())
        if report.get("verified") is not True:
            raise ValueError("Composition was not fully verified")
        return report

    def on_success(self, session, run, artifact):
        task = run.task
        plan = task.metadata_json["media_plan"]
        if run.id != plan["compose_run_id"]:
            raise ValueError("Stale composition revision")
        sources = {
            a.run_id: a.id
            for a in session.scalars(
                select(Artifact).where(
                    Artifact.run_id.in_(run.parameters["stage_run_ids"]), Artifact.artifact_type == "video"
                )
            )
        }
        artifact.parent_artifact_ids = [sources[rid] for rid in run.parameters["stage_run_ids"]]
        if run.parameters.get("canonical_audio_id"):
            artifact.parent_artifact_ids = [
                *artifact.parent_artifact_ids,
                run.parameters["canonical_audio_id"],
            ]
        artifact.metadata_json = {
            **artifact.metadata_json,
            "media_job_id": task.id,
            "revision": plan["revision"],
            "composition_mode": plan["mode"],
            "backend": run.parameters["backend"],
        }
        receipts = {}
        for rid in run.parameters["stage_run_ids"]:
            source = session.get(Run, rid)
            receipt = source.metadata_json.get("prompt_translation")
            if receipt:
                from app.media_translation import validate_media_translation

                validate_media_translation(session, source)
                receipts.setdefault(receipt["preparation_run_id"], receipt)
                identifier = receipt.get("artifact_id")
                if identifier and identifier not in artifact.parent_artifact_ids:
                    artifact.parent_artifact_ids = [*artifact.parent_artifact_ids, identifier]
        if receipts:
            artifact.metadata_json = {
                **artifact.metadata_json,
                "prompt_translations": list(receipts.values()),
            }
        task.metadata_json = {**task.metadata_json, "media_plan": {**plan, "final_artifact_id": artifact.id}}
        task.updated_at = utcnow()


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    expected_revision: StrictInt = Field(ge=1, le=MAX_MEDIA_REVISIONS)
    translation: Literal["reuse", "retry", "original"] = "reuse"


@router.post("/{task_id}/resume", status_code=202)
def resume(task_id: UUID, body: ResumeRequest, session: DB):
    from app.runner_client import RunnerClient

    task = job(session, task_id)
    lock_task(session, task)
    receipts = task.metadata_json.get("media_receipts", {})
    key = str(body.client_request_id)
    if key in receipts:
        saved = receipts[key]
        if (
            saved["expected_revision"] != body.expected_revision
            or saved.get("translation", "reuse") != body.translation
        ):
            raise HTTPException(409, "Resume ID belongs to another request")
        return saved["response"]
    plan = task.metadata_json["media_plan"]
    if plan.get("execution_deadline_at") and task.agent_id:
        raise HTTPException(409, "Run the agent again to create a new reviewed execution")
    view = job_view(session, task)
    if plan["revision"] != body.expected_revision:
        raise HTTPException(409, "Media plan changed; refresh before resuming")
    if not view["resume_allowed"] or plan["revision"] >= MAX_MEDIA_REVISIONS:
        raise HTTPException(409, "Inspect active/completed work before resuming")
    if task.metadata_json.get("soundtrack_plan") and video_job_view(session, task)["status"] == "succeeded":
        from app.film_sound import resume_sound

        return resume_sound(session, task, body, receipts, key, plan)
    if plan.get("version") == 2 and plan.get("kind") == "avatar":
        from app.whole_avatar_jobs import resume as resume_whole

        if body.translation != "reuse":
            raise HTTPException(422, "Whole-recording avatars have no prompt-translation stage")
        return resume_whole(session, task, body, receipts=receipts, key=key)
    if plan["kind"] == "avatar" and plan.get("appearance_recipe") is not None:
        from app.avatar_appearance import frozen_recipe, verify_recipe
        from app.avatars import capabilities as avatar_capabilities

        verify_recipe(avatar_capabilities(), frozen_recipe(plan))
    saved_video = plan.get("request", {}) if plan["kind"] == "video" else {}
    profile = {}
    if model_id := saved_video.get("model_id"):
        from app.video_models import profile_for, same_model

        profile = profile_for(
            session, model_id, requested_geometry=(saved_video["width"], saved_video["height"])
        )
        if not same_model(profile.get("video_model"), plan.get("video_model")):
            raise HTTPException(409, "The selected video model changed; start a new media job")
    elif plan["kind"] == "video":
        profile = capabilities()
    if plan["kind"] == "avatar":
        from app.avatars import memory_reservation as avatar_memory

        avatar_memory(FullAvatarRequest.model_validate(plan["request"]))
    elif plan.get("request", {}).get("memory_profile", "default") != "default":
        memory_reservation(LongVideoRequest.model_validate(plan["request"]), profile)
    observed = profile.get("profile_observation")
    if plan.get("managed_runtime") and plan["managed_runtime"] != profile.get("managed_runtime"):
        raise HTTPException(409, "The managed video environment changed; start a new media job")
    if plan.get("profile_observation") and observed != plan["profile_observation"]:
        raise HTTPException(409, "Runtime model files changed; start a new media job")
    selected_ids = (
        [plan["speech_run_id"], plan["planner_run_id"]]
        if plan.get("timing") is None
        else [*plan["segment_run_ids"], plan["compose_run_id"]]
    )
    selected = [session.get(Run, rid) for rid in selected_ids]
    for run in selected:
        if (
            run.status != "succeeded"
            and run.metadata_json.get("dispatch_attempted")
            and not run.metadata_json.get("process_confirmed_gone")
        ):
            inspected = RunnerClient().inspect_process(run.id)
            if inspected.get("alive", True) or inspected.get("completion_pending"):
                raise HTTPException(409, "An owned process still requires inspection")
    next_revision = plan["revision"] + 1
    task.metadata_json = {
        key: value for key, value in task.metadata_json.items() if key != "stop_requested_at"
    }
    if plan.get("timing") is None:
        speech, old_planner = selected
        audio = session.scalar(
            select(Artifact).where(
                Artifact.run_id == speech.id, Artifact.artifact_type == "audio", Artifact.trashed_at.is_(None)
            )
        )
        if speech.status != "succeeded" or audio is None:
            speech = create_run(
                session,
                task,
                run_type=speech.run_type,
                capability=speech.capability,
                executor_type=speech.executor_type,
                execution_target=speech.execution_target,
                parameters=dict(speech.parameters),
                permissions=list(speech.effective_permissions),
                requested_gpu=speech.requested_gpu,
                requested_resources=dict(speech.requested_resources),
                operation_key=f"media:{next_revision}:speech:attempt:1",
                parent_run_id=speech.id,
                retry_class="inspect",
            )
        planner = create_run(
            session,
            task,
            run_type=old_planner.run_type,
            capability=old_planner.capability,
            executor_type=old_planner.executor_type,
            execution_target=old_planner.execution_target,
            parameters={**old_planner.parameters, "speech_run_id": speech.id},
            permissions=list(old_planner.effective_permissions),
            operation_key=f"media:{next_revision}:plan:attempt:1",
            parent_run_id=old_planner.id,
            retry_class="inspect",
        )
        depend_on(session, planner, speech)
        updated = {
            **plan,
            "revision": next_revision,
            "speech_run_id": speech.id,
            "planner_run_id": planner.id,
        }
        return save_resume(session, task, plan, updated, receipts, key, body)
    new_ids = []
    translation_entries = []
    previous = None
    reusable_prefix = True
    for index, rid in enumerate(plan["segment_run_ids"]):
        source = session.get(Run, rid)
        artifact = session.scalar(
            select(Artifact).where(Artifact.run_id == rid, Artifact.artifact_type == "video")
        )
        reusable = (
            source.status == "succeeded"
            and artifact
            and artifact.trashed_at is None
            and safe_join(get_settings().data_dir, artifact.relative_path).is_file()
        )
        recurrent_stage = source.executor_type == "wan_svi_video"
        if reusable and recurrent_stage:
            from app.svi_runs import reusable_checkpoint

            reusable = reusable_checkpoint(session, source, artifact)
        linked = previous is not None and (
            plan["mode"] == "continuous"
            or recurrent_stage
            and source.parameters.get("previous_motion_run_id")
        )
        if not linked:
            reusable_prefix = True
        if reusable and (not linked or reusable_prefix):
            run = source
        else:
            reusable_prefix = False
            run = create_run(
                session,
                task,
                run_type=source.run_type,
                capability=source.capability,
                executor_type=source.executor_type,
                execution_target=source.execution_target,
                operation_key=f"media:{next_revision}:segment:{index}:attempt:1",
                parameters=dict(source.parameters),
                permissions=list(source.effective_permissions),
                requested_gpu=source.requested_gpu,
                requested_resources=dict(source.requested_resources),
                parent_run_id=source.id,
                retry_class="inspect",
            )
            if recurrent_stage:
                from app.svi_runs import bind_previous

                bind_previous(run, previous if linked else None)
            from app.media_translation import prepare_retry

            entry = prepare_retry(session, source, run, body.translation)
            if entry:
                translation_entries.append(entry)
            if linked:
                if not recurrent_stage:
                    run.parameters = {**run.parameters, "previous_video_run_id": previous.id}
                depend_on(session, run, previous)
        new_ids.append(run.id)
        previous = run
    from app.media_translation import enqueue_groups

    translation_ids = enqueue_groups(session, translation_entries)
    # All newly allocated stages wait for every preparation, including any stage
    # that can reuse its earlier effective text in this revision.
    preparations = [
        session.get(Run, rid).metadata_json["prompt_translation"]["preparation_run_id"]
        for rid in translation_ids
    ]
    for identifier in preparations:
        prep = session.get(Run, identifier)
        prep.parameters = {
            **prep.parameters,
            "barrier_consumer_ids": [rid for rid in new_ids if session.get(Run, rid).status == "queued"],
        }
    for rid in new_ids:
        item = session.get(Run, rid)
        if item.status == "queued":
            for prep in preparations:
                depend_on(session, item, session.get(Run, prep))
    old_compose = session.get(Run, plan["compose_run_id"])
    compose = create_run(
        session,
        task,
        run_type="video",
        capability="media.compose",
        executor_type="media_compose",
        execution_target="host",
        operation_key=f"media:{next_revision}:compose:attempt:1",
        parameters={**old_compose.parameters, "stage_run_ids": new_ids},
        permissions=list(old_compose.effective_permissions),
        requested_resources=(
            {"ram_mib": 4096}
            if old_compose.parameters.get("managed_runtime")
            else dict(old_compose.requested_resources)
        ),
        parent_run_id=old_compose.id,
        retry_class="inspect",
    )
    for rid in new_ids:
        depend_on(session, compose, session.get(Run, rid))
    updated = {
        **plan,
        "revision": next_revision,
        "segment_run_ids": new_ids,
        "compose_run_id": compose.id,
        "translation_consumer_run_ids": list(
            dict.fromkeys(
                translation_ids
                + [
                    rid
                    for rid in new_ids
                    if session.get(Run, rid).metadata_json.get("prompt_translation")
                    and rid not in [item[0].id for item in translation_entries]
                ]
            )
        ),
        "final_artifact_id": None,
    }
    return save_resume(session, task, plan, updated, receipts, key, body)


def save_resume(session, task, plan, updated, receipts, key, body):
    task.metadata_json = {
        **task.metadata_json,
        "media_revisions": [*task.metadata_json.get("media_revisions", []), plan],
        "media_plan": updated,
        RESOURCE_WAIT_KEY: None,
    }
    sound = task.metadata_json.get("soundtrack_plan")
    if sound and sound["source_run_id"] != updated.get("compose_run_id"):
        from app.film_sound import enqueue

        old = session.get(Run, sound["prepare_run_id"])
        task.metadata_json = {
            **task.metadata_json,
            "soundtrack_revisions": [*task.metadata_json.get("soundtrack_revisions", []), sound],
        }
        enqueue(
            session,
            session.get(Run, sound["root_run_id"]),
            updated["compose_run_id"],
            old.parameters["profile"],
            old.parameters["renderer"],
            revision=sound["revision"] + 1,
        )
    result = job_view(session, task)
    task.metadata_json = {
        **task.metadata_json,
        "media_receipts": {
            **receipts,
            key: {
                "expected_revision": body.expected_revision,
                "translation": body.translation,
                "response": result,
            },
        },
    }
    task.updated_at = utcnow()
    session.commit()
    return result


class FullAvatarRequest(FullAvatarSettings):
    client_request_id: UUID


def prepare_avatar_prompts(session, task):
    plan = task.metadata_json["media_plan"]
    if plan.get("version") != 1 or plan.get("kind") != "avatar" or plan.get("timing") is None:
        return
    body = FullAvatarRequest.model_validate(plan["request"])
    if body.translation is None:
        return
    from app.media_translation import enqueue_groups

    identifiers = enqueue_groups(
        session,
        [
            (
                session.get(Run, identity),
                body.translation.model_dump(),
                task.metadata_json.get("avatar_prompt_policy"),
            )
            for identity in plan["segment_run_ids"]
        ],
    )
    if identifiers:
        task.metadata_json = {
            **task.metadata_json,
            "media_plan": {**plan, "translation_consumer_run_ids": identifiers},
        }


def publish_avatar(
    session,
    body,
    *,
    task=None,
    parent_run_id=None,
    execution_deadline_at=None,
    observed_profile=None,
    appearance_snapshot=None,
    _prepare_translation=True,
):
    if body.generation_profile is not None:
        from app.whole_avatar_jobs import publish

        return publish(
            session,
            body,
            task=task,
            parent_run_id=parent_run_id,
            execution_deadline_at=execution_deadline_at,
            observed_profile=observed_profile,
            appearance_snapshot=appearance_snapshot,
        )
    import wave

    from app.avatars import AvatarRequest, create_avatar_run, freeze_prompt_policy
    from app.avatars import capabilities as avatar_capabilities
    from app.avatars import memory_reservation as avatar_memory
    from app.media_plan import audio_frames

    budget = execution_budget(execution_deadline_at)
    existing = session.get(Task, str(body.client_request_id)) if task is None else None
    request = (
        task.metadata_json.get("media_request", body.model_dump(mode="json"))
        if task
        else body.model_dump(mode="json")
    )
    if existing:
        if existing.metadata_json.get("media_plan", {}).get("request") != request:
            raise HTTPException(409, "Request ID belongs to another media intent")
        return job_view(session, existing)
    prior_plan = task.metadata_json.get("media_plan", {}) if task else {}
    root_parent = prior_plan.get("agent_media_parent_run_id", parent_run_id)
    if budget and prior_plan:
        if prior_plan.get("execution_deadline_at") != execution_deadline_at:
            raise HTTPException(409, "Avatar publication cannot replace its original expiry")
        if prior_plan.get("request") != request:
            raise HTTPException(409, "Avatar publication belongs to another request")
        if body.speech_text is not None or prior_plan.get("timing") is not None:
            if root_parent != parent_run_id:
                raise HTTPException(409, "Avatar publication belongs to another reviewed parent")
            return job_view(session, task)
        expected = FullAvatarRequest.model_validate(
            {
                **prior_plan["request"],
                "speech_text": None,
                "audio_artifact_id": body.audio_artifact_id,
            }
        )
        if body != expected:
            raise HTTPException(409, "Avatar handoff changed settings outside its reviewed request")
        planner = session.get(Run, parent_run_id)
        speech = session.get(Run, prior_plan.get("speech_run_id"))
        canonical = session.get(Artifact, str(body.audio_artifact_id))
        if (
            planner is None
            or planner.id != prior_plan.get("planner_run_id")
            or planner.task_id != task.id
            or planner.executor_type != "avatar_media_plan"
            or planner.parameters.get("execution_deadline_at") != execution_deadline_at
            or speech is None
            or speech.status != "succeeded"
            or speech.task_id != task.id
            or canonical is None
            or canonical.run_id != speech.id
            or canonical.trashed_at is not None
        ):
            raise HTTPException(409, "Avatar speech handoff is not bound to its owned planner")
    from app.avatar_appearance import frozen_recipe, select_recipe, verify_recipe

    needs_profile = not prior_plan or body.memory_profile != "default" or prior_plan.get("appearance_recipe")
    avatar_profile = (
        observed_profile if observed_profile is not None else avatar_capabilities() if needs_profile else {}
    )
    appearance = (
        frozen_recipe(prior_plan or appearance_snapshot)
        if prior_plan or appearance_snapshot is not None
        else select_recipe(avatar_profile, body)
    )
    verify_recipe(avatar_profile, appearance)
    appearance_fields = {"appearance_recipe": appearance} if appearance is not None else {}
    reservation = avatar_memory(body, avatar_profile)
    image = session.get(Artifact, str(body.image_artifact_id))
    if not image or image.trashed_at is not None or image.mime_type not in {"image/png", "image/jpeg"}:
        raise HTTPException(422, "Choose an available PNG/JPEG portrait")
    policy = freeze_prompt_policy(
        session, body, task.metadata_json.get("avatar_prompt_policy") if task else None
    )
    if body.speech_text is not None:
        from app.audio import SpeechRequest, create_audio_run

        if task is None:
            task = Task(
                id=str(body.client_request_id),
                title=body.prompt[:80],
                prompt=body.prompt,
                capability="avatar.long",
                metadata_json={"media_request": request},
            )
            session.add(task)
            session.flush()
        lock_task(session, task)
        task.metadata_json = {**task.metadata_json, "media_request": request}
        if policy is not None:
            task.metadata_json = {**task.metadata_json, "avatar_prompt_policy": policy}
        speech = create_audio_run(
            session,
            SpeechRequest(
                text=body.speech_text,
                reference_artifact_id=body.audio_artifact_id,
                gpu=body.gpu,
                level_volume=body.level_volume,
            ),
            task=task,
            parent_run_id=parent_run_id,
        )
        speech.parameters = {**speech.parameters, **budget, "full_avatar_after_speech": request}
        planner = create_run(
            session,
            task,
            run_type="video",
            capability="avatar.plan",
            executor_type="avatar_media_plan",
            execution_target="container",
            operation_key="media:1:plan:attempt:1",
            parent_run_id=parent_run_id,
            parameters={**budget, "speech_run_id": speech.id, "request": request},
            permissions=["filesystem_read", "workspace_write"],
            retry_class="inspect",
        )
        depend_on(session, planner, speech)
        task.metadata_json = {
            **task.metadata_json,
            "media_plan": {
                **budget,
                **appearance_fields,
                **({"agent_media_parent_run_id": root_parent} if budget else {}),
                "version": 1,
                "revision": 1,
                "kind": "avatar",
                "mode": "continuous",
                "timing": None,
                "segment_run_ids": [],
                "compose_run_id": None,
                "speech_run_id": speech.id,
                "planner_run_id": planner.id,
                "request": request,
                "final_artifact_id": None,
            },
        }
        return job_view(session, task)
    audio = session.get(Artifact, str(body.audio_artifact_id))
    image = session.get(Artifact, str(body.image_artifact_id))
    if (
        not audio
        or audio.artifact_type != "audio"
        or audio.mime_type != "audio/wav"
        or audio.trashed_at is not None
        or not image
        or image.artifact_type != "image"
        or image.trashed_at is not None
    ):
        raise HTTPException(422, "Choose available portrait and canonical WAV artifacts")
    try:
        with wave.open(str(safe_join(get_settings().data_dir, audio.relative_path)), "rb") as wav:
            samples, rate = wav.getnframes(), wav.getframerate()
            if (
                not 8000 <= rate <= 96000
                or wav.getnchannels() not in {1, 2}
                or wav.getsampwidth() not in {1, 2, 3, 4}
                or not 0.68 <= samples / rate <= 60
            ):
                raise ValueError("Unsupported canonical WAV")
    except (OSError, ValueError, EOFError, wave.Error) as exc:
        raise HTTPException(422, "Choose an intact PCM WAV of 0.68–60 seconds") from exc
    timing = timeline(frames=audio_frames(samples, rate), fps=25, seed=body.seed, mode="continuous")
    if task is None:
        task = Task(
            id=str(body.client_request_id),
            title=body.prompt[:80],
            prompt=body.prompt,
            capability="avatar.long",
            metadata_json={},
        )
        session.add(task)
        session.flush()
    lock_task(session, task)
    if policy is not None:
        task.metadata_json = {**task.metadata_json, "avatar_prompt_policy": policy}
    revision = task.metadata_json.get("media_plan", {}).get("revision", 1)
    runs = []
    previous = None
    for segment in timing.segments:
        settings = AvatarRequest(
            image_artifact_id=body.image_artifact_id,
            audio_artifact_id=body.audio_artifact_id,
            prompt=body.prompt,
            size=body.size,
            steps=body.steps,
            seed=segment.seed,
            gpu=body.gpu,
            frames=segment.generated_frames,
            level_volume=False,
            memory_profile=body.memory_profile,
            translation=body.translation,
        )
        run = create_avatar_run(
            session,
            settings,
            task=task,
            parent_run_id=parent_run_id,
            observed_profile=avatar_profile,
            _prepare_translation=False,
        )
        run.operation_key = f"media:{revision}:segment:{segment.index}:attempt:1"
        run.requested_resources = {"ram_mib": reservation}
        run.parameters = {
            **run.parameters,
            **budget,
            **appearance_fields,
            "internal_media": True,
            "media_segment": segment.model_dump(),
            "audio_window": {"start_frame": segment.start_frame - segment.first_frame},
        }
        if previous:
            run.parameters = {**run.parameters, "previous_video_run_id": previous.id}
            depend_on(session, run, previous)
        runs.append(run)
        previous = run
    compose = create_run(
        session,
        task,
        run_type="video",
        capability="media.compose",
        executor_type="media_compose",
        execution_target="host",
        operation_key=f"media:{revision}:compose:attempt:1",
        parameters={
            **budget,
            **appearance_fields,
            "stage_run_ids": [r.id for r in runs],
            "timeline": timing.model_dump(mode="json"),
            "width": body.size,
            "height": body.size,
            "backend": "echomimic-v3",
            "level_volume": body.level_volume,
            "audio_level_profile": VOICE_LEVEL_PROFILE if body.level_volume else None,
            "composition_mode": "continuous",
            **({"memory_profile": body.memory_profile} if body.memory_profile != "default" else {}),
            "canonical_audio_id": audio.id,
            "audio_samples": samples,
            "audio_rate": rate,
        },
        permissions=["filesystem_read", "workspace_write"],
        retry_class="inspect",
        parent_run_id=parent_run_id,
    )
    for run in runs:
        depend_on(session, compose, run)
    task.metadata_json = {
        **task.metadata_json,
        "media_plan": {
            **budget,
            **appearance_fields,
            **({"agent_media_parent_run_id": root_parent} if budget else {}),
            "version": 1,
            "revision": revision,
            "kind": "avatar",
            "mode": "continuous",
            "timing": timing.model_dump(mode="json"),
            "segment_run_ids": [r.id for r in runs],
            "compose_run_id": compose.id,
            "request": request,
            "final_artifact_id": None,
            "canonical_audio_id": audio.id,
        },
    }
    session.flush()
    if _prepare_translation:
        prepare_avatar_prompts(session, task)
    return job_view(session, task)


@router.post("/avatar", status_code=202)
def avatar(body: FullAvatarRequest, session: DB):
    result = publish_avatar(session, body)
    session.commit()
    return result


class AvatarPlannerExecutor:
    name = "avatar_media_plan"

    def execute(self, session, run):
        from app.permissions import require
        from app.runs import transition
        from app.state import RunStatus

        require(run.effective_permissions, "filesystem_read")
        require(run.effective_permissions, "workspace_write")
        from app.heartbeat import cancel_expired_run

        cancel_expired_run(session, run.id)
        if run.status == "cancel_requested":
            transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
            return "done"
        transition(session, run, RunStatus.PREPARING, event_type="executor.preparing", payload={})
        audio = session.scalar(
            select(Artifact).where(
                Artifact.run_id == run.parameters["speech_run_id"], Artifact.artifact_type == "audio"
            )
        )
        if not audio or audio.trashed_at is not None:
            raise ValueError("Completed canonical speech is unavailable")
        frozen_inputs = list(run.parameters.get("media_inputs", []))
        if frozen_inputs:
            from app.agent_media import verify_published_inputs

            verify_published_inputs(session, run)
            if len(audio.sha256) != 64:
                raise ValueError("Generated canonical speech has no recorded checksum")
            frozen_inputs.append(
                {
                    "id": audio.id,
                    "path": audio.relative_path,
                    "size": audio.size_bytes,
                    "sha256": audio.sha256,
                    "type": audio.artifact_type,
                    "mime": audio.mime_type,
                }
            )
        request = FullAvatarRequest.model_validate(
            {**run.parameters["request"], "audio_artifact_id": audio.id, "speech_text": None}
        )
        publish_avatar(
            session,
            request,
            task=run.task,
            parent_run_id=run.id,
            execution_deadline_at=run.parameters.get("execution_deadline_at"),
            _prepare_translation=False,
        )
        if frozen_inputs:
            for stage in session.scalars(
                select(Run).where(Run.task_id == run.task_id, Run.parent_run_id == run.id)
            ):
                stage.parameters = {
                    **stage.parameters,
                    "media_inputs": frozen_inputs,
                    "parent_artifact_ids": [
                        *stage.parameters.get("parent_artifact_ids", []),
                        run.parameters["agent_media_preparation_id"],
                    ],
                }
                stage.triggered_by = run.triggered_by
        prepare_avatar_prompts(session, run.task)
        transition(session, run, RunStatus.RUNNING, event_type="executor.started", payload={})
        transition(
            session,
            run,
            RunStatus.SUCCEEDED,
            event_type="media.plan_prepared",
            payload={"task_id": run.task_id},
        )
        return "done"
