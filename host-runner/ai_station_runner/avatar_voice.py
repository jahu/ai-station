"""One private offline VoxCPM2 voice. Audio only crosses the bounded IPC pipe."""

import contextlib
import io
import json
import sys
from pathlib import Path

from ai_station_runner.live_ipc import bind_parent, read_sync, snapshot_bytes, write_sync


def render(model, cache, words):
    import numpy as np
    import torch

    torch.manual_seed(43)
    patches = model.generate_with_prompt_cache_streaming(
        target_text=words,
        prompt_cache=cache,
        inference_timesteps=4,
        max_len=310,
        cfg_value=2.0,
    )
    with contextlib.closing(patches):
        for result, _, _ in patches:
            pcm = result.numpy().reshape(-1)
            if not np.isfinite(pcm).all() or len(pcm) % 1920 or not 1920 <= len(pcm) <= 8 * 1920:
                raise ValueError("Invalid streaming audio patch")
            # Half-band low pass then decimate from 48 to 24 kHz.
            pcm = np.convolve(pcm, [-0.032, 0, 0.282, 0.5, 0.282, 0, -0.032], mode="same")[::2]
            yield b"A" + np.rint(np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def run(request, target):
    import soundfile as sf
    import torch
    from voxcpm import VoxCPM

    from ai_station_runner.avatar_graphs import capture_steps

    data = snapshot_bytes(request["reference_fd"], request["reference_sha256"])
    with sf.SoundFile(io.BytesIO(data)) as source:
        if (
            source.channels not in (1, 2)
            or not 8000 <= source.samplerate <= 96000
            or not 1 <= source.frames / source.samplerate <= 30
        ):
            raise ValueError("Use a voice sample of 1–30 seconds")
    model = VoxCPM.from_pretrained(
        request["weights"], load_denoiser=False, optimize=False, device="cuda"
    ).tts_model
    if model.sample_rate != 48000:
        raise ValueError("Unexpected speech model sample rate")
    torch.cuda.synchronize()
    with torch.cuda.stream(torch.cuda.Stream()), torch.inference_mode():
        cache = model.build_prompt_cache(reference_wav_path=io.BytesIO(data), trim_silence_vad=False)
        capture_steps(model)
        with contextlib.closing(render(model, cache, "One, two, three.")) as warmup:
            for i, _ in enumerate(warmup):
                if i >= 6:
                    break
        write_sync(target, b'J{"ready":true}')
        audio = None
        while (raw := read_sync(sys.stdin.buffer)) is not None:
            if raw[:1] == b"S" and audio is None and 1 < len(raw) <= 1401:
                audio = render(model, cache, raw[1:].decode("utf8"))
            elif raw == b"X":
                if audio is not None:
                    audio.close()
                    audio = None
                write_sync(target, b"E")
                continue
            elif raw != b"N" or audio is None:
                raise ValueError("Unexpected voice command")
            data = next(audio, None)
            if data is None:
                audio = None
            write_sync(target, data or b"E")


def offline(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        raise PermissionError("Live speech stays offline")


def main():
    request = json.loads(Path(sys.argv[1]).read_text())
    bind_parent(request["parent_pid"])
    target = sys.stdout.buffer
    sys.addaudithook(offline)
    with contextlib.redirect_stdout(sys.stderr):
        run(request, target)


if __name__ == "__main__":
    main()
