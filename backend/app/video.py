"""Queued local Wan text/image video generation through the native Runner."""

import math
import re
import time
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.db import session_scope, utcnow
from app.host_media_executor import HostMediaExecutor
from app.models import Artifact
from app.motion_artifacts import MotionArtifacts
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.runs import create_run, create_task, run_dict
from app.video_schema import (
    BOUNDED_VIDEO_LANDSCAPE,
    BOUNDED_VIDEO_MINIMUM_STEPS,
    BOUNDED_VIDEO_PORTRAIT,
    BOUNDED_VIDEO_RESOLUTIONS,
)
from app.video_schema import VideoRequest as VideoRequest

router = APIRouter(prefix="/api/video", tags=["video"])
DB = Annotated[Session, Depends(session_scope, scope="function")]
DEFAULT_NATIVE_WINDOW_FRAMES = 81


@router.post("/uploads", status_code=201)
def upload_video(session: DB, file: Annotated[UploadFile, File()]):
    import tempfile
    from pathlib import Path

    from app.artifacts import register_file
    from app.serialize import artifact_dict
    from app.source_media import MAX_MEDIA, media_format

    data = file.file.read(MAX_MEDIA + 1)
    if len(data) > MAX_MEDIA:
        raise HTTPException(422, "Choose a source video up to 96 MiB")
    try:
        webm = media_format(data) == "matroska"
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with tempfile.NamedTemporaryFile(suffix=".webm" if webm else ".mp4") as temp:
        temp.write(data)
        temp.flush()
        item = register_file(
            session,
            source=Path(temp.name),
            artifact_type="video",
            mime_type="video/webm" if webm else "video/mp4",
            original_filename=Path(file.filename or "video").name[:300],
            run_id=None,
            metadata={"source": "upload", "operation": "video.input"},
        )
    session.commit()
    return artifact_dict(item)


def valid_guidance_observation(value):
    return (
        isinstance(value, dict)
        and set(value) == {"size_bytes", "sha256"}
        and type(value["size_bytes"]) is int
        and 0 < value["size_bytes"] <= 65536
        and isinstance(value["sha256"], str)
        and len(value["sha256"]) == 64
        and all(character in "0123456789abcdef" for character in value["sha256"])
    )


def bounded_video_profile(profile):
    profiles = profile.get("memory_profiles")
    if not isinstance(profiles, list):
        return None
    return next(
        (
            row
            for row in profiles
            if isinstance(row, dict)
            and row.get("id") == "bounded_11g"
            and row.get("available") is True
            and row.get("ram_mib") == 11264
        ),
        None,
    )


def require_bounded_video_profile(profile):
    selected = bounded_video_profile(profile)
    if profile.get("available") is not True or selected is None:
        raise HTTPException(409, "The reduced-RAM video profile is unavailable; refresh Video setup")
    return selected


def recommended_profile(profile, available_mib):
    if profile.get("configuration_source") == "managed":
        return "bounded_11g"
    standard = profile.get("memory_estimate_mib")
    bounded = bounded_video_profile(profile)
    windows = bounded.get("native_windows") if bounded is not None else None
    if (
        profile.get("available")
        and isinstance(windows, list)
        and {"width": 1280, "height": 704, "frames": 121} in windows
    ):
        return "bounded_11g"
    if (
        profile.get("available")
        and bounded
        and type(standard) in (int, float)
        and math.isfinite(standard)
        and standard > 11264
        and type(available_mib) in (int, float)
        and math.isfinite(available_mib)
        and 0 <= available_mib < standard + 1024
    ):
        return "bounded_11g"
    return "default"


def bounded_native_windows(profile):
    bounded = bounded_video_profile(profile)
    windows = bounded.get("native_windows", []) if bounded is not None else []
    if not isinstance(windows, list):
        raise HTTPException(409, "The Runner advertised an unsupported native video window")
    result = {}
    for window in windows:
        if (
            not isinstance(window, dict)
            or set(window) != {"width", "height", "frames"}
            or any(type(value) is not int for value in window.values())
            or window["frames"] != 121
            or (window["width"], window["height"]) not in BOUNDED_VIDEO_RESOLUTIONS
        ):
            raise HTTPException(409, "The Runner advertised an unsupported native video window")
        result[window["width"], window["height"]] = window["frames"]
    return result


