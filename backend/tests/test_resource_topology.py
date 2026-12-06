from itertools import permutations

import pytest
from app.resource_topology import Accelerator, cuda_inventory, equal_shard_placement, verify_cuda_binding


@pytest.mark.parametrize("size", [0, 1, 2, 3, 4, 8, 16, 23])
def test_equal_shards_adapt_to_inventory_size(size):
    devices = tuple(Accelerator(f"GPU-{i:02}", i * 7, 8192, 4096) for i in range(size))
    placement = equal_shard_placement(
        devices, workload_mib=max(1, size) * 3896, overhead_mib=200, minimum_devices=max(1, size)
    )
    assert placement == (devices if devices else None)


def test_asymmetric_capacity_cannot_be_pooled():
    devices = (Accelerator("GPU-large", 9, 24576, 23800), Accelerator("GPU-small", 1, 8192, 8000))
    assert equal_shard_placement(devices, workload_mib=29000, overhead_mib=500) is None


def test_identical_policy_under_permutations_and_remapped_indices():
    devices = (
        Accelerator("GPU-idle", 13, 4096, 3900),
        Accelerator("GPU-fit", 7, 8192, 6900),
        Accelerator("GPU-large", 2, 16384, 15000),
        Accelerator("GPU-offline", 42, 16384, 15500, compatible=False),
    )
    for order in permutations(devices):
        placement = equal_shard_placement(order, workload_mib=6200, overhead_mib=400)
        assert tuple(device.identity for device in placement) == ("GPU-fit",)
        alternate = equal_shard_placement(
            order,
            workload_mib=6200,
            overhead_mib=400,
            busy=frozenset({7}),
            allowed=frozenset({"GPU-fit", "GPU-large", "GPU-offline"}),
        )
        assert tuple(device.identity for device in alternate) == ("GPU-large",)


def test_disjoint_groups_and_runtime_split_limit():
    devices = tuple(Accelerator(f"GPU-{i}", i * 3, 8192, 7900) for i in range(5))
    demand = {"workload_mib": 14400, "overhead_mib": 500}
    assert equal_shard_placement(devices, **demand, maximum_devices=1) is None
    first = equal_shard_placement(devices, **demand)
    second = equal_shard_placement(devices, **demand, busy=frozenset(d.index for d in first))
    assert len(first) == len(second) == 2
    assert set(first).isdisjoint(second)


def test_unknown_capacity_and_ambiguous_mappings_are_unusable():
    healthy = {"index": 4, "uuid": "GPU-known", "memory_total_mib": 8192, "memory_used_mib": 1024}
    inventory = {"gpus": [healthy, {"index": 7, "uuid": "GPU-unknown", "memory_total_mib": 8192}]}
    assert cuda_inventory(inventory) == (Accelerator("GPU-known", 4, 8192, 7168),)
    with pytest.raises(ValueError, match="ambiguous"):
        cuda_inventory({"gpus": [healthy, {**healthy, "index": 99}]})
    with pytest.raises(ValueError, match="ambiguous"):
        cuda_inventory({"gpus": [healthy, {**healthy, "uuid": "GPU-duplicate-index"}]})


def test_binding_rejects_reenumeration_and_device_loss():
    first = {"index": 2, "uuid": "GPU-A", "memory_total_mib": 8192, "memory_used_mib": 2048}
    second = {**first, "index": 7, "uuid": "GPU-B"}
    verify_cuda_binding([7, 2], ["GPU-B", "GPU-A"], {"gpus": [first, second]})
    with pytest.raises(ValueError, match="topology changed"):
        verify_cuda_binding([7, 2], ["GPU-B", "GPU-A"], {"gpus": [first]})
    with pytest.raises(ValueError, match="topology changed"):
        verify_cuda_binding(
            [7, 2], ["GPU-B", "GPU-A"], {"gpus": [{**first, "index": 7}, {**second, "index": 2}]}
        )


def test_existing_reservation_remaps_to_the_current_index_without_releasing_its_original_key():
    from app.db import control_session_factory
    from app.resources import active_locks, record_gpu_binding, reserve_gpu
    from app.runs import create_run, create_task

    original = {"gpus": [{"index": 3, "uuid": "GPU-first"}, {"index": 9, "uuid": "GPU-second"}]}
    changed = {"gpus": [{"index": 9, "uuid": "GPU-first"}, {"index": 3, "uuid": "GPU-second"}]}
    with control_session_factory()() as session:
        task = create_task(session, title="GPU resource fixture", prompt="", capability="test")
        run = create_run(
            session, task, run_type="test", capability="test", executor_type="test", requested_gpu="3"
        )
        assert reserve_gpu(session, run, [3, 9]) == "3"
        record_gpu_binding(run, original)
        session.commit()
        assert active_locks(session, original) == {"gpu:3"}
        assert active_locks(session, changed) == {"gpu:3", "gpu:9"}
        run.metadata_json = {"dispatch_attempted": True}
        record_gpu_binding(run, changed)
        assert run.allocated_resources["gpu_identity_by_index"] == {"3": "GPU-first"}


def test_pinned_runtime_limits_one_split_without_shrinking_the_inventory(session):
    from ai_station_runner.inference_contract import PINNED_LLAMA_CUDA_DEVICE_LIMIT
    from app.inference_admission import AdmissionError
    from app.inference_endpoints import ChatProfile
    from app.inference_runtime import placement

    limit = PINNED_LLAMA_CUDA_DEVICE_LIMIT
    devices = [
        {"index": i * 7, "uuid": f"GPU-{i:02}", "memory_total_mib": 8192, "memory_free_mib": 8192}
        for i in range(limit + 7)
    ]
    hardware = {"gpus": devices}
    assert len(cuda_inventory(hardware)) == limit + 7
    profile = ChatProfile(device_identities=tuple(item["uuid"] for item in devices))
    assert len(placement(session, hardware, profile, limit * 6100, endpoint_id="fixture")) == limit
    with pytest.raises(AdmissionError, match=f"up to {limit}"):
        placement(session, hardware, profile, (limit + 1) * 6100, endpoint_id="fixture")
