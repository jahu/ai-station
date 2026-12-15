"""Owned offline entry for fixed, source-bound whole-recording avatar recipes."""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path

from ai_station_runner.sonic_contract import (
    FAST_PROFILE,
    FLASH_PROFILE,
    FLASH_RAM_MIB,
    Q4_PROFILE,
    Q4_RAM_MIB,
    STEPS,
    WAN_PROFILES,
    checked_media,
    checked_request,
    digest,
    inspect_inputs,
    installation_observation,
)
from ai_station_runner.whole_avatar_timing import WholeAvatarTiming


def qualification_scope(run_id, profile=None):
    from ai_station_runner.memory_scope import require_scope

    if os.environ.get("AI_STATION_REAL_GPU_TESTS") != "1":
        raise ValueError("Whole-recording qualification requires an explicit real-GPU opt-in")
    return require_scope(
        run_id, FLASH_RAM_MIB if profile == FLASH_PROFILE else Q4_RAM_MIB if profile == Q4_PROFILE else 18432
    )


def deny_network(*args, **kwargs):
    raise RuntimeError("The fixed whole-recording avatar model runs offline")


def verify_movie(path, observation, *, fps=25):
    import av

    count, previous = 0, None
    with av.open(str(path)) as movie:
        if len(movie.streams.video) != 1 or len(movie.streams.audio) != 1:
            raise ValueError("Avatar must contain one complete video and speech stream")
        video, audio = movie.streams.video[0], movie.streams.audio[0]
        if (
            video.width != observation["width"]
            or video.height != observation["height"]
            or video.average_rate != fps
            or audio.codec_context.channels != observation["channels"]
            or audio.duration is None
            or abs(
                float(audio.duration * audio.time_base) - observation["samples"] / observation["sample_rate"]
            )
            > 1024 / observation["sample_rate"] + 0.005
        ):
            raise ValueError("Avatar output geometry or complete speech changed")
        for frame in movie.decode(video=0):
            if (
                frame.width != video.width
                or frame.height != video.height
                or frame.pts is None
                or frame.pts * frame.time_base != Fraction(count, fps)
                or (previous is not None and frame.pts <= previous)
            ):
                raise ValueError("Avatar has missing, repeated or invalid presentation timestamps")
            previous = frame.pts
            count += 1
            if count > observation["target_frames"]:
                raise ValueError("Avatar contains unexpected frames")
    if count != observation["target_frames"]:
        raise ValueError("Avatar dropped part of the complete recording")
    decoded, rate = 0, None
    with av.open(str(path)) as movie:
        for frame in movie.decode(audio=0):
            if rate is not None and frame.sample_rate != rate:
                raise ValueError("Avatar speech sample rate changed during decoding")
            rate = frame.sample_rate
            decoded += frame.samples
            if decoded > observation["samples"] * rate / observation["sample_rate"] + 1026:
                raise ValueError("Avatar duplicated canonical speech")
    if rate is None or abs(decoded - observation["samples"] * rate / observation["sample_rate"]) > 1026:
        raise ValueError("Avatar dropped canonical speech during decoding")


