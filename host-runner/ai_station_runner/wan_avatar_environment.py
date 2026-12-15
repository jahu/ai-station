"""Resolve a closed Wan S2V recipe against the prepared video engine and object store."""

import os
import stat
from pathlib import Path

from ai_station_runner import svi_environment
from ai_station_runner.sonic_contract import Q4_PROFILE, Q4_RAM_MIB, QUALITY_PROFILE, digest
from ai_station_runner.speech_environment import fingerprint, verified_object

COMPONENTS = {
    "wan_audio": {
        "size_bytes": 630997322,
        "sha256": "f0017a43ea57ef6b3d4866be607844bbd8cada6d30966f7d70044ed0d63d3f9e",
    },
    "wan_s2v": {
        "size_bytes": 16394832474,
        "sha256": "140e75af5534ac3d91e710d9df756f7032addd64b341ba2c1c70e3e6da9aa216",
    },
}
Q4_COMPONENTS = {
    "wan_audio": COMPONENTS["wan_audio"],
    "wan_q4": {
        "size_bytes": 9412520288,
        "sha256": "d6ec9491e65286ec72c5cd820898c52f55ad82993feaa3f7760a5608f0de8c48",
    },
}


def components(profile):
    return {QUALITY_PROFILE: COMPONENTS, Q4_PROFILE: Q4_COMPONENTS}[profile]


IMPLEMENTATION = (
    "wan_avatar_environment.py",
    "wan_avatar_inference.py",
    "wan_avatar_decode.py",
    "wan_avatar_light.py",
    "wan_avatar_movie.py",
    "sonic_entry.py",
    "sonic_contract.py",
    "sonic_jobs.py",
    "sonic_progress.py",
    "memory_scope.py",
    "security.py",
    "whole_avatar_timing.py",
    "svi_environment.py",
    "video_environment.py",
    "speech_environment.py",
    "environment_files.py",
)


def recipe(identity, profile=QUALITY_PROFILE):
    files = IMPLEMENTATION + (("wan_q4.py", "wan_q4_kernel.py") if profile == Q4_PROFILE else ())
    return {
        "id": profile,
        "environment_id": identity,
        "observation": fingerprint(
            {
                "id": profile,
                "components": components(profile),
                "environment": identity,
                "files": {name: digest(Path(__file__).with_name(name)) for name in files},
            }
        ),
    }


def installation(root, frozen, *, verify=False):
    root = Path(root).resolve(strict=True)
    identity = frozen["environment_id"]
    if frozen != recipe(identity, frozen["id"]):
        raise ValueError("The Wan avatar implementation changed")
    engine = svi_environment.recipe()
    selected = svi_environment.resolve_public(
        root,
        {
            "profile": svi_environment.PROFILE,
            "manifest_sha256": fingerprint(engine),
            "environment_id": identity,
        },
    )
    models = {k: selected[k] for k in ("wan_text_encoder", "wan_vae")}
    if verify:
        for item in engine["inputs"]:
            if item.get("role") in models:
                verified_object(root, item, lambda: None)
    for role, item in components(frozen["id"]).items():
        path = root / "models/store" / item["sha256"]
        info = path.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(info.st_mode)
            or path.resolve(strict=True) != path
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or info.st_mode & 0o222
            or info.st_size != item["size_bytes"]
        ):
            raise ValueError("Install the complete immutable Wan avatar bundle")
        models[role] = verified_object(root, item, lambda: None) if verify else path
    return selected, models


def signature(models):
    result = []
    for role, path in sorted(models.items()):
        info = path.stat()
        result.append(
            (role, str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        )
    return tuple(result)


def verify_installed(root, frozen, before):
    _, models = installation(root, frozen, verify=True)
    if signature(models) != before:
        raise ValueError("Wan model files changed during observation")
    return frozen["observation"]


def capabilities(generation=QUALITY_PROFILE):
    from ai_station_runner.config import get_settings
    from ai_station_runner.sonic_runtime import ObservationPending, verified_in_background
    from ai_station_runner.svi_video import capabilities as video_capabilities

    base = {
        "backend": "wan_s2v",
        "generation": "whole_recording",
        "fps": 16,
        "max_audio_seconds": 60,
        "max_side": 768,
        "max_pixels": 512 * 768,
        "ram_mib": Q4_RAM_MIB if generation == Q4_PROFILE else 18432,
        "gpu_counts": [1],
        "offline": True,
        "configuration_source": "managed",
    }
    profile = video_capabilities()
    if not profile.get("available"):
        return {
            **base,
            "available": False,
            "reason": "Prepare the SVI Pro video engine on a compatible GPU first.",
        }
    frozen = recipe(profile["managed_runtime"]["environment_id"], generation)
    try:
        root = get_settings().host_data_dir()
        _, models = installation(root, frozen)
        before = signature(models)
        verified_in_background(
            (generation, frozen["observation"], before), verify_installed, root, frozen, before
        )
    except ObservationPending as exc:
        return {**base, "available": False, "readiness": "checking", "reason": str(exc)}
    except (OSError, ValueError, KeyError):
        return {
            **base,
            "available": False,
            "reason": "Install or repair the Wan Q4_K weights in Avatars."
            if generation == Q4_PROFILE
            else "Install or repair the Wan 2.2 S2V avatar weights in Models.",
        }
    eligible = profile["eligible_gpu_indices"]
    return {
        **base,
        "available": True,
        "recipe": frozen,
        "readiness": "ready",
        "eligible_gpu_indices": eligible,
        "detected_gpu_count": len(eligible),
    }
