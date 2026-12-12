"""Owned, atomic progress observations; never authorize final publication."""

import json

from ai_station_runner.sonic_contract import PROFILE, QUALITY_PROFILE, STEPS


class Progress:
    def __init__(self, work, run_id, recipe, base_frames):
        self.path = work / "progress.json"
        self.run_id, self.recipe = run_id, recipe
        self.windows_per_step = (base_frames + 24) // 25
        if recipe.get("id") == QUALITY_PROFILE:
            from ai_station_runner.wan_avatar_decode import MAX_POSITIONS, STRIDE

            span = MAX_POSITIONS * STRIDE
            self.windows_per_step = (base_frames + span - 1) // span
        self.total = self.windows_per_step * STEPS[recipe.get("id", PROFILE)]
        self.completed = 0
        self.write("preparing")

    def write(self, phase):
        value = {
            "version": 1,
            "run_id": self.run_id,
            "recipe": self.recipe,
            "phase": phase,
            "completed_windows": self.completed,
            "total_windows": self.total,
        }
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, sort_keys=True))
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def advance(self, pipeline, index, timestep, values):
        if self.completed >= self.total or index != self.completed // self.windows_per_step:
            raise ValueError("Sonic progress differs from its frozen global timeline")
        self.completed += 1
        self.write("animating")
        return values

    def step(self, index, x0, x, total):
        if (
            self.recipe["id"] != QUALITY_PROFILE
            or total != STEPS[QUALITY_PROFILE]
            or self.completed >= self.total
            or index != self.completed % total
        ):
            raise ValueError("Wan sampling differs from its frozen timeline")
        self.completed += 1
        self.write("animating")

    def finishing(self):
        if self.completed != self.total:
            raise ValueError("The avatar did not complete every global generation window")
        self.write("finishing")
