"""Short database transactions arbitrate gateway requests with internal work.

A request remains active until verified upstream termination. Expiry is only
permission to reconcile, never evidence that a native runtime slot is free.
"""

from datetime import timedelta

from sqlalchemy import case, exists, func, or_, select, update
from sqlalchemy.orm import aliased

from app.db import utcnow
from app.inference_credentials import authorized_endpoints
from app.inference_endpoints import endpoint_config
from app.models import (
    InferenceEndpoint,
    InferenceRequest,
    IntegrationCredential,
    Run,
    RunDependency,
    RuntimeInstance,
    Setting,
)
from app.station_update_gate import dispatch_allowed

ACTIVE = ("active", "draining")
TERMINAL = ("succeeded", "failed", "canceled")
# These are service admission limits, independent of accelerator topology.
MAX_PENDING = 32
MAX_INTEGRATION_PENDING = 4
MAX_PER_MINUTE = 120
INTERACTIVE_AGING = timedelta(seconds=15)
FIRST_PARTY_ACTIVE = ("claimed", "preparing", "running", "cancel_requested")


class AdmissionError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def _count(session, *conditions):
    return session.scalar(select(func.count()).select_from(InferenceRequest).where(*conditions))


def pending(now):
    return or_(
        InferenceRequest.state.in_(ACTIVE),
        (InferenceRequest.state == "queued") & (InferenceRequest.expires_at > now),
    )


def admit(session, identity, alias, kind, *, now=None):
    """Authorize and charge a bounded queue entry before selecting hardware."""
    now = now or utcnow()
    endpoint = session.scalar(authorized_endpoints(identity).where(InferenceEndpoint.alias == alias))
    if endpoint is None:
        raise AdmissionError(404, "model_not_found", "This model alias is unavailable for the credential")
    profile = endpoint_config(endpoint)
    if profile.profile.kind != kind:
        raise AdmissionError(
            400, "unsupported_capability", "This model alias does not support the requested operation"
        )
    if not session.scalar(select(dispatch_allowed())):
        raise AdmissionError(503, "station_maintenance", "The station is preparing a desktop update")
    if (
        _count(session, pending(now)) >= MAX_PENDING
        or _count(session, pending(now), InferenceRequest.endpoint_id == endpoint.id)
        >= 1 + profile.queue.depth
        or _count(session, pending(now), InferenceRequest.credential_id == identity.id)
        >= MAX_INTEGRATION_PENDING
    ):
        raise AdmissionError(429, "queue_full", "The inference queue is full. Retry shortly.")
    if (
        _count(
            session,
            InferenceRequest.credential_id == identity.id,
            InferenceRequest.created_at > now - timedelta(minutes=1),
        )
        >= MAX_PER_MINUTE
    ):
        raise AdmissionError(
            429, "rate_limit_exceeded", "This credential reached its inference request rate limit"
        )
    row = InferenceRequest(
        credential_id=identity.id,
        credential_revision=identity.credential_revision,
        endpoint_id=endpoint.id,
        endpoint_revision=endpoint.revision,
        kind=kind,
        state="queued",
        created_at=now,
        expires_at=now + timedelta(seconds=profile.queue.wait_seconds),
    )
    session.add(row)
    session.flush()
    return row, profile


def check_waiting(session, row, identity, *, now):
    if row.state != "queued":
        raise AdmissionError(409, "request_inactive", "This request is no longer waiting")
    if row.expires_at <= now:
        raise AdmissionError(503, "queue_timeout", "Compatible resources did not become available in time")
    if (
        identity is None
        or identity.id != row.credential_id
        or identity.credential_revision != row.credential_revision
    ):
        raise AdmissionError(401, "invalid_api_key", "The inference credential changed while waiting")
    endpoint = session.scalar(authorized_endpoints(identity).where(InferenceEndpoint.id == row.endpoint_id))
    if endpoint is None or endpoint.revision != row.endpoint_revision:
        raise AdmissionError(
            409,
            "endpoint_changed",
            "The model alias configuration changed while waiting. Resubmit the request.",
        )
    if not session.scalar(select(dispatch_allowed())):
        raise AdmissionError(503, "station_maintenance", "The station is preparing a desktop update")
    return endpoint


def _active_for_runtime(runtime_id):
    return exists(
        select(InferenceRequest.id).where(
            InferenceRequest.runtime_id == runtime_id, InferenceRequest.state.in_(ACTIVE)
        )
    )


def runtime_inference_busy(session, instance_id):
    """Only physical occupancy, available to scoped runtime operations."""
    return session.connection().scalar(select(_active_for_runtime(instance_id)))


def live_waiter(now):
    return (
        InferenceRequest.state == "queued",
        InferenceRequest.expires_at > now,
        InferenceEndpoint.enabled.is_(True),
        InferenceEndpoint.archived_at.is_(None),
        InferenceRequest.endpoint_revision == InferenceEndpoint.revision,
        InferenceRequest.credential_revision == IntegrationCredential.updated_at,
        IntegrationCredential.revoked_at.is_(None),
        or_(IntegrationCredential.expires_at.is_(None), IntegrationCredential.expires_at > now),
    )


def free_quota_slot():
    busy = aliased(InferenceRequest)
    return ~exists(
        select(busy.id)
        .where(
            busy.state.in_(ACTIVE),
            or_(
                busy.credential_id == InferenceRequest.credential_id,
                busy.endpoint_id == InferenceRequest.endpoint_id,
            ),
        )
        .correlate(InferenceRequest)
    )


