"""Memory-scoped file renderer. No microphone, capture socket or network inputs."""

import contextlib
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from ai_station_runner import live_environment
from ai_station_runner.environment_files import read_json
from ai_station_runner.live_contract import RAM_MIB, reference_snapshot
from ai_station_runner.live_ipc import CLOCK, read_sync, write_sync
from ai_station_runner.memory_scope import require_scope
from ai_station_runner.runtime_install import atomic_json
from ai_station_runner.security import resolve_child
from ai_station_runner.speech_environment import directory, offline_environment
from ai_station_runner.video_swap_contract import SwapRequest
from ai_station_runner.video_swap_face import SIZE


@contextlib.contextmanager
def snapshot(root, item, folder):
    path = resolve_child(root, item.relative_path)
    if path != root / item.relative_path or not item.relative_path.startswith("artifacts/"):
        raise ValueError("Source must be a direct video artifact")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_size != item.size_bytes
        ):
            raise ValueError("The source video changed")
        digest = hashlib.sha256()
        with tempfile.TemporaryFile(dir=folder) as copy:
            remaining = item.size_bytes
            while remaining:
                chunk = stream.read(min(1024**2, remaining))
                if not chunk:
                    raise ValueError("Truncated source video")
                digest.update(chunk)
                copy.write(chunk)
                remaining -= len(chunk)
            if stream.read(1) or digest.hexdigest() != item.sha256:
                raise ValueError("The source video changed")
            copy.seek(0)
            yield copy


@contextlib.contextmanager
def worker(body, root, folder, selected, kind):
    envdir = selected["environment"]
    ref = body.image if kind == "face" else body.voice
    fd = reference_snapshot(root, ref)
    try:
        request = {"parent_pid": os.getpid(), "reference_fd": fd, "reference_sha256": ref.sha256}
        env = {
            **offline_environment(envdir),
            "CUDA_VISIBLE_DEVICES": str(body.gpu),
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            "MODELSCOPE_OFFLINE": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NUMBA_CACHE_DIR": str(envdir / "cache/numba"),
            "OMP_NUM_THREADS": "2",
            "OPENCV_IO_MAX_IMAGE_PIXELS": "20000000",
        }
        if kind == "face":
            request.update(
                {k: str(selected[k]) for k in ("face_detector", "face_recognizer", "face_swapper")}
            )
            env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            argv = ["-m", "ai_station_runner.video_swap_face"]
        else:
            request.update(runtime_root=str(envdir), seed=body.seed)
            argv = [str(envdir / "integration/bridge.py")]
        path = folder / (kind + ".json")
        atomic_json(folder, path.name, request)
        with subprocess.Popen(
            [str(selected["python"]), "-B", *argv, str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            pass_fds=(fd,),
            env=env,
            cwd=envdir,
        ) as proc:
            try:
                ready = read_sync(proc.stdout)
                if not ready or ready[:1] != b"J" or json.loads(ready[1:]).get("ready") is not True:
                    raise ValueError("Check the selected portrait or voice sample and Live setup")
                yield proc
                proc.stdin.close()
                if proc.wait(timeout=20) != 0:
                    raise ValueError("Video Swap inference failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
    finally:
        os.close(fd)


def convert_voice(proc, samples):
    import numpy as np

    # Feed the exact Seed-VC block clock, flush lookahead and trim the delayed tail.
    block = 4410
    data = np.pad(np.clip(samples, -1, 1), (0, block + (-len(samples)) % block))
    output = np.empty_like(data)
    for n, start in enumerate(range(0, len(data), block)):
        header = CLOCK.pack(n, n * 200000)
        write_sync(proc.stdin, header + data[start : start + block].astype("<f4").tobytes())
        raw = read_sync(proc.stdout)
        if not raw or len(raw) != 1 + len(header) + block * 4 or not raw.startswith(b"A" + header):
            raise ValueError("Invalid voice conversion frame")
        output[start : start + block] = np.frombuffer(raw[-block * 4 :], dtype="<f4")
        info = read_sync(proc.stdout)
        if not info or info[:1] != b"J":
            raise ValueError("Missing voice observation")
    if not np.isfinite(output).all() or np.max(np.abs(output)) < 1e-4:
        raise ValueError("No converted speech. Choose a film with clear speech and a clean reference.")

    # Estimate the offset of the speech envelope over the first 30 seconds.
    def envelope(x):
        return np.linalg.norm(x[: len(x) // 220 * 220].reshape(-1, 220), axis=1)

    original = envelope(samples[: 22050 * 30])
    original -= original.mean()
    scores = np.correlate(envelope(output[: 22050 * 30 + block]), original, "valid")
    offset = int(np.argmax(scores)) * 220
    return output[offset : offset + len(samples)]


def swap(proc, frame, index):
    height, width = frame.shape[:2]
    proc.stdin.write(SIZE.pack(width, height))
    proc.stdin.write(frame)
    proc.stdin.flush()
    mark = proc.stdout.read(1)
    if mark == b"X":
        raise ValueError(
            f"Frame {index}: keep exactly one face clearly visible. Trim the clip and try again."
        )
    if mark != b"F":
        raise ValueError("Face worker failed")
    payload = proc.stdout.read(frame.nbytes)
    if len(payload) != frame.nbytes:
        raise ValueError("Face conversion did not return a complete frame")
    import numpy as np

    return np.frombuffer(payload, dtype=np.uint8).reshape(frame.shape)


def run(body, root, folder):
    from ai_station_runner.video_swap_render import render

    selected = live_environment.resolve_public(root, body.managed_runtime.model_dump())
    live_environment.model_paths(
        root, selected["environment"] / "models", live_environment.recipe(), verify_weights=True
    )
    identity = str(body.run_id)
    parent = directory(root, f"artifacts/{identity[:2]}/{identity[2:4]}")
    path = parent / (identity + ".mp4")
    with (
        snapshot(root, body.video, folder) as source,
        tempfile.NamedTemporaryFile(dir=parent, prefix=f".{identity}-") as output,
    ):

        def engine(kind):
            return worker(body, root, folder, selected, kind)

        render(source, output, engine, swap, convert_voice if body.voice else None)
        output.flush()
        os.fsync(output.fileno())
        # Publish only a closed, verified MP4. Never overwrite another artifact.
        os.link(output.name, path, follow_symlinks=False)


if __name__ == "__main__":

    def stop(signum, frame):
        # Unwind the worker and discard the unfinished temporary export on Stop.
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    os.umask(0o077)
    request = Path(sys.argv[1])
    saved = read_json(request)
    root = Path(saved["data_root"]).resolve(strict=True)
    body = SwapRequest.model_validate(saved["request"])
    folder = root / "runtime/video-swap" / str(body.run_id)
    if (
        request != folder / "request.json"
        or request.resolve() != request
        or saved["cancellation_requested"]
        or saved["request_hash"] != live_environment.fingerprint(saved["request"])
    ):
        raise ValueError("Video Swap request changed or was stopped")
    require_scope(str(body.run_id), RAM_MIB)
    run(body, root, folder)