def native_window_frames(body, profile):
    """Use only the selected recipe's qualified geometry; legacy plans stay 81."""
    effective = "bounded_11g" if profile.get("configuration_source") == "managed" else body.memory_profile
    if effective != "bounded_11g" or not profile.get("available"):
        return DEFAULT_NATIVE_WINDOW_FRAMES
    windows = bounded_native_windows(profile)
    if body.steps < BOUNDED_VIDEO_MINIMUM_STEPS:
        return DEFAULT_NATIVE_WINDOW_FRAMES
    return windows.get((body.width, body.height), DEFAULT_NATIVE_WINDOW_FRAMES)


@router.get("/capabilities")
def capabilities():
    try:
        runner = RunnerClient()
        profile = runner.request("GET", "/v1/video/capabilities")
        available = None
        if profile.get("available") and bounded_video_profile(profile) is not None:
            try:
                available = (runner.hardware().get("memory") or {}).get("available_mib")
            except (RunnerError, RunnerUnavailable):
                pass
        return {**profile, "recommended_memory_profile": recommended_profile(profile, available)}
    except (RunnerError, RunnerUnavailable):
        return {
            "available": False,
            "backend": "wan2.2-5b",
            "reason": "Host Runner video integration is unavailable",
        }


def memory_reservation(body, observed_profile):
    if managed_parameters(body, observed_profile):
        return 11264
    if body.memory_profile == "default":
        return observed_profile.get("memory_estimate_mib", 16384)
    selected = require_bounded_video_profile(observed_profile)
    validate_bounded_geometry(body, observed_profile)
    return selected["ram_mib"]


def bounded_video_resolutions(profile):
    selected = bounded_video_profile(profile)
    resolutions = selected.get("resolutions") if selected is not None else None
    width, height = BOUNDED_VIDEO_PORTRAIT
    if isinstance(resolutions, list) and {"width": width, "height": height} in resolutions:
        return BOUNDED_VIDEO_RESOLUTIONS
    return (BOUNDED_VIDEO_LANDSCAPE,)


def validate_bounded_geometry(body, profile):
    geometry = (body.width, body.height)
    if geometry not in BOUNDED_VIDEO_RESOLUTIONS or body.steps < BOUNDED_VIDEO_MINIMUM_STEPS:
        raise HTTPException(
            422, "This video profile uses landscape 1280×704 or portrait 704×1280 and at least 20 steps"
        )
    if geometry not in bounded_video_resolutions(profile):
        raise HTTPException(
            409,
            "This Host Runner does not advertise native portrait footage; update the video runtime before generating it",
        )


def managed_video_binding(profile):
    observed, eligible = profile.get("managed_runtime"), profile.get("eligible_gpu_indices")
    valid = isinstance(observed, dict) and set(observed) == {"profile", "manifest_sha256", "environment_id"}
    try:
        valid = (
            valid
            and observed["profile"] == "wan22-5b-linux-x86-64-python312-v1"
            and bool(re.fullmatch(r"[a-f0-9]{64}", observed["manifest_sha256"]))
            and bool(re.fullmatch(r"[a-f0-9]{64}", observed["environment_id"]))
        )
    except (TypeError, ValueError, KeyError):
        valid = False
    if (
        not valid
        or not isinstance(eligible, list)
        or not eligible
        or any(type(i) is not int or i < 0 for i in eligible)
    ):
        raise HTTPException(
            409, "The managed video profile requires its frozen environment and compatible GPUs"
        )
    require_bounded_video_profile(profile)
    return observed, eligible


def managed_parameters(body, profile):
    if profile.get("configuration_source") != "managed":
        return {}
    observed, eligible = managed_video_binding(profile)
    validate_bounded_geometry(body, profile)
    if body.gpu != "auto" and int(body.gpu) not in eligible:
        raise HTTPException(422, "Choose a GPU compatible with the prepared video profile")
    return {
        "managed_runtime": dict(observed),
        "managed_video_gpu_indices": list(eligible),
        "memory_profile": "bounded_11g",
        **(
            {"video_model": profile["video_model"], "checkpoint": profile["video_model"]["checkpoint"]}
            if profile.get("video_model")
            else {}
        ),
    }


def bounded_checkpoint_observation(profile):
    observed = profile.get("profile_observation")
    if (
        not isinstance(observed, dict)
        or set(observed) != {"wan_model", "wan_text_encoder", "wan_vae"}
        or not all(
            isinstance(item, dict)
            and set(item) == {"size_bytes", "mtime"}
            and type(item["size_bytes"]) is int
            and item["size_bytes"] >= 0
            and type(item["mtime"]) in (int, float)
            and 0 <= item["mtime"] < math.inf
            for item in observed.values()
        )
    ):
        raise HTTPException(409, "The Runner must verify its video checkpoint files before generation")
    return observed


