"""Resolve a managed alias against the existing runtime and resource authorities."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from ai_station_runner.inference_contract import PINNED_LLAMA_CUDA_DEVICE_LIMIT
from fastapi import HTTPException
from sqlalchemy import select

from app import inference_admission as admission
from app import inference_credentials as credentials
from app import inference_endpoints, llama, model_selection
from app.data_access import DataScope, ScopedSession
from app.data_context import bind_data_scope
from app.db import control_session_factory, read_projection, utcnow
from app.inference_resources import reserved_devices
from app.llama_admission import verified_demand
from app.model_sources import source_of, verify_source
from app.models import InferenceRequest, ModelDefinition, ModelFile, ResourceLock, Run
from app.resource_topology import Accelerator, cuda_inventory, equal_shard_placement
from app.resources import active_locks
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.runtime_coordination import runtime_load_facts


@dataclass(frozen=True)
class LocalModel:
    definition_id: str
    file_id: str
    binding_id: str | None
    source: dict
    projector_id: str | None
    projector_source: dict | None
    cpu: llama.LoadModel | None


@dataclass(frozen=True)
class SelectedRuntime:
    id: str
    deadline: datetime
    context_size: int


@contextmanager
def _owner_session(control, owner_id):
    if owner_id is None:
        yield control
        return
    scope = DataScope(owner_id)
    with (
        bind_data_scope(scope),
        ScopedSession(
            bind=control.connection(),
            scope=scope,
            expire_on_commit=False,
            join_transaction_mode="rollback_only",
        ) as scoped,
    ):
        yield scoped
        scoped.flush()


def local_model(session, config):
    try:
        definition, material = inference_endpoints.model_source(session, config)
    except HTTPException as error:
        raise admission.AdmissionError(503, "model_unavailable", str(error.detail)) from None
    binding_id = model_selection.definition_id(definition)
    if isinstance(material, llama.LoadModel):
        file = session.get(ModelFile, str(material.model_file_id))
        return LocalModel(
            definition.id, file.id, binding_id, source_of(file, session, binding_id), None, None, material
        )
    file, projector = material
    image_source = (
        {"path": projector.host_path, "size_bytes": projector.size_bytes, "mtime": projector.mtime}
        if projector
        else None
    )
    return LocalModel(
        definition.id,
        file.id,
        binding_id,
        source_of(file, session, binding_id),
        projector.id if projector else None,
        image_source,
        None,
    )


def _compatible(session, instance, model, profile, endpoint_id):
    metadata = instance.metadata_json
    if not metadata.get("managed_inference"):
        return False
    if (
        metadata.get("cache_type") != profile.cache_type
        or metadata.get("context_size") != profile.context_size
        or metadata.get("projector_file_id") != model.projector_id
        or metadata.get("runtime_profile") != (model.cpu.runtime_profile if model.cpu else None)
    ):
        return False
    if model.cpu:
        if metadata.get("ram_mib") != model.cpu.ram_mib:
            return False
    else:
        identities = metadata.get("gpu_identities") or []
        if set(identities) & reserved_devices(session, except_endpoint_id=endpoint_id):
            return False
        if (
            not identities
            or profile.device_identities
            and not set(identities) <= set(profile.device_identities)
        ):
            return False
    try:
        observed = runtime_load_facts(session, instance)["source"]
    except ValueError:
        return False
    # SQLite's legacy scalar JSON projection can round mtime very slightly.
    time = observed.pop("mtime")
    source = {**model.source, "projector": model.projector_source}
    return (
        observed == {key: value for key, value in source.items() if key != "mtime"}
        and abs(time - model.source["mtime"]) <= 0.001
    )


def _current_runtimes(session, model):
    file = session.get(ModelFile, model.file_id)
    definition = session.get(ModelDefinition, model.definition_id)
    return [
        item
        for item in llama.instances(session)
        if model_selection.matches(item.metadata_json, file, definition)
    ]


def _runtime(session, row, identity, model, profile):
    live = []
    for instance in _current_runtimes(session, model):
        if instance.id == row.runtime_id and instance.status in {"failed", "unknown"}:
            raise admission.AdmissionError(
                503, "model_start_failed", "The owned model did not become ready. Inspect the runtime load."
            )
        if instance.status not in {"failed", "stopped"}:
            live.append(instance)
    compatible = next(
        (item for item in live if _compatible(session, item, model, profile, row.endpoint_id)), None
    )
    if compatible is None:
        return None, live
    row.runtime_id = compatible.id
    if compatible.status != "ready":
        return None, live
    if not (compatible.metadata_json.get("observation") or {}).get("n_ctx") == profile.context_size:
        raise admission.AdmissionError(
            503, "model_context_unverified", "The ready runtime did not verify the configured context"
        )
    if admission.claim(session, row, identity, instance=compatible):
        startup = session.get(Run, compatible.metadata_json.get("load_run_id"))
        if (
            startup is not None
            and startup.started_at is not None
            and startup.finished_at is not None
            and startup.finished_at >= row.created_at
        ):
            row.statistics = {
                **row.statistics,
                "load_seconds": round((startup.finished_at - startup.started_at).total_seconds(), 3),
            }
        return SelectedRuntime(compatible.id, row.expires_at, profile.context_size), live
    return None, live


def placement(session, hardware, profile, demand, *, endpoint_id):
    try:
        inventory = cuda_inventory(hardware)
    except ValueError as error:
        raise admission.AdmissionError(503, "device_topology_changed", str(error)) from None
    allowed = frozenset(profile.device_identities) if profile.device_identities else None
    if allowed and not allowed <= {device.identity for device in inventory if device.compatible}:
        raise admission.AdmissionError(
            409, "device_policy_unavailable", "A device selected by this endpoint is unavailable"
        )
    reserved = reserved_devices(session, except_endpoint_id=endpoint_id)
    inventory = tuple(device for device in inventory if device.identity not in reserved)
    usable = tuple(
        Accelerator(
            device.identity,
            device.index,
            device.total_mib,
            min(device.free_mib, device.total_mib * llama._VRAM_USABLE_FRACTION),
            device.compatible,
        )
        for device in inventory
    )
    options = {
        "workload_mib": demand,
        "overhead_mib": llama._CUDA_OVERHEAD_MIB_PER_GPU,
        "allowed": allowed,
        "maximum_devices": PINNED_LLAMA_CUDA_DEVICE_LIMIT,
    }
    busy = active_locks(session, hardware)
    selected = equal_shard_placement(
        usable,
        **options,
        busy=frozenset(device.index for device in usable if f"gpu:{device.index}" in busy),
    )
    if selected:
        return selected
    feasible = tuple(
        Accelerator(
            device.identity,
            device.index,
            device.total_mib,
            device.total_mib * llama._VRAM_USABLE_FRACTION,
            device.compatible,
        )
        for device in inventory
    )
    if not equal_shard_placement(feasible, **options):
        raise admission.AdmissionError(
            503,
            "insufficient_device_capacity",
            f"No group of up to {PINNED_LLAMA_CUDA_DEVICE_LIMIT} compatible CUDA devices fits this model and context",
        )
    # Only ordinary owned idle model loads can be reclaimed. Existing media
    # processes and unknown GPU use remain unavailable.
    locks = dict(
        session.execute(
            select(ResourceLock.resource_key, ResourceLock.run_id).where(
                ResourceLock.released_at.is_(None), ResourceLock.resource_key.in_(busy)
            )
        ).all()
    )
    reclaimable = {
        item.metadata_json.get("load_run_id")
        for item in llama.instances(session)
        if item.status == "ready" and not admission.runtime_inference_busy(session, item.id)
    }
    if not reclaimable:
        return None
    alternatives = tuple(
        possible if locks.get(f"gpu:{device.index}") in reclaimable else device
        for device, possible in zip(usable, feasible, strict=True)
    )
    return equal_shard_placement(
        alternatives,
        **options,
        busy=frozenset(
            device.index
            for device in alternatives
            if f"gpu:{device.index}" in busy and locks.get(f"gpu:{device.index}") not in reclaimable
        ),
    )


def _observe(model, request_id, runner, report=None):
    try:
        if report is None:
            report = runner.verify_model(
                {
                    "run_id": request_id,
                    **verify_source(model.source),
                    "check_context": True,
                    "permissions": ["filesystem_read", "manage_models"],
                }
            )
        hardware = runner.hardware()
    except (RunnerError, RunnerUnavailable):
        raise admission.AdmissionError(
            503, "runner_unavailable", "The Host Runner could not verify the model or hardware"
        ) from None
    if not report.get("present") or not report.get("matches_observation"):
        raise admission.AdmissionError(
            503, "model_changed", "The selected model changed. Scan or verify it again."
        )
    if (hardware.get("host") or {}).get("system") not in {None, "Linux"}:
        raise admission.AdmissionError(
            503, "runtime_profile_unavailable", "This host has no compatible managed inference profile"
        )
    return report, hardware


def advance(identity, row_id, token, *, accounts_active, expected_model, verified=None, runner=None):
    """Advance a queued ticket by one step, without holding SQLite over Runner I/O."""
    runner = runner or RunnerClient(timeout=10)
    with control_session_factory()() as session:
        read_projection(session)
        row = session.get(InferenceRequest, row_id)
        current = credentials.authenticate(session, token, accounts_active=accounts_active)
        endpoint = admission.check_waiting(session, row, current, now=utcnow())
        config = inference_endpoints.endpoint_config(endpoint)
        model = local_model(session, config)
        if model != expected_model:
            raise admission.AdmissionError(409, "model_changed", "The installed model changed while waiting")
        existing = _current_runtimes(session, model)
        live = [item for item in existing if item.status not in {"stopped", "failed"}]
        reuse = any(_compatible(session, item, model, config.profile, endpoint.id) for item in live)
    hardware = None
    if not reuse:
        verified, hardware = _observe(model, row_id, runner, verified)
    with control_session_factory()() as session:
        row = session.get(InferenceRequest, row_id)
        current = credentials.authenticate(session, token, accounts_active=accounts_active)
        endpoint = admission.check_waiting(session, row, current, now=utcnow())
        if current != identity:
            raise admission.AdmissionError(
                401, "invalid_api_key", "The inference credential changed while waiting"
            )
        config = inference_endpoints.endpoint_config(endpoint)
        if local_model(session, config) != model:
            raise admission.AdmissionError(409, "model_changed", "The installed model changed while waiting")
        chosen, live = _runtime(session, row, identity, model, config.profile)
        if chosen or any(_compatible(session, item, model, config.profile, endpoint.id) for item in live):
            session.commit()
            return chosen, verified
        if hardware is None:
            return None, verified
        if model.cpu:
            load = model.cpu.model_copy(update={"managed_inference": True})
        else:
            try:
                profile = config.profile
                size = model.source["size_bytes"] + (model.projector_source or {}).get("size_bytes", 0)
                demand = verified_demand(
                    size, profile.context_size, profile.cache_type, verified.get("context_profile")
                )
            except ValueError as error:
                raise admission.AdmissionError(503, "model_context_unavailable", str(error)) from None
            group = placement(session, hardware, profile, demand, endpoint_id=endpoint.id)
            if group is None:
                return None, verified  # Refresh occupancy on the next bounded poll.
            load = llama.LoadModel(
                model_file_id=model.file_id,
                model_definition_id=model.binding_id,
                context_size=profile.context_size,
                cache_type=profile.cache_type,
                projector_file_id=model.projector_id,
                gpus=[device.index for device in group],
                gpu_identities=[device.identity for device in group],
                managed_inference=True,
            )
        conflicts = [instance for instance in live if llama.shares_load_devices(load, instance)]
        instance_id = None
        with _owner_session(session, identity.owner_id) as scoped:
            if conflicts:
                for instance in conflicts:
                    if instance.status != "ready" or set(
                        instance.metadata_json.get("gpu_identities") or ()
                    ) & reserved_devices(session, except_endpoint_id=endpoint.id):
                        continue
                    target = scoped.get(type(instance), instance.id)
                    try:
                        llama.request_stop(scoped, target)
                    except HTTPException as error:
                        if error.status_code != 409:
                            raise
            else:
                policy = {
                    "endpoint_id": endpoint.id,
                    "priority": config.profile.priority,
                    "idle_timeout_seconds": config.profile.idle_timeout_seconds,
                    "residency": config.profile.residency,
                }
                queued = llama.enqueue_load(load, scoped, inference_policy=policy)
                scoped.flush()
                instance_id = queued.parameters["instance_id"]
        if instance_id is not None:
            row.runtime_id = instance_id
        session.commit()
    return None, verified
