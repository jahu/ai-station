"""One fixed Live runtime, three frozen inputs, no host options."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from ai_station_runner.live_contract import PERMISSIONS, Reference, Runtime
from ai_station_runner.live_environment import PROFILE
from ai_station_runner.media_inputs import MediaInput

NAME = "video_swap"


class Film(MediaInput):
    size_bytes: StrictInt = Field(ge=12, le=512 * 1024**2)


class SwapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: UUID
    managed_runtime: Runtime
    video: Film
    image: Reference
    voice: Reference | None = None
    gpu: StrictInt = Field(ge=0)
    seed: StrictInt = Field(ge=0, lt=2**31)
    ram_mib: Literal[12288]
    permissions: list[Literal["filesystem_read", "workspace_write"]] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def check_media(self):
        if self.managed_runtime.profile != PROFILE or set(self.permissions) != PERMISSIONS:
            raise ValueError("Video Swap requires the fixed Live environment and media permissions")
        for item in (self.video, self.image, self.voice):
            if item and (
                not item.relative_path.startswith("artifacts/")
                or any(p in {"", ".", ".."} for p in item.relative_path.split("/"))
                or "\\" in item.relative_path
                or "\x00" in item.relative_path
            ):
                raise ValueError("Select direct owned artifacts")
        return self
