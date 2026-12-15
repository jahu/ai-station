"""Private, queued rendering of a single performer in an uploaded film."""

import json
import secrets
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.host_media_executor import HostMediaExecutor
from app.live import reference
from app.live_executor import RAM_MIB, LiveRunnerClient
from app.models import Artifact, Run, Task
from app.paths import safe_join
from app.permissions import require
from app.resources import reserve_gpu
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.runs import create_run, run_dict

router = APIRouter(prefix="/api/video-swap", tags=["video swap"])
DB = Annotated[Session, Depends(session_scope, scope="function")]
NAME = "video_swap"
INTENT = "video.swap"
PERMISSIONS = ["filesystem_read", "workspace_write"]


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    video_artifact_id: UUID
    image_artifact_id: UUID
    voice_artifact_id: UUID | None = None


def source(session, identity, owner):
    item = session.get(Artifact, str(identity))
    if (
        item is None
        or item.owner_id != owner
        or item.artifact_type != "video"
        or item.mime_type not in {"video/mp4", "video/quicktime", "video/webm"}
        or item.trashed_at
        or item.purged_at
        or item.purge_run_id
        or not item.relative_path.startswith("artifacts/")
        or not 1 <= item.size_bytes <= 512 * 1024**2
    ):
        raise ValueError("Choose an available MP4, MOV or WebM in your Library up to 512 MiB")
    root = get_settings().data_dir.resolve()
    path = safe_join(root, item.relative_path)
    if (
        path != root / item.relative_path
        or not path.is_file()
        or path.stat().st_size != item.size_bytes
        or path.stat().st_nlink != 1
    ):
        raise ValueError("The source video changed or is unavailable")
    return {k: getattr(item, k) for k in ("relative_path", "sha256", "size_bytes")}


def inputs(session, params, owner):
    video = source(session, params["video_artifact_id"], owner)
    image = reference(session, params["image_artifact_id"], "image", owner)
    voice = params.get("voice_artifact_id")
    return {
        "video": video,
        "image": image,
        "voice": reference(session, voice, "voice", owner) if voice else None,
    }


@router.get("/capabilities")
def capabilities():
    try:
        return RunnerClient().request("GET", "/v1/video-swap/capabilities")
    except (RunnerError, RunnerUnavailable):
        return {"available": False, "reason": "Connect a Host Runner with Video Swap support."}


def result(session, run):
    output = None
    if run.status == "succeeded":
        output = session.scalar(
            select(Artifact.id).where(
                Artifact.run_id == run.id,
                Artifact.owner_id == run.owner_id,
                Artifact.artifact_type == "video",
                Artifact.trashed_at.is_(None),
                Artifact.purged_at.is_(None),
                Artifact.purge_run_id.is_(None),
            )
        )
    return {"run": run_dict(run), "output_id": output}


@router.get("/runs")
def history(session: DB):
    rows = session.scalars(
        select(Run).where(Run.executor_type == NAME).order_by(Run.created_at.desc()).limit(12)
    )
    return [result(session, row) for row in rows]


