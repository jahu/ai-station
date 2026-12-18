"""Fixed movie adapter over the same Lite SDK and YuNet object used by Talk."""

from pathlib import Path

from ai_station_runner import flashhead_runtime, live_environment
from ai_station_runner.sonic_contract import FLASH_PROFILE, FLASH_RAM_MIB, digest
from ai_station_runner.speech_environment import fingerprint, verified_object

IMPLEMENTATION = (
    "flashhead_environment.py",
    "flashhead_runtime.py",
    "flashhead_job.py",
    "flashhead_graph.py",
    "flashhead_movie.py",
    "live_face_job.py",
    "live_ipc.py",
    "sonic_jobs.py",
    "sonic_entry.py",
    "sonic_contract.py",
    "whole_avatar_timing.py",
    "sonic_progress.py",
    "memory_scope.py",
    "avatar_voice.py",
    "live_environment.py",
    "speech_environment.py",
    "security.py",
)


def installation(root, location, recipe=None, *, verify=False):
    install, state = flashhead_runtime.resolve(location, verify=verify)
    source = next(item for item in live_environment.recipe()["inputs"] if item.get("role") == "face_detector")
    detector = verified_object(root, source, lambda: None)
    identity = fingerprint(state)
    observation = fingerprint(
        {
            "installation": identity,
            "detector": source["sha256"],
            "adapter": {name: digest(Path(__file__).with_name(name)) for name in IMPLEMENTATION},
        }
    )
    frozen = {"id": FLASH_PROFILE, "environment_id": identity, "observation": observation}
    if recipe is not None and frozen != recipe:
        raise ValueError("FlashHead movie installation changed")
    return install, detector, frozen


def eligible(hardware):
    from ai_station_runner.fish_prepare import compatible_devices

    return [
        int(g["index"]) for g in compatible_devices(hardware.get("gpus", [])) if g["memory_total_mib"] >= 8192
    ]


def capabilities():
    from ai_station_runner.config import get_settings
    from ai_station_runner.memory_scope import available
    from ai_station_runner.telemetry import collect

    settings = get_settings()
    base = dict(
        backend="flashhead_lite",
        configuration_source="configured",
        max_side=512,
        max_pixels=512 * 512,
        fps=25,
        ram_mib=FLASH_RAM_MIB,
        gpu_counts=[1],
        offline=True,
    )
    if not settings.avatar_flashhead_root:
        return {
            **base,
            "available": False,
            "readiness": "disabled",
            "reason": "Configure FlashHead Lite and Live face detection first",
        }
    try:
        root = settings.host_data_dir()
        _, _, recipe = installation(root, settings.avatar_flashhead_root)
        devices = eligible(collect(root))
        if not devices or not available():
            return {
                **base,
                "available": False,
                "readiness": "unavailable",
                "reason": "FlashHead requires one 8 GiB or larger BF16 CUDA GPU and a private memory scope",
            }
        return {
            **base,
            "available": True,
            "readiness": "ready",
            "recipe": recipe,
            "eligible_gpu_indices": devices,
            "detected_gpu_count": len(devices),
        }
    except (OSError, ValueError, RuntimeError):
        return {
            **base,
            "available": False,
            "readiness": "unavailable",
            "reason": "Check the FlashHead Lite installation and Live face detector",
        }
