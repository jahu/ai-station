"""Stable device identities and placement for runtimes with equal shards.

Placement proposes a full device group. Existing ResourceLock transactions
arbitrate that group's reservation, and the typed Runner rechecks identity
before dispatch. A visibility index alone is never a placement policy.
"""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Accelerator:
    identity: str
    index: int
    total_mib: float
    free_mib: float
    compatible: bool = True


def cuda_inventory(hardware: dict) -> tuple[Accelerator, ...]:
    """Adapt the Runner's NVML observations. Missing memory is not capacity."""
    devices = []
    for row in hardware.get("gpus", ()):
        if not isinstance(row, dict):
            continue
        identity, index = row.get("uuid"), row.get("index")
        total, used = row.get("memory_total_mib"), row.get("memory_used_mib")
        free = row.get("memory_free_mib")
        if type(total) not in (int, float) or not isfinite(total) or total <= 0:
            continue
        if free is None and type(used) in (int, float):
            free = total - used
        if (
            not isinstance(identity, str)
            or not identity.startswith("GPU-")
            or type(index) is not int
            or index < 0
            or type(free) not in (int, float)
            or not 0 <= free <= total
        ):
            continue
        devices.append(Accelerator(identity, index, total, free, row.get("healthy") is not False))
    validate_inventory(devices)
    return tuple(devices)


def validate_inventory(devices):
    if len({device.identity for device in devices}) != len(devices) or len(
        {device.index for device in devices}
    ) != len(devices):
        raise ValueError("The Runner reported ambiguous accelerator identities")


def equal_shard_placement(
    inventory: tuple[Accelerator, ...],
    *,
    workload_mib: float,
    overhead_mib: float,
    allowed: frozenset[str] | None = None,
    busy: frozenset[int] = frozenset(),
    minimum_devices: int = 1,
    maximum_devices: int | None = None,
) -> tuple[Accelerator, ...] | None:
    """Choose the smallest feasible group for an adapter with equal shards.

    Each candidate must fit its own shard and per-device overhead. Smaller
    fitting devices are preferred to leave room for large independent jobs.
    Sorting once and scanning the counts avoids subset enumeration. Runtimes
    that cannot split pass maximum_devices=1.
    """
    validate_inventory(inventory)
    if (
        not isfinite(workload_mib)
        or workload_mib <= 0
        or not isfinite(overhead_mib)
        or overhead_mib < 0
        or minimum_devices < 1
        or maximum_devices is not None
        and maximum_devices < minimum_devices
    ):
        raise ValueError("Invalid resource demand or runtime device limits")
    candidates = sorted(
        (
            device
            for device in inventory
            if device.compatible
            and device.index not in busy
            and (allowed is None or device.identity in allowed)
        ),
        key=lambda device: (device.free_mib, device.identity),
    )
    upper = min(len(candidates), maximum_devices) if maximum_devices is not None else len(candidates)
    # As the group grows the individual shard becomes smaller, so the first
    # adequate device can only move to the left along the sorted inventory.
    first = len(candidates)
    for count in range(minimum_devices, upper + 1):
        need = workload_mib / count + overhead_mib
        while first and candidates[first - 1].free_mib >= need:
            first -= 1
        if len(candidates) - first >= count:
            return tuple(candidates[first : first + count])
    return None


def verify_cuda_binding(indexes: list[int], identities: list[str], hardware: dict) -> None:
    """Reject disappeared or remapped devices before acquiring indexed locks."""
    selected = {device.index: device.identity for device in cuda_inventory(hardware) if device.compatible}
    if not indexes or [selected.get(index) for index in indexes] != identities:
        raise ValueError("The selected GPU topology changed. Refresh the device policy and try again.")
