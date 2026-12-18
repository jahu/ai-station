"""Neural LivePortrait retargeting from a local speech signal. No camera input."""

import contextlib
import json
import math
import sys
from pathlib import Path

from ai_station_runner.avatar_lips import SHAPES, Expressions, Playback
from ai_station_runner.avatar_voice import offline
from ai_station_runner.live_face_job import image
from ai_station_runner.live_ipc import bind_parent, read_sync, snapshot_bytes, write_sync
from ai_station_runner.live_portrait_job import engine

POSES = 60


class Speaker:
    def __init__(self, body, *, framed=None):
        self.face = face = engine(body)
        if framed is None:
            face.set_reference(
                image(snapshot_bytes(body["reference_fd"], body["reference_sha256"]), reference=True)
            )
        else:
            face.set_reference(framed, framed=True)
        import yaml
        from src.modules.stitching_retargeting_network import StitchingRetargetingNetwork

        path = Path(body["portrait_sdk"]) / "src/config/models.yaml"
        config = yaml.safe_load(path.read_text())["model_params"]["stitching_retargeting_module_params"]
        state = face.torch.load(
            body["portrait_models"]["portrait_stitching_retargeting_module"],
            map_location="cpu",
            weights_only=True,
        )
        for key, source in (("lip", "retarget_mouth"), ("eye", "retarget_eye")):
            module = StitchingRetargetingNetwork(**config[key])
            module.load_state_dict(
                {k.removeprefix("module."): v for k, v in state[source].items()}, strict=True
            )
            face.networks[key] = module.eval().to(face.device)

    def pose(self, position, jaw, rounding):
        phase = 2 * math.pi * position / POSES
        blink = max(0.0, 1.0 - abs(position - 48) / 3)
        pitch = 0.72 * math.sin(phase * 2) + 0.92 * math.sin(phase * 3)
        yaw = 1.85 * math.sin(phase) - 0.48 * math.sin(phase * 3)
        roll = 0.75 * math.sin(phase)
        return self.render(pitch, yaw, roll, blink, jaw=jaw, rounding=rounding)

    def render(self, pitch, yaw, roll, blink, *, jaw=None, rounding=0, gaze=0):
        face = self.face
        torch = face.torch
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            ref = face.reference
            source = face.source_points
            flat = source.flatten(1)
            eyes = face.networks["eye"](
                torch.cat([flat, flat.new_tensor([[0.37, 0.37, 0.37 * (1.0 - blink)]])], dim=1)
            )
            rot = face.rotation(ref["pitch"] + pitch, ref["yaw"] + yaw, ref["roll"] + roll)
            points = ref["scale"] * (ref["kp"] @ rot + ref["exp"]) + ref["t"][:, None, :]
            if jaw is not None:
                lip = face.networks["lip"](torch.cat([flat, flat.new_tensor([[0.04, jaw]])], dim=1))
                points = points + lip.float().view(1, 21, 3)
            points = points + blink * eyes.float().view(1, 21, 3)
            # Shift the paired eye landmarks together in reference space.
            if gaze:
                points[:, [11, 15], 0] += gaze * ref["scale"].reshape(1)
            # In LivePortrait expression space, keypoint 14 controls the
            # corners and 19 the protrusion of the lips. Apply changes in
            # reference coordinates before stitching the whole face.
            scale = ref["scale"].reshape(1)
            points[:, 14, 1] += 0.012 * rounding * scale
            points[:, 19, 2] += 0.008 * rounding * scale
            delta = face.networks["stitch"](torch.cat([flat, points.flatten(1)], dim=1)).float()
            points += delta[:, :63].reshape(1, 21, 3)
            points[:, :, :2] += delta[:, 63:65].reshape(1, 1, 2)
            result = face.networks["warping_module"](face.features, kp_driving=points, kp_source=source)
            out = face.networks["spade_generator"](result["out"])
            if out.shape != (1, 3, 512, 512) or not torch.isfinite(out).all():
                raise ValueError("Invalid rendered portrait")
            rgb = (out[0].float().clamp(0, 1).permute(1, 2, 0) * 255).byte().cpu().numpy()
        ok, jpeg = face.cv.imencode(".jpg", rgb[:, :, ::-1], [face.cv.IMWRITE_JPEG_QUALITY, 93])
        if not ok:
            raise ValueError("Portrait encoder failed")
        return jpeg.tobytes()


def prepare(body):
    import torch

    speaker = Speaker(body)
    poses = [[speaker.pose(i, *shape) for shape in SHAPES] for i in range(POSES)]
    del speaker
    torch.cuda.empty_cache()
    return Playback(poses, Expressions(body["expressions"]))


def main():
    body = json.loads(Path(sys.argv[1]).read_text())
    bind_parent(body["parent_pid"])
    sys.addaudithook(offline)
    target = sys.stdout.buffer
    with contextlib.redirect_stdout(sys.stderr):
        portrait = prepare(body)
        write_sync(target, b'J{"ready":true}')
        while (raw := read_sync(sys.stdin.buffer)) is not None:
            write_sync(target, b"F" + portrait.next(raw))


if __name__ == "__main__":
    main()