def internal_claim_allowed(now):
    """Keep the same slot and aging order for workers and the gateway."""
    runtime = Run.parameters["endpoint"].as_string() == RuntimeInstance.endpoint
    busy = exists(
        select(InferenceRequest.id)
        .join(RuntimeInstance, RuntimeInstance.id == InferenceRequest.runtime_id)
        .where(InferenceRequest.state.in_(ACTIVE), runtime)
        .correlate(Run)
    )
    from app.inference_endpoints import ENABLED_KEY

    gateway_enabled = exists(
        select(Setting.key).where(Setting.key == ENABLED_KEY, Setting.value["enabled"].as_boolean().is_(True))
    )
    older_waiter = exists(
        select(InferenceRequest.id)
        .join(RuntimeInstance, RuntimeInstance.id == InferenceRequest.runtime_id)
        .join(InferenceEndpoint, InferenceEndpoint.id == InferenceRequest.endpoint_id)
        .join(IntegrationCredential, IntegrationCredential.id == InferenceRequest.credential_id)
        .where(
            runtime,
            *live_waiter(now),
            free_quota_slot(),
            gateway_enabled,
            InferenceRequest.created_at <= now - INTERACTIVE_AGING,
            InferenceRequest.created_at < Run.queued_at,
        )
        .correlate(Run)
    )
    return ~busy & ~older_waiter


def older_internal_waiter(session, row, instance, now):
    from app.resources import resource_ready_condition
    from app.runtime_coordination import runtime_ready_condition
    from app.state import TERMINAL as RUN_TERMINAL

    prerequisite = aliased(Run)
    blocked = exists(
        select(RunDependency.run_id)
        .join(prerequisite, prerequisite.id == RunDependency.prerequisite_id)
        .where(RunDependency.run_id == Run.id, prerequisite.status.not_in(RUN_TERMINAL))
        .correlate(Run)
    )
    return (
        session.scalar(
            select(Run.id)
            .where(
                Run.parameters["endpoint"].as_string() == instance.endpoint,
                Run.status.in_(("queued", "waiting_for_tool")),
                Run.queued_at <= now - INTERACTIVE_AGING,
                Run.queued_at < row.created_at,
                ~blocked,
                resource_ready_condition(now),
                runtime_ready_condition(now),
            )
            .limit(1)
        )
        is not None
    )


def _first_waiting(session, row, instance, now):
    domain = InferenceRequest.endpoint_id == row.endpoint_id
    if instance is not None:
        domain = or_(domain, InferenceRequest.runtime_id == instance.id)
    priority = InferenceEndpoint.configuration["profile"]["priority"].as_string()
    return session.scalar(
        select(InferenceRequest.id)
        .join(InferenceEndpoint, InferenceEndpoint.id == InferenceRequest.endpoint_id)
        .join(IntegrationCredential, IntegrationCredential.id == InferenceRequest.credential_id)
        .where(
            domain,
            free_quota_slot(),
            *live_waiter(now),
        )
        .order_by(
            case(
                (InferenceRequest.created_at <= now - INTERACTIVE_AGING, 0),
                (priority == "interactive", 1),
                else_=2,
            ),
            InferenceRequest.created_at,
            InferenceRequest.id,
        )
        .limit(1)
    )


def claim(session, row, identity, *, instance=None, now=None):
    """Claim the single native slot, or yield to another ready consumer.

    The caller must pass the runtime verified against this alias's frozen
    configuration. No model loads or native I/O occur under the transaction.
    """
    now = now or utcnow()
    endpoint = check_waiting(session, row, identity, now=now)
    if _count(
        session,
        InferenceRequest.state.in_(ACTIVE),
        or_(
            InferenceRequest.endpoint_id == row.endpoint_id,
            InferenceRequest.credential_id == row.credential_id,
        ),
    ):
        return False
    if row.kind == "chat":
        if (
            instance is None
            or instance.ownership != "managed"
            or instance.runtime_key != "llama.cpp"
            or instance.status != "ready"
        ):
            return False
        if runtime_inference_busy(session, instance.id) or session.connection().scalar(
            select(
                exists(
                    select(Run.id).where(
                        Run.status.in_(FIRST_PARTY_ACTIVE),
                        Run.parameters["endpoint"].as_string() == instance.endpoint,
                    )
                )
            )
        ):
            return False
        row.runtime_id = instance.id
        if older_internal_waiter(session, row, instance, now):
            return False
    if _first_waiting(session, row, instance, now) != row.id:
        return False
    row.state = "active"
    row.started_at = now
    row.expires_at = now + timedelta(seconds=endpoint_config(endpoint).queue.inference_seconds)
    session.flush()
    return True


def finish(session, request_id, state, *, confirmed=False, code=None, now=None):
    """Active resources remain quarantined if upstream cleanup is uncertain."""
    if state not in TERMINAL:
        raise ValueError("Invalid inference final state")
    row = session.get(InferenceRequest, request_id)
    if row is None or row.state in TERMINAL:
        return
    if row.state in ACTIVE and not confirmed:
        row.state = "draining"
        row.error_code = code or "cleanup_unconfirmed"
        return
    row.state = state
    row.finished_at = now or utcnow()
    row.error_code = code


def expire_queued(session, *, now=None):
    now = now or utcnow()
    session.execute(
        update(InferenceRequest)
        .where(InferenceRequest.state == "queued", InferenceRequest.expires_at <= now)
        .values(state="failed", finished_at=now, error_code="queue_timeout")
    )
