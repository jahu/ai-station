"""Closed, deterministic MCP requests to the existing media job services."""

from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from app.audio_schema import SpeechRequest
from app.avatar_schema import FullAvatarSettings
from app.avatars import AvatarRequest
from app.effects_schema import EffectsRequest
from app.image_schema import ImageCfg, ImageDimension, ImageMaxSide, ImageRequest, ImageSteps
from app.mcp_operations import Mutation, library_artifact, record_operation, require, reservation
from app.models import Run, Task
from app.music_schema import MusicSettings
from app.transcription import TranscriptionRequest
from app.video_schema import MAX_VIDEO_SECONDS, LongVideoSettings, VideoRequest, VideoScene


class ImageControls(Mutation):
    model: str | None = Field(default=None, min_length=1, max_length=200)
    steps: ImageSteps | None = None
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)

    def idempotency_fields(self):
        if self.model is None:
            return None
        try:
            return {"model": str(UUID(self.model))}
        except ValueError:
            return None


class GenerateImage(ImageControls):
    prompt: str = Field(min_length=1, max_length=10_000)
    width: ImageDimension | None = None
    height: ImageDimension | None = None
    cfg: ImageCfg | None = None


class EditImage(ImageControls):
    instruction: str = Field(min_length=1, max_length=10_000)
    input_artifact_ids: list[UUID] = Field(min_length=1, max_length=8)
    max_side: ImageMaxSide | None = None


class RecomposeImage(GenerateImage):
    input_artifact_ids: list[UUID] = Field(min_length=1, max_length=8)


class UpscaleImage(Mutation):
    artifact_id: UUID


