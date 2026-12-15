"""One continuous FlashHead Lite sequence encoded directly to H.264."""

import hashlib
import os
import subprocess
import sys
import time

from ai_station_runner.flashhead_job import FRAMES, SIZE, Animator
from ai_station_runner.live_ipc import memory_snapshot


def windows(samples, frames):
    """16 kHz at 25 fps. Only the conditioning window gets silence padding."""
    import numpy as np

    if not (frames - 1) * 640 - 1 <= len(samples) <= frames * 640 + 1:
        raise ValueError("Speech resampling changed the avatar timeline")
    for start in range(0, frames, FRAMES):
        chunk = samples[start * 640 : (start + FRAMES) * 640]
        block = np.zeros(FRAMES * 640, dtype=np.float32)
        block[: len(chunk)] = chunk
        yield block, min(FRAMES, frames - start)


def render(detector, models, work, portrait, audio, request, progress):
    import av
    import numpy as np

    from ai_station_runner.avatar_voice import offline

    sys.addaudithook(offline)
    pcm = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-f",
            "wav",
            "-i",
            str(audio),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-t",
            "60",
            "-f",
            "s16le",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=60,
    ).stdout
    samples = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    with os.fdopen(os.open(detector, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        detector_bytes = source.read(1024 * 1024)
    if hashlib.sha256(detector_bytes).hexdigest() != detector.name:
        raise ValueError("The Live detector changed before loading")
    fd = memory_snapshot(portrait.read_bytes())
    try:
        animator = Animator(
            dict(
                weights=str(models),
                reference_fd=fd,
                reference_sha256=request["portrait"]["sha256"],
                face_detector=detector_bytes,
            ),
            None,
            seed=request["seed"],
        )
    finally:
        os.close(fd)
    frames = request["observed_input"]["target_frames"]
    with av.open(str(work / "silent.mp4"), mode="w") as movie:
        stream = movie.add_stream("libx264", rate=25)
        stream.width = stream.height = SIZE
        stream.pix_fmt = "yuv420p"
        stream.thread_count = 4
        stream.options = {"crf": "16", "preset": "fast"}
        index = 0
        for block, count in windows(samples, frames):
            if time.time() >= request["deadline_at"]:
                raise TimeoutError("FlashHead render expired")
            pixels = animator.predict_frames(block, count).cpu().numpy()
            if pixels.shape != (count, SIZE, SIZE, 3):
                raise ValueError("FlashHead returned an incomplete window")
            for rgb in pixels:
                frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                frame.pts = index
                index += 1
                for packet in stream.encode(frame):
                    movie.mux(packet)
            progress.complete_window()
        for packet in stream.encode():
            movie.mux(packet)
    progress.finishing()
