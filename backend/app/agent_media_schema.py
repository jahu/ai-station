"""Reviewed media settings for persistent agents; not an execution entry point."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_serializer, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.audio_schema import SpeechRequest
from app.avatar_schema import FullAvatarSettings
from app.effects_schema import EffectsRequest
from app.image_schema import ImageRequest
from app.music_schema import MusicOptions, MusicSettings
from app.video_schema import LongVideoSettings


class AgentImageScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["image"]
    request: ImageRequest
    description_source: Literal["fixed", "goal"] = "fixed"
    vary_scenes: StrictBool = False

    @model_serializer(mode="wrap")
    def preserve_legacy_scope(self, handler):
        values = handler(self)
        if not self.vary_scenes:
            values.pop("vary_scenes", None)
        return values

    @model_validator(mode="after")
    def supported_output(self):
        if self.request.video_prompt:
            raise ValueError("Image agents cannot select an unimplemented video output scope")
        if self.description_source == "goal" and self.request.mode == "upscale":
            raise ValueError("Upscale uses its reviewed source image without a generated description")
        if self.vary_scenes and (
            self.description_source != "goal"
            or self.request.mode != "recompose"
            or self.request.prompt_style != "instruction"
        ):
            raise ValueError("New variations require goal-based Edit with instruction-only prompts")
        return self


class AgentMusicRequest(MusicOptions):
    # Receipts and child identity belong to the workflow publisher, not a draft
    # or model. Reuse the existing settings validator without accepting its UUID.
    caption: str = Field(min_length=1, max_length=512)


class AgentMusicScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["music"]
    request: AgentMusicRequest
    description_source: Literal["fixed", "goal"] = "fixed"
    lyrics_source: Literal["fixed", "goal"] = "fixed"

    @model_validator(mode="after")
    def reviewed_lyrics_mode(self):
        if self.lyrics_source == "goal":
            if self.description_source != "goal" or self.request.instrumental:
                raise ValueError("Generated lyrics require vocal music and a goal-based description")
        else:
            MusicSettings.model_validate(self.request.model_dump(exclude={"caption"}))
        return self


class AgentSpeechRequest(SpeechRequest):
    # A disabled natural draft has no authority to invent a Library reference.
    # The operator chooses it before activation or execution.
    reference_artifact_id: UUID | None = None


class AgentSpeechScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["speech"]
    request: AgentSpeechRequest
    description_source: Literal["fixed", "goal"] = "fixed"


class AgentVideoRequest(LongVideoSettings):
    # Workspace/Studio footage has a separate larger ceiling. Preserve the
    # reviewed agent scope advertised by its editor and proposal instructions.
    duration_seconds: StrictInt = Field(default=15, ge=1, le=60)
    # Long settings reject explicitly supplied frames; omit the inherited default
    # from frozen snapshots so its round-trip preserves that public contract.
    # It is not a proposal input: advertising it makes models copy an invalid
    # short-clip default into a duration-based film, even during correction.
    # Keep the inherited explicit-input rejection and snapshot compatibility.
    frames: SkipJsonSchema[int] = Field(default=49, exclude=True)


class AgentVideoScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["video"]
    request: AgentVideoRequest
    description_source: Literal["fixed", "goal"] = "fixed"


class AgentAvatarRequest(FullAvatarSettings):
    image_artifact_id: UUID | None = None
    audio_artifact_id: UUID | None = None


class AgentAvatarScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["avatar"]
    request: AgentAvatarRequest
    description_source: Literal["fixed", "goal"] = "fixed"

    @model_validator(mode="after")
    def whole_recorded_scope(self):
        if (
            self.request.generation_profile
            and self.request.speech_text is None
            and self.description_source == "goal"
        ):
            raise ValueError("Use fixed whole-recording mode or generate new spoken words from the goal")
        return self


class AgentEffectsRequest(EffectsRequest):
    # Disabled drafts have no authority to invent a film reference.
    video_artifact_id: UUID | None = None


class AgentEffectsScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["effects"]
    request: AgentEffectsRequest
    description_source: Literal["fixed", "goal"] = "fixed"


AgentMediaScope = Annotated[
    AgentImageScope
    | AgentMusicScope
    | AgentSpeechScope
    | AgentVideoScope
    | AgentAvatarScope
    | AgentEffectsScope,
    Field(discriminator="kind"),
]


def input_artifact_ids(scope: AgentMediaScope) -> tuple[UUID, ...]:
    request = scope.request
    match scope.kind:
        case "image":
            return tuple(request.input_artifact_ids)
        case "video":
            sources = (request.image_artifact_id,)
        case "speech":
            sources = (request.reference_artifact_id,)
        case "avatar":
            sources = (request.image_artifact_id, request.audio_artifact_id)
        case "effects":
            sources = (request.video_artifact_id,)
        case "music":
            return ()
    return tuple(source for source in sources if source is not None)


def fixed_media_only(definition):
    return (
        definition.tools == ["create_media"]
        and definition.media is not None
        and definition.media.description_source == "fixed"
    )


def writes_lyrics(scope):
    return scope.kind == "music" and scope.lyrics_source == "goal"
