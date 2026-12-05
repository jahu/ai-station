"""Queued local music generation, request receipts and general audio artifacts."""

import hashlib
import json
import secrets
import wave
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_serializer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope, utcnow
from app.host_media_executor import HostMediaExecutor
from app.media_translation_text import TranslationOptions
from app.models import Run, Task
from app.music_schema import MAX_DURATION_SECONDS, MIN_DURATION_SECONDS, MusicSettings
from app.paths import safe_join
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.runs import create_run, run_dict
from app.runtime_readiness import reject_checking

router = APIRouter(prefix="/api/audio/music")
DB = Annotated[Session, Depends(session_scope, scope="function")]
MODEL_REVISION = "19671f406d603126926c1b7e2adc169acbcade22"
CODE_REVISION = "ca1e85fe9430179831e6bc6be790c332190a3866"
PROFILE_SHA256 = "912b4a5cd50f729d8874dcbd44776d87643f04d199b748ba3706b7181a69c658"


class MusicRequest(MusicSettings):
    client_request_id: UUID
    caption: str = Field(min_length=1, max_length=512)
    translation: TranslationOptions | None = None

    @model_serializer(mode="wrap")
    def legacy_identity(self, handler):
        values = handler(self)
        if self.translation is None:
            values.pop("translation", None)
        return values


@router.get("/capabilities")
def capabilities():
    try:
        return RunnerClient().request("GET", "/v1/music/capabilities")
    except (RunnerError, RunnerUnavailable):
        return {"available": False, "reason": "Local music runtime is not configured"}


def fingerprint(body):
    payload = body.model_dump(mode="json")
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def existing(session, body, task=None):
    task = task or session.get(Task, str(body.client_request_id))
    if task is None:
        return None
    prior = session.scalar(
        select(Run).where(Run.task_id == task.id, Run.operation_key == f"music:{body.client_request_id}")
    )
    if prior and prior.metadata_json.get("music_request_sha256") == fingerprint(body):
        return prior
    if prior or task.id == str(body.client_request_id):
        raise HTTPException(409, "Request ID already belongs to a different task or music request")
    return None


@router.post("/runs", status_code=202)
def generate(body: MusicRequest, session: DB):
    try:
        run = create_music_run(session, body)
        session.commit()
    except IntegrityError:
        session.rollback()
        run = existing(session, body)
        if run is None:
            raise HTTPException(409, "Music request changed during submission; retry this request") from None
    return run_dict(run)


def validate_music_profile(ready, *, gpu="auto", duration_seconds=MIN_DURATION_SECONDS):
    reject_checking(ready, "audio.music")
    if not ready.get("available") or ready.get("profile_sha256") != PROFILE_SHA256:
        raise HTTPException(409, ready.get("reason", "The approved local music preset is unavailable"))
    managed = ready.get("configuration_source") == "managed"
    eligible = ready.get("eligible_gpu_indices", [])
    if managed and (
        not ready.get("runtime_manifest_sha256")
        or not isinstance(eligible, list)
        or not eligible
        or any(type(i) is not int or i < 0 for i in eligible)
    ):
        raise HTTPException(409, "The managed music profile needs its frozen runtime and eligible GPUs")
    if managed and gpu != "auto" and int(gpu) not in eligible:
        raise HTTPException(422, "Choose a GPU compatible with the prepared music profile")
    maximum = ready.get("max_seconds")
    limit = min(MAX_DURATION_SECONDS, maximum) if type(maximum) is int else 0
    if not MIN_DURATION_SECONDS <= duration_seconds <= limit:
        raise HTTPException(422, "Duration exceeds this music runtime's supported limit")
    return managed, eligible, limit