def managed_video_limits(profile):
    managed_video_binding(profile)
    bounded_checkpoint_observation(profile)
    windows = bounded_native_windows(profile)
    return {
        "memory_profile": "bounded_11g",
        "minimum_steps": BOUNDED_VIDEO_MINIMUM_STEPS,
        "resolutions": [
            {
                "width": width,
                "height": height,
                "maximum_native_frames": windows.get((width, height), DEFAULT_NATIVE_WINDOW_FRAMES),
            }
            for width, height in bounded_video_resolutions(profile)
        ],
    }


def managed_native_budget(run):
    budget = HostMediaExecutor.native_budget(run)
    if run.parameters.get("managed_runtime"):
        if "deadline_at" not in budget:
            raise ValueError("Managed video requires its frozen workflow expiry")
        # A film may span many clips; every individual owned native process
        # retains the established one-hour ceiling and its persisted deadline.
        budget["deadline_at"] = min(budget["deadline_at"], time.time() + 3600)
    return budget


def create_video_run(
    session, body, *, task=None, parent_run_id=None, observed_profile=None, _prepare_translation=True
):
    observed_profile = capabilities() if observed_profile is None else observed_profile
    if body.model_id:
        from app.video_models import profile_for

        observed_profile = profile_for(
            session, body.model_id, observed_profile, requested_geometry=(body.width, body.height)
        )
    if observed_profile.get("backend") == "wan22-svi-pro-q4":
        from app.svi_runs import create_svi_run

        return create_svi_run(
            session,
            body,
            task=task,
            parent_run_id=parent_run_id,
            observed_profile=observed_profile,
            _prepare_translation=_prepare_translation,
        )
    if body.frames > native_window_frames(body, observed_profile):
        raise HTTPException(409, "The selected Runner has not qualified larger native video windows")
    managed = managed_parameters(body, observed_profile)
    reservation = None
    checkpoint_observation = None
    if body.memory_profile != "default" or managed:
        reservation = memory_reservation(body, observed_profile)
        checkpoint_observation = bounded_checkpoint_observation(observed_profile)
    source = None
    if body.image_artifact_id:
        source = session.get(Artifact, str(body.image_artifact_id))
        if (
            source is None
            or source.trashed_at is not None
            or source.artifact_type != "image"
            or source.mime_type not in {"image/png", "image/jpeg"}
        ):
            raise HTTPException(422, "Choose a PNG/JPEG first-frame image")
    task = task or create_task(
        session, title=body.prompt[:80], prompt=body.prompt, capability="video.generate"
    )
    parameters = {
        **body.model_dump(mode="json", exclude={"gpu", "image_artifact_id"}),
        **managed,
        **({"execution_deadline_at": (utcnow() + timedelta(hours=24)).isoformat()} if managed else {}),
        "image_relative": source.relative_path if source else None,
        "parent_artifact_ids": [source.id] if source else [],
        "backend": "wan2.2-5b",
        "fps": 24,
        **({"profile_observation": checkpoint_observation} if checkpoint_observation is not None else {}),
    }
    from app.vision_inputs import pin_media_inputs

    pin_media_inputs(session, parent_run_id, parameters)
    run = create_run(
        session,
        task,
        run_type="video",
        capability="video.generate",
        executor_type="wan_video",
        permissions=["filesystem_read", "workspace_write"],
        requested_gpu=body.gpu,
        requested_resources={"ram_mib": reservation} if reservation is not None else {},
        retry_class="inspect",
        parent_run_id=parent_run_id,
        parameters=parameters,
    )
    if _prepare_translation:
        from app.media_translation import enqueue_translation

        enqueue_translation(session, run, body.translation)
    return run


@router.post("/runs", status_code=202)
def generate(body: VideoRequest, session: DB):
    from app.video_models import profile_for

    observed = profile_for(session, body.model_id, requested_geometry=(body.width, body.height))
    if not observed["available"]:
        raise HTTPException(409, "Local video is unavailable; inspect Video setup before generating")
    run = create_video_run(session, body, observed_profile=observed)
    session.commit()
    return run_dict(run)