class GenerateVideo(VideoRequest, Mutation):
    gpu: Literal["auto"] = "auto"
    duration_seconds: int | None = Field(default=None, ge=1, le=MAX_VIDEO_SECONDS, strict=True)
    composition_mode: Literal["continuous", "shots"] | None = Field(
        default=None, exclude_if=lambda value: value in (None, "continuous")
    )
    scenes: list[VideoScene] | None = Field(
        default=None, min_length=1, max_length=20, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def one_length_control(self):
        if self.duration_seconds is not None and "frames" in self.model_fields_set:
            raise PydanticCustomError("video_length_conflict", "Choose duration_seconds or frames")
        if self.composition_mode is not None or self.scenes is not None:
            if self.duration_seconds is None:
                raise PydanticCustomError(
                    "video_composition_requires_duration", "Provide duration_seconds for film composition"
                )
            LongVideoSettings.model_validate(
                self.model_dump(mode="python", exclude={"frames", "wait_seconds", "idempotency_key"})
            )
        return self


class AnimateImage(GenerateVideo):
    image_artifact_id: UUID


class GenerateAvatar(AvatarRequest, FullAvatarSettings, Mutation):
    gpu: Literal["auto"] = "auto"

    @model_validator(mode="after")
    def whole_recording_controls(self):
        if self.generation_profile is not None and "frames" in self.model_fields_set:
            raise ValueError("The whole-recording profile uses the complete recording; omit frames")
        return self


class GenerateSpeech(SpeechRequest, Mutation):
    gpu: Literal["auto"] = "auto"
    reference_artifact_id: UUID | None = None


class TranscribeAudio(TranscriptionRequest, Mutation):
    client_request_id: None = None


class GenerateMusic(MusicSettings, Mutation):
    gpu: Literal["auto"] = "auto"
    caption: str = Field(min_length=1, max_length=512)


class GenerateSoundEffects(EffectsRequest, Mutation):
    gpu: Literal["auto"] = "auto"


def _domain_payload(arguments):
    return arguments.model_dump(mode="python", exclude={"wait_seconds", "idempotency_key"}, exclude_none=True)


def _owned_inputs(session, identity, ids):
    if ids:
        require(identity, "artifacts")
    for artifact_id in ids:
        library_artifact(session, identity, artifact_id)


def _image_model(session, reference, mode):
    from app.image_models import LEGACY, frozen_model
    from app.model_selection import model_aliases, named_definition_ids

    if reference not in LEGACY:
        try:
            return {"model_id": UUID(reference)}
        except ValueError:
            matches = named_definition_ids(session, "image", reference)
        aliases = model_aliases(LEGACY, reference)
        if len(matches) + len(aliases) != 1:
            raise HTTPException(422, "Supply an installed image model ID or its exact unique name")
        if matches:
            return {"model_id": matches[0]}
        [reference] = aliases
    selected, _ = frozen_model(session, reference, mode)
    return {"backend": selected["backend"]}


def image_job(mode):
    from app.images import create_image_run

    def create(session, identity, args):
        payload = _domain_payload(args)
        model = payload.pop("model", None)
        if model:
            payload.update(_image_model(session, model, mode))
        if mode == "img2img":
            payload.update(edit_prompt=payload.pop("instruction"), verify_changes=True)
        if mode == "upscale":
            payload["input_artifact_ids"] = [payload.pop("artifact_id")]
        _owned_inputs(session, identity, payload.get("input_artifact_ids", []))
        return create_image_run(session, ImageRequest(mode=mode, **payload))

    return create


def video_job(session, identity, args):
    from app.media_jobs import LongVideoRequest, publish_video
    from app.video import create_video_run
    from app.video_models import profile_for

    _owned_inputs(session, identity, [args.image_artifact_id] if args.image_artifact_id else [])
    payload = _domain_payload(args)
    payload.pop("duration_seconds", None)
    observed = profile_for(session, args.model_id, requested_geometry=(args.width, args.height))
    if not observed["available"]:
        raise HTTPException(409, "Local video is unavailable. Inspect Video setup in AI Station")
    if args.duration_seconds is None:
        return create_video_run(session, VideoRequest.model_validate(payload), observed_profile=observed)
    payload.pop("frames", None)
    body = LongVideoRequest(client_request_id=uuid4(), duration_seconds=args.duration_seconds, **payload)
    result = publish_video(session, body, observed_profile=observed)
    task = session.get(Task, result["task_id"])
    return session.get(Run, task.metadata_json["media_plan"]["compose_run_id"])


def avatar_job(session, identity, args):
    from app.avatars import create_avatar_run
    from app.media_jobs import FullAvatarRequest, publish_avatar

    _owned_inputs(session, identity, [args.image_artifact_id, args.audio_artifact_id])
    payload = _domain_payload(args)
    if args.generation_profile is None:
        return create_avatar_run(session, AvatarRequest.model_validate(payload))
    payload.pop("frames", None)
    job = publish_avatar(session, FullAvatarRequest(client_request_id=uuid4(), **payload))
    return session.get(Run, job["whole_run_id"] or job["stage_run_ids"][-1])


def speech_job(session, identity, args):
    from app.audio import create_audio_run

    _owned_inputs(session, identity, [args.reference_artifact_id] if args.reference_artifact_id else [])
    payload = _domain_payload(args)
    payload["reference_artifact_id"] = args.reference_artifact_id
    return create_audio_run(session, SpeechRequest.model_validate(payload))


def effects_job(session, identity, args):
    from app.effects import create_effects_run

    _owned_inputs(session, identity, [args.video_artifact_id])
    return create_effects_run(session, EffectsRequest.model_validate(_domain_payload(args)))


def transcription_job(session, identity, args):
    from app.transcription import create_transcription_run

    _owned_inputs(session, identity, [args.audio_artifact_id])
    return create_transcription_run(session, TranscriptionRequest.model_validate(_domain_payload(args)))


def music_job(session, identity, args):
    from app.music import MusicRequest, create_music_run

    return create_music_run(session, MusicRequest(client_request_id=uuid4(), **_domain_payload(args)))


def specialist_submission(name, create):
    def submit(session, control, identity, args):
        receipt, key, fingerprint = reservation(control, identity, name, args)
        if receipt is None:
            run = create(session, identity, args)
            session.flush()
            receipt = record_operation(
                control, identity, name, key, fingerprint, run.id, run.task_id, run.conversation_id
            )
        return receipt

    return submit
