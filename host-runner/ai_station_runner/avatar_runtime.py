"""Administrator-configured, offline speech companions for the managed Live portrait."""

import hashlib
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MANIFEST = "4af22424d630a73942cb1a9d14531ce80feba2d93d499839b582bdc6bcbec6e4"
TURBO_MANIFEST = "bdfa0c82040c157967a4ea4a7bf103b49340691c16a97fab86bbd1c7edd628df"
QUALIFIED = True  # Permission, cancellation, ownership and recovery contracts covered by Live tests.


def options(settings):
    return {
        "voice_python": settings.avatar_voice_python,
        "recognizer_python": settings.transcription_python,
        "root": settings.avatar_speech_models,
        "flashhead": settings.avatar_flashhead_root,
        "turbo": settings.avatar_turbo_root,
    }


def resolve(options, *, verify=False):
    if not options.get("flashhead"):
        if options.get("turbo"):
            raise ValueError("GPU transcription requires the two-GPU FlashHead profile")
        return speech(options, verify=verify)
    from ai_station_runner import flashhead_runtime
    from ai_station_runner.live_environment import fingerprint

    # Independent files can be verified in parallel. No model is started
    # until both checks have completed.
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(flashhead_runtime.resolve, options["flashhead"], verify=verify)
        result, identity = speech(options, verify=verify)
        result["flashhead"], observation = future.result()
    return result, fingerprint({"speech": identity, "flashhead": observation})


def speech(options, *, verify):
    from ai_station_runner.live_environment import fingerprint

    path = Path(__file__).with_name("recipes") / "avatar-voice-v1.json"
    manifest = path.read_bytes()
    if hashlib.sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("The live speech recipe changed")
    result = {}
    observation = {"manifest": MANIFEST}
    for key in ("voice_python", "recognizer_python"):
        binary = Path(options[key])
        if (
            not binary.is_absolute()
            or binary.parent.resolve(strict=True) != binary.parent
            or not binary.is_file()
            or not os.access(binary, os.X_OK)
        ):
            raise ValueError("Configure both offline speech interpreters")
        info = binary.stat()
        result[key] = binary
        observation[key] = [str(binary), str(binary.resolve()), info.st_size, info.st_mtime_ns]
    root = Path(options["root"])
    if not root.is_absolute() or root != root.resolve(strict=True) or not root.is_dir():
        raise ValueError("Configure a direct offline model directory")
    observation["root"] = str(root)
    components(root, manifest, observation, result, verify)
    if options.get("turbo"):
        extra = path.with_name("avatar-turbo-v1.json").read_bytes()
        if hashlib.sha256(extra).hexdigest() != TURBO_MANIFEST:
            raise ValueError("The live recognition recipe changed")
        directory = Path(options["turbo"])
        if not directory.is_absolute() or directory.resolve(strict=True) != directory:
            raise ValueError("Configure a direct GPU recognition directory")
        for folder in (directory, directory / "turbo", directory / "cublas"):
            if (
                not folder.is_dir()
                or folder.is_symlink()
                or folder.stat().st_uid != os.geteuid()
                or folder.stat().st_mode & 0o022
            ):
                raise ValueError("Use private recognition directories")
        if ":" in str(directory) or ";" in str(directory):
            raise ValueError("Use a single library directory")
        observation["recognizer"] = [TURBO_MANIFEST, str(directory)]
        components(directory, extra, observation, result, verify)
    return result, fingerprint(observation)


def microphone(options, *, verify=False):
    """Bind the expression encoder alone, without speech or transcription runtimes."""
    from ai_station_runner.live_environment import fingerprint

    root = Path(options["root"])
    if not root.is_absolute() or root != root.resolve(strict=True) or not root.is_dir():
        raise ValueError("Configure a direct offline model directory")
    manifest = (Path(__file__).with_name("recipes") / "avatar-voice-v1.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("The live expression recipe changed")
    result = {}
    observation = {"manifest": MANIFEST, "root": str(root)}
    components(
        root, json.dumps({"expressions": json.loads(manifest)["expressions"]}), observation, result, verify
    )
    return result, fingerprint(observation)


def components(root, manifest, observation, result, verify):
    for name, expected in json.loads(manifest).items():
        folder = root / name
        if folder.resolve(strict=True) != folder or set(p.name for p in folder.iterdir()) != set(expected):
            raise ValueError("Unexpected offline speech model components")
        result[name] = folder
        for filename, (size, digest) in expected.items():
            f = folder / filename
            info = f.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != size
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o222
            ):
                raise ValueError("Use direct read-only speech model files")
            observation[name + "/" + filename] = [
                info.st_dev,
                info.st_ino,
                info.st_mtime_ns,
                info.st_ctime_ns,
                size,
            ]
            if verify:
                fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if (
                        not os.path.samestat(info, os.fstat(fd))
                        or hashlib.file_digest(stream, "sha256").hexdigest() != digest
                    ):
                        raise ValueError("The verified speech model changed")