class VideoExecutor(MotionArtifacts, HostMediaExecutor):
    name = "wan_video"
    suffix = ".mp4"
    artifact_type = "video"
    mime_type = "video/mp4"

    def reserve_devices_from_hardware(self, session, run, hardware):
        if run.parameters.get("frames", 0) > 81:
            hardware = {
                **hardware,
                "gpus": [
                    g
                    for g in hardware.get("gpus", [])
                    if type(g.get("memory_total_mib")) in (int, float)
                    and math.isfinite(g["memory_total_mib"])
                    and g["memory_total_mib"] >= 12288
                ],
            }
        if run.parameters.get("managed_runtime"):
            hardware = {
                **hardware,
                "gpus": [
                    g
                    for g in hardware.get("gpus", [])
                    if int(g["index"]) in run.parameters.get("managed_video_gpu_indices", [])
                ],
            }
        return super().reserve_devices_from_hardware(session, run, hardware)

    def validate_inputs(self, session, run):
        from app.media_translation import validate_media_translation

        validate_media_translation(session, run)
        if run.parameters.get("media_inputs"):
            from app.agent_media import verify_published_inputs

            verify_published_inputs(session, run)

    def _start(self, runner, run, allocated, output):
        strategy = run.parameters.get("continuation_strategy", "cached_latents_v1")
        if strategy not in ("cached_latents_v1", "last_frame_v1", "last_frame_apg_v1"):
            raise ValueError("Unknown frozen video continuation strategy")
        if strategy == "last_frame_apg_v1" and not valid_guidance_observation(
            run.parameters.get("guidance_observation")
        ):
            raise ValueError("The frozen APG implementation observation is missing or invalid")
        continuation = None
        motion = None
        if run.parameters.get("previous_video_run_id"):
            from sqlalchemy import select

            from app.db import session_factory
            from app.models import Run

            with session_factory()() as session:
                previous = session.get(Run, run.parameters["previous_video_run_id"])
                artifact = (
                    session.scalar(
                        select(Artifact).where(
                            Artifact.run_id == previous.id, Artifact.artifact_type == "video"
                        )
                    )
                    if previous and previous.status == "succeeded" and previous.task_id == run.task_id
                    else None
                )
                if not artifact or artifact.trashed_at is not None:
                    raise ValueError("Successful prior motion context is unavailable")
                motion = (
                    artifact.metadata_json.get("motion_context") if strategy == "cached_latents_v1" else None
                )
                if motion:
                    context = session.get(Artifact, artifact.metadata_json.get("motion_context_artifact_id"))
                    if not context or context.trashed_at is not None or context.run_id != previous.id:
                        raise ValueError("Restore the preceding motion checkpoint before continuing")
                continuation = {
                    "relative_path": artifact.relative_path,
                    "sha256": artifact.sha256,
                    "size_bytes": artifact.size_bytes,
                }

        keys = (
            "prompt",
            "negative_prompt",
            "image_relative",
            "width",
            "height",
            "frames",
            "steps",
            "cfg",
            "seed",
        )
        return runner.request(
            "POST",
            "/v1/runs/video",
            {
                "run_id": run.id,
                **({"checkpoint": run.parameters["checkpoint"]} if run.parameters.get("checkpoint") else {}),
                **(
                    {"managed_runtime": run.parameters["managed_runtime"]}
                    if run.parameters.get("managed_runtime")
                    else {}
                ),
                **managed_native_budget(run),
                "gpu": int(allocated),
                "permissions": run.effective_permissions,
                **({"continuation": continuation} if continuation else {}),
                **(
                    {"continuation_frames": 1}
                    if continuation and strategy in ("last_frame_v1", "last_frame_apg_v1")
                    else {}
                ),
                **(
                    {
                        "continuation_guidance": "apg_v1",
                        "guidance_observation": run.parameters["guidance_observation"],
                    }
                    if continuation and strategy == "last_frame_apg_v1"
                    else {}
                ),
                **(
                    {"motion_context": {k: motion[k] for k in ("relative_path", "sha256", "size_bytes")}}
                    if motion
                    else {}
                ),
                **{key: run.parameters[key] for key in keys},
                **(
                    {"memory_profile": run.parameters["memory_profile"]}
                    if run.parameters.get("memory_profile")
                    else {}
                ),
                **({"image_relative": None} if continuation else {}),
                **(
                    {"profile_observation": run.parameters["profile_observation"]}
                    if run.parameters.get("profile_observation") is not None
                    else {}
                ),
            },
        )