def run(options):
    if options.request.stat().st_size > 65536:
        raise ValueError("Oversized internal avatar request")
    request = checked_request(json.loads(options.request.read_text()))
    qualification_scope(request["run_id"], request["recipe"]["id"])
    root, runtime, models = (
        options.data_root.resolve(),
        options.runtime_dir.resolve(),
        options.model_dir.resolve(),
    )
    profile = request["recipe"]["id"]
    quality = profile in WAN_PROFILES
    flash = profile == FLASH_PROFILE
    if flash:
        from ai_station_runner.flashhead_environment import installation as flash_installation

        install, detector, _ = flash_installation(root, runtime, request["recipe"], verify=True)
        if Path(sys.prefix).resolve() != install / "env" or models != install / "models":
            raise ValueError("Use the configured FlashHead environment")
        remaining = request["deadline_at"] - time.time()
        if remaining <= 0:
            raise TimeoutError("The avatar execution deadline expired")
        signal.setitimer(signal.ITIMER_REAL, min(3600, remaining))
    elif quality:
        from ai_station_runner.wan_avatar_environment import installation

        selected, weights = installation(root, request["recipe"], verify=True)
        if (
            Path(sys.base_prefix).resolve() != selected["environment"] / "python"
            or runtime != selected["comfy_dir"]
            or models != selected["environment"] / "models"
        ):
            raise ValueError("Wan requires its frozen managed environment")
        remaining = request["deadline_at"] - time.time()
        if remaining <= 0:
            raise TimeoutError("The avatar execution deadline expired")
        signal.setitimer(signal.ITIMER_REAL, min(28800, remaining))
    elif request["recipe"].get("environment_id"):
        from ai_station_runner.avatar_environment import resolve_id

        selected = resolve_id(root, request["recipe"]["environment_id"])
        if (
            Path(sys.base_prefix).resolve() != selected["environment"] / "python"
            or runtime != selected["sonic_dir"]
            or models != selected["sonic_models"]
        ):
            raise ValueError("Avatars must execute their exact frozen environment")
        remaining = request["deadline_at"] - time.time()
        if remaining <= 0:
            raise TimeoutError("The avatar execution deadline expired")
        signal.setitimer(signal.ITIMER_REAL, min(14400, remaining))
    if (
        not quality
        and not flash
        and installation_observation(runtime, models) != request["recipe"]["observation"]
    ):
        raise ValueError("Sonic implementation or model observation changed")
    observed = inspect_inputs(root, request["portrait"], request["audio"], profile=profile)
    if observed != request["observed_input"]:
        raise ValueError("Frozen portrait geometry or canonical PCM changed")
    from ai_station_runner.security import resolve_child

    run_id = request["run_id"]
    work = resolve_child(root, f"runs/{run_id}/whole-avatar")
    output = resolve_child(root, f"artifacts/{run_id[:2]}/{run_id[2:4]}/{run_id}.mp4")
    if (
        work != root / f"runs/{run_id}/whole-avatar"
        or output != root / f"artifacts/{run_id[:2]}/{run_id[2:4]}/{run_id}.mp4"
        or work.exists()
        or output.exists()
        or output.with_suffix(".json").exists()
    ):
        raise ValueError("Inspect existing or changed whole-recording work before retrying")
    work.mkdir(parents=True, mode=0o700)
    output.parent.mkdir(parents=True, exist_ok=True)
    portrait, audio = checked_media(root, request["portrait"]), checked_media(root, request["audio"])
    os.environ.update(
        USE_TF="0", USE_FLAX="0", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1"
    )
    socket.socket.connect, socket.create_connection = deny_network, deny_network
    from ai_station_runner.sonic_progress import Progress

    silent, partial = work / "silent.mp4", work / "complete.mp4"
    if flash:
        # The verified SDK opens its pinned inference YAML relative to the SDK root.
        os.chdir(runtime / "sdk")
        sys.path.insert(0, str(runtime / "sdk"))
        from ai_station_runner.flashhead_movie import render as render_flashhead

        progress = Progress(work, run_id, request["recipe"], observed["base_frames"])
        render_flashhead(detector, models, work, portrait, audio, request, progress)
    elif quality:
        from ai_station_runner.wan_avatar_movie import render

        progress = Progress(work, run_id, request["recipe"], observed["base_frames"])
        render(selected, weights, work, portrait, audio, request, progress)
    else:
        from PIL import Image, ImageOps

        canvas = work / "portrait-canvas.png"
        with Image.open(portrait) as image:
            ImageOps.pad(
                ImageOps.exif_transpose(image).convert("RGB"),
                (observed["width"], observed["height"]),
                method=Image.Resampling.LANCZOS,
                color="black",
            ).save(canvas)
        sys.path.insert(0, str(runtime))
        from ai_station_runner.sonic_frames import encode_recording
        from ai_station_runner.sonic_inference import generate, load_interpolator

        timing = WholeAvatarTiming(observed["samples"], observed["sample_rate"])
        progress = Progress(work, run_id, request["recipe"], timing.base_frames)
        frames = generate(
            runtime,
            models,
            canvas,
            audio,
            timing,
            observed["width"],
            observed["height"],
            request["seed"],
            request["device_count"],
            progress=progress,
            steps=STEPS[request["recipe"]["id"]],
            **({"checkpoint": request["checkpoint"], "data_root": root} if "checkpoint" in request else {}),
        )
        progress.finishing()
        print("avatar.finishing: interpolating the complete recording", flush=True)
        import torch

        with torch.no_grad():
            encode_recording(
                frames,
                timing,
                load_interpolator(models, on_gpu=request["recipe"]["id"] == FAST_PROFILE),
                silent,
                observed["width"],
                observed["height"],
            )
        del frames
    # Full canonical speech; neither -shortest nor a trimming duration may hide
    # missing frames or remove the last phoneme of a non-integral recording.
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(silent),
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(partial),
        ],
        check=True,
        timeout=120,
    )
    verify_movie(partial, observed, fps=16 if quality else 25)
    checked_media(root, request["portrait"])
    checked_media(root, request["audio"])
    if flash:
        flash_installation(root, runtime, request["recipe"], verify=True)
    elif quality:
        installation(root, request["recipe"], verify=True)
    elif installation_observation(runtime, models) != request["recipe"]["observation"]:
        raise ValueError("Sonic implementation or model observation changed during generation")
    if time.time() >= request["deadline_at"]:
        raise ValueError("Whole-recording deadline expired before publication")
    report = {
        "version": request["version"],
        "verified": True,
        "run_id": run_id,
        "backend": "flashhead_lite" if flash else "wan_s2v" if quality else "sonic",
        "recipe": request["recipe"],
        "observed_input": observed,
        "input_sha256": {key: request[key]["sha256"] for key in ("portrait", "audio")},
        "video_sha256": digest(partial),
        **({"checkpoint": request["checkpoint"]} if "checkpoint" in request else {}),
    }
    # Recheck canonical output boundaries immediately before atomic publication.
    if output != resolve_child(root, output.relative_to(root).as_posix()) or output.exists():
        raise ValueError("Avatar output boundary changed before publication")
    partial.chmod(0o600)
    from ai_station_runner.security import resolve_child

    report_path = output.with_suffix(".json")
    if report_path != resolve_child(root, report_path.relative_to(root).as_posix()) or report_path.exists():
        raise ValueError("Avatar verification boundary changed before publication")
    report_work = work / "verified.json"
    report_work.write_text(json.dumps(report, sort_keys=True))
    report_work.chmod(0o600)
    report_work.replace(report_path)
    partial.replace(output)
    print("avatar.completed: verified complete recording", flush=True)
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