def create_music_run(session, body, *, task=None, parent_run_id=None, observed_profile=None):
    prior = existing(session, body, task)
    if prior is not None:
        return prior
    from app.music_models import profile_for

    ready = (
        profile_for(session, body.model_id, observed_profile)
        if body.model_id
        else (capabilities() if observed_profile is None else observed_profile)
    )
    managed, eligible, _ = validate_music_profile(ready, gpu=body.gpu, duration_seconds=body.duration_seconds)
    if task is None:
        task = Task(
            id=str(body.client_request_id),
            title=body.caption[:80],
            prompt=body.caption,
            capability="audio.music",
            metadata_json={},
        )
        session.add(task)
        session.flush()
    run = create_run(
        session,
        task,
        run_type="audio",
        capability="audio.music",
        executor_type="ace_step_music",
        operation_key=f"music:{body.client_request_id}",
        permissions=["filesystem_read", "workspace_write"],
        requested_gpu=body.gpu,
        # Qualified 10/30 s CPU-offloaded Runs peaked below 8 GiB RSS.
        # Keep 4 GiB headroom for short clips and a larger long-clip budget.
        requested_resources={
            "ram_mib": 12288
            if body.duration_seconds <= 60
            else 18432
            if ready.get("runtime_manifest_sha256")
            else 16384
        },
        retry_class="inspect",
        parent_run_id=parent_run_id,
        parameters={
            **(
                {
                    "execution_deadline_at": (utcnow() + timedelta(hours=1)).isoformat(),
                    "model_id": str(body.model_id),
                    "music_model": ready["music_model"],
                }
                if body.model_id
                else {}
            ),
            **({"managed_music_gpu_indices": eligible} if managed else {}),
            **(
                {"runtime_manifest_sha256": ready["runtime_manifest_sha256"]}
                if ready.get("configuration_source") == "managed" and ready.get("runtime_manifest_sha256")
                else {}
            ),
            **({"translation": body.translation.model_dump()} if body.translation is not None else {}),
            "caption": body.caption,
            "lyrics": body.lyrics,
            "instrumental": body.instrumental,
            "duration_seconds": body.duration_seconds,
            "seed": body.seed if body.seed is not None else secrets.randbelow(2**31),
            "backend": "ace-step-1.5",
            "model_revision": MODEL_REVISION,
            "code_revision": CODE_REVISION,
            "profile_sha256": PROFILE_SHA256,
        },
        metadata={"music_request_sha256": fingerprint(body)},
    )
    from app.media_translation import enqueue_translation

    enqueue_translation(session, run, body.translation)
    return run


def wav_metadata(path):
    if path.stat().st_size > 240 * 1024 * 1024:
        raise ValueError("Music WAV exceeds its output limit")
    try:
        with wave.open(str(path), "rb") as audio:
            rate, frames = audio.getframerate(), audio.getnframes()
            channels, width = audio.getnchannels(), audio.getsampwidth()
            if rate != 48000 or channels not in {1, 2} or width != 2 or not 10 <= frames / rate <= 601:
                raise ValueError("Music must be 48 kHz, 16-bit mono/stereo PCM, 10–600 s")
            remaining, audible = frames, False
            while remaining:
                count = min(remaining, 48000)
                block = audio.readframes(count)
                if len(block) != count * channels * width:
                    raise ValueError("Music WAV is truncated")
                audible = audible or bool(block.strip(b"\0"))
                remaining -= count
            if not audible:
                raise ValueError("Music output is entirely silent")
            return {"duration_seconds": frames / rate, "sample_rate": rate, "channels": channels}
    except (wave.Error, EOFError) as exc:
        raise ValueError("Music output is not an intact PCM WAV") from exc


class MusicExecutor(HostMediaExecutor):
    name = "ace_step_music"
    suffix = ".wav"
    artifact_type = "audio"
    mime_type = "audio/wav"

    def reserve_devices_from_hardware(self, session, run, hardware):
        if run.parameters.get("runtime_manifest_sha256"):
            eligible = run.parameters.get("managed_music_gpu_indices", [])
            hardware = {
                **hardware,
                "gpus": [g for g in hardware.get("gpus", []) if int(g["index"]) in eligible],
            }
        return super().reserve_devices_from_hardware(session, run, hardware)

    def validate_inputs(self, session, run):
        from app.media_translation import validate_media_translation

        validate_media_translation(session, run)
        if run.parameters.get("music_model"):
            from app.music_models import frozen_model, same_model

            current = frozen_model(session, run.parameters["music_model"]["definition_id"])
            if not same_model(current, run.parameters["music_model"]):
                raise ValueError("The selected music model changed after submission")

    def _start(self, runner, run, allocated, output):
        return runner.request(
            "POST",
            "/v1/runs/music",
            {
                "run_id": run.id,
                **{
                    name: run.parameters[name]
                    for name in ("caption", "lyrics", "instrumental", "duration_seconds", "seed")
                },
                "gpu": int(allocated),
                "permissions": run.effective_permissions,
                **(
                    {
                        "checkpoint": run.parameters["music_model"]["checkpoint"],
                        "managed_runtime": run.parameters["music_model"]["binding"]["managed_runtime"],
                    }
                    if run.parameters.get("music_model")
                    else {}
                ),
                **(
                    {"runtime_manifest_sha256": run.parameters["runtime_manifest_sha256"]}
                    if run.parameters.get("runtime_manifest_sha256")
                    else {}
                ),
                **self.native_budget(run),
            },
        )

    def output_metadata(self, output):
        return wav_metadata(safe_join(get_settings().data_dir, output))

    def on_success(self, session, run, artifact):
        if abs(artifact.metadata_json["duration_seconds"] - run.parameters["duration_seconds"]) > 1:
            raise ValueError("Music output duration differs from the requested duration")
        artifact.title = run.parameters["caption"][:200]
        artifact.metadata_json = {
            **artifact.metadata_json,
            "actual_gpu": run.actual_gpu,
            "prompt": run.parameters["caption"],
            "lyrics": run.parameters["lyrics"],
            "instrumental": run.parameters["instrumental"],
            **({"model_id": run.parameters["model_id"]} if run.parameters.get("model_id") else {}),
        }
