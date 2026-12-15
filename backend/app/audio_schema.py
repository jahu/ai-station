"""Pure speech request settings shared by HTTP and persistent agents."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

MAX_REFERENCE_TEXT = 1200


class SpeechDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exaggeration: float = Field(default=0.8, ge=0, le=1.5, strict=True, allow_inf_nan=False)
    cfg_weight: float = Field(default=0.4, ge=0, le=1, strict=True, allow_inf_nan=False)
    temperature: float = Field(default=0.6, ge=0.05, le=1.2, strict=True, allow_inf_nan=False)


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=MAX_REFERENCE_TEXT)
    level_volume: bool = Field(default=True, strict=True)
    language: Literal["pl", "en"] | None = Field(
        default=None, description="Explicit Chatterbox language; Fish follows the supplied text."
    )
    model_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    reference_artifact_id: UUID | None
    voice_source: Literal["reference", "model"] = "reference"
    gpu: str = Field(default="auto", pattern=r"^(auto|[0-9]{1,12})$")
    delivery: SpeechDelivery | None = None
    engine: Literal["fish_s2_pro"] | None = Field(
        default=None,
        description="Choose Fish for expressive speech directions; omit for the Chatterbox voice.",
    )
    direction: (
        Literal[
            "natural", "whisper", "happy", "sad", "afraid", "angry", "calm", "excited", "breathy", "sighing"
        ]
        | None
    ) = None
    pace: Literal["natural", "slow", "fast"] | None = None

    @model_validator(mode="after")
    def supported_delivery(self):
        if len(self.text) > 1000 and not (self.engine == "fish_s2_pro" and self.voice_source == "reference"):
            raise ValueError("Only Fish with a voice reference supports over 1000 characters")
        if self.engine is not None and self.language is not None:
            raise ValueError("Fish follows the text language; omit the Chatterbox language setting")
        if self.model_id is not None and self.engine is not None:
            raise ValueError("An installed Chatterbox model cannot be used with the Fish engine")
        if self.voice_source == "model" and (
            self.engine != "fish_s2_pro" or self.reference_artifact_id is not None
        ):
            raise ValueError("Generated voice requires Fish and cannot ignore a voice recording")
        if self.engine is None and (self.direction is not None or self.pace is not None):
            raise ValueError("Choose expressive speech for direction or pacing")
        if self.engine is not None and self.delivery is not None:
            raise ValueError("Chatterbox controls cannot be used with Fish")
        return self

    @model_serializer(mode="wrap")
    def preserve_legacy_identity(self, handler):
        values = handler(self)
        if self.level_volume:
            values.pop("level_volume", None)
        if self.voice_source == "reference":
            values.pop("voice_source", None)
        if self.delivery is None:
            values.pop("delivery", None)
        if self.language in {None, "pl"}:
            values.pop("language", None)
        for field in ("engine", "direction", "pace"):
            if values.get(field) is None:
                values.pop(field, None)
        return values