@router.post("/runs", status_code=202)
def start(body: Start, session: DB):
    scope = getattr(session, "scope", None)
    if scope is None or scope.read_only or scope.inspect_all:
        raise HTTPException(403, "Use your own workspace to render a video")
    identity = str(body.client_request_id)
    request = body.model_dump(mode="json", exclude={"client_request_id"})

    def existing(task):
        if (
            task
            and task.intent == INTENT
            and task.owner_id == scope.user_id
            and task.metadata_json.get("swap_request") == request
        ):
            run = session.scalar(select(Run).where(Run.task_id == identity, Run.executor_type == NAME))
            if run:
                return result(session, run)
        raise HTTPException(409, "This request identity is already in use")

    previous = session.get(Task, identity)
    if previous:
        return existing(previous)
    try:
        frozen = inputs(session, request, scope.user_id)
    except (ValueError, OSError) as exc:
        raise HTTPException(
            422, "Choose an available video, portrait and optional voice sample from your own Library"
        ) from exc
    ready = capabilities()
    if not ready.get("available"):
        raise HTTPException(409, ready.get("reason") or "Prepare Live before rendering")
    params = {
        **request,
        **frozen,
        "parent_artifact_ids": [v for v in request.values() if v],
        "managed_runtime": ready["managed_runtime"],
        "eligible_gpu_indices": ready["eligible_gpu_indices"],
        "seed": secrets.randbelow(2**31),
    }
    task = Task(
        id=identity,
        title="Video Swap · face and voice" if body.voice_artifact_id else "Video Swap · face",
        prompt="Render the source performance with the selected references",
        capability=INTENT,
        intent=INTENT,
        status="open",
        metadata_json={"swap_request": request},
    )
    try:
        session.add(task)
        session.flush()
        run = create_run(
            session,
            task,
            run_type="video",
            capability=INTENT,
            executor_type=NAME,
            operation_key="swap:1",
            parameters=params,
            permissions=PERMISSIONS,
            requested_resources={"ram_mib": RAM_MIB},
            requested_gpu="auto",
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        return existing(session.get(Task, identity))
    return result(session, run)


class SwapRunnerClient(LiveRunnerClient):
    executor = NAME
    endpoint = "video-swap"


class SwapExecutor(HostMediaExecutor):
    name = NAME
    suffix = ".mp4"
    artifact_type = "video"
    mime_type = "video/mp4"

    def runner(self, run):
        return SwapRunnerClient()

    def fence_missing_dispatch(self, runner, run):
        runner.cancel_process(run.id)

    def validate_inputs(self, session, run):
        frozen = inputs(session, run.parameters, run.owner_id)
        if any(run.parameters[k] != v for k, v in frozen.items()):
            raise ValueError("A Video Swap source changed after submission")

    def reserve_devices_from_hardware(self, session, run, hardware):
        # The two engines run sequentially on one reserved device.
        cards = [
            v for v in hardware.get("gpus", []) if int(v["index"]) in run.parameters["eligible_gpu_indices"]
        ]
        free = [
            int(v["index"])
            for v in cards
            if (v.get("memory_total_mib") or 0) - (v.get("memory_used_mib") or 0) >= 3072
        ]
        if cards and not free:
            return None
        return reserve_gpu(session, run, free)

    def _start(self, runner, run, allocated, output):
        for permission in PERMISSIONS:
            require(run.effective_permissions, permission)
        if run.requested_resources.get("ram_mib") != RAM_MIB:
            raise ValueError("Missing Video Swap RAM reservation")
        return runner.request(
            "POST",
            "/v1/runs/video-swap",
            {
                "run_id": run.id,
                **{k: run.parameters[k] for k in ("managed_runtime", "video", "image", "voice", "seed")},
                "gpu": int(allocated),
                "ram_mib": RAM_MIB,
                "permissions": PERMISSIONS,
            },
        )

    def on_inspection(self, session, run, info):
        for line in info.get("stdout", "").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(value, dict)
                and value.get("swap_phase") in ("voice", "faces", "encoding")
                and type(value.get("frames")) is int
            ):
                run.metadata_json = {
                    **run.metadata_json,
                    "swap_phase": value["swap_phase"],
                    "swap_frames": value["frames"],
                }

    def output_metadata(self, output):
        import av

        from app.source_media import media_format

        path = safe_join(get_settings().data_dir, output)
        with path.open("rb") as raw:
            fmt = media_format(raw.read(32))
            raw.seek(0)
            with av.open(
                raw,
                format=fmt,
                options={"protocol_whitelist": "pipe", "enable_drefs": "0", "use_absolute_path": "0"},
            ) as movie:
                video = movie.streams.video[0]
                if not video.frames or not video.average_rate or video.codec_context.name != "h264":
                    raise ValueError("Missing rendered Video Swap frames")
                return {
                    "frames": video.frames,
                    "fps": float(video.average_rate),
                    "width": video.width,
                    "height": video.height,
                    "has_audio": bool(movie.streams.audio),
                    "synthetic": True,
                }
