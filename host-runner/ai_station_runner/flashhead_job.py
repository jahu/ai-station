"""Audio-conditioned whole frames. Ephemeral input and output stay on private pipes."""

import contextlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ai_station_runner.avatar_voice import offline
from ai_station_runner.live_face_job import image
from ai_station_runner.live_ipc import bind_parent, memory_snapshot, read_sync, snapshot_bytes, write_sync

FRAMES = 24
PCM_FRAME = 1920
SIZE = 512


def portrait(body):
    """Check a single face. Preserve framing, cropping rectangular photos around the face."""
    import cv2

    frame = image(snapshot_bytes(body["reference_fd"], body["reference_sha256"]), reference=True)
    h, w = frame.shape[:2]
    source = body["face_detector"]
    if isinstance(source, bytes):
        import numpy as np

        detector = cv2.FaceDetectorYN.create(
            "onnx", np.frombuffer(source, np.uint8), np.empty(0, np.uint8), (w, h), 0.85, 0.3, 1000
        )
    else:
        detector = cv2.FaceDetectorYN.create(source, "", (w, h), 0.85, 0.3, 1000)
    _, found = detector.detect(frame)
    if found is None or len(found) != 1:
        raise ValueError("Choose a clear portrait showing one face")
    x, y, width, height = found[0, :4]
    side = min(h, w, round(3.2 * max(width, height)))
    left = max(0, min(w - side, round(x + width / 2 - side / 2)))
    top = max(0, min(h - side, round(y + height * 0.48 - side / 2)))
    return frame[top : top + side, left : left + side]


def snapshot(framed):
    import cv2

    ok, png = cv2.imencode(".png", framed)
    if not ok:
        raise ValueError("Cannot decode portrait")
    return memory_snapshot(png.tobytes())


class Animator:
    def __init__(self, body, encoders, *, seed=43, framed=None):
        self.seed = seed
        self.encoders = encoders
        import cv2
        import torch
        from flash_head.inference import get_pipeline

        from ai_station_runner.flashhead_graph import Flow

        cv2.setNumThreads(1)
        torch.set_num_threads(2)
        torch.manual_seed(seed)
        root = Path(body["weights"])
        fd = snapshot(portrait(body) if framed is None else framed)
        try:
            self.pipe = get_pipeline(
                world_size=1, ckpt_dir=str(root / "soul"), wav2vec_dir=str(root / "w2v"), model_type="lite"
            )
            self.pipe.prepare_params(
                cond_image_path_or_dir=f"/proc/self/fd/{fd}",
                target_size=(SIZE, SIZE),
                frame_num=33,
                motion_frames_num=9,
                sampling_steps=4,
                seed=seed,
                shift=5,
                color_correction_strength=1.0,
                use_face_crop=False,
            )
        finally:
            os.close(fd)
        self.predict = Flow(self.pipe)
        torch.cuda.empty_cache()
        self.pending = []
        self.reset()
        if encoders is not None:
            # Warm the speech path once. The first spoken command resets history.
            self.generate(bytes(PCM_FRAME * FRAMES))

    def reset(self):
        import numpy as np

        self.history = np.zeros(8 * 16000, dtype=np.float32)
        self.pipe.reset_person_name()
        self.pipe.generator.manual_seed(self.seed)

    def predict_frames(self, samples, count, *, fast=False):
        import torch
        from flash_head.inference import get_audio_embedding

        span = FRAMES * 640
        self.history[:-span] = self.history[span:]
        self.history[-span:] = samples
        audio = get_audio_embedding(self.pipe, self.history, 167, 200)
        pixels = self.predict(self.pipe, audio, fast=fast)[9 : 9 + count]
        if not torch.isfinite(pixels).all():
            raise ValueError("Invalid generated frame")

        return pixels.round().byte()

    def generate(self, pcm, *, fast=False):
        import cv2
        import numpy as np

        data = np.frombuffer(pcm.ljust(FRAMES * PCM_FRAME, b"\0"), "<i2").astype(np.float32) / 32768
        samples = np.interp(np.arange(FRAMES * 640) * 1.5, np.arange(len(data)), data)
        pixels = self.predict_frames(samples, len(pcm) // PCM_FRAME, fast=fast)

        def jpeg(bgr):
            ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 94])
            if not ok:
                raise ValueError("Portrait encoder failed")
            return encoded.tobytes()

        bgr = pixels.flip(-1).cpu().numpy()
        return list(self.encoders.map(jpeg, bgr))

    def frame(self, command):
        if command[:1] in (b"S", b"C", b"Q"):
            pcm = command[1:]
            if not pcm or len(pcm) % PCM_FRAME or len(pcm) > PCM_FRAME * FRAMES:
                raise ValueError("Invalid portrait speech window")
            if command[:1] == b"S":
                self.reset()
            self.pending = self.generate(pcm, fast=command[:1] == b"Q")
        elif command != b"N":
            raise ValueError("Unknown portrait command")
        if not self.pending:
            raise ValueError("Missing portrait frame")
        return self.pending.pop(0)


def main():
    request = json.loads(Path(sys.argv[1]).read_text())
    bind_parent(request["parent_pid"])
    target = sys.stdout.buffer
    sys.addaudithook(offline)
    with contextlib.redirect_stdout(sys.stderr), ThreadPoolExecutor(max_workers=4) as encoders:
        import torch

        from ai_station_runner.avatar_listening import prepare

        framed = portrait(request)
        # Finish and release LivePortrait before allocating the speech model.
        for jpeg in prepare(request, framed):
            write_sync(target, b"I" + jpeg)
        torch.cuda.empty_cache()
        animator = Animator(request, encoders, framed=framed)
        write_sync(target, b'J{"ready":true}')
        while (command := read_sync(sys.stdin.buffer)) is not None:
            write_sync(target, b"F" + animator.frame(command))


if __name__ == "__main__":
    main()
