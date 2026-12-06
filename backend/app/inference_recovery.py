"""Reconcile abandoned request slots without assuming expiry means idleness."""

from urllib.parse import urlencode

from sqlalchemy import func, or_, select

from app.db import read_projection, utcnow
from app.inference_admission import ACTIVE, finish
from app.models import InferenceRequest, ResourceLock, Run, RuntimeInstance
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.state import TERMINAL


def confirm_gone_runtime(session, ticket, runtime_id):
    """Apply a Runner process-gone receipt before releasing its active ticket."""
    if ticket.runtime_id != runtime_id or ticket.state not in ACTIVE:
        return
    runtime = session.get(RuntimeInstance, runtime_id)
    if (
        runtime is None
        or runtime.ownership != "managed"
        or runtime.runtime_key != "llama.cpp"
        or runtime.status != "ready"
        or runtime.metadata_json.get("managed_inference") is not True
    ):
        return
    loader_id = runtime.metadata_json.get("load_run_id")
    loader = session.get(Run, loader_id) if loader_id else None
    if (
        loader is None
        or loader.executor_type != "llama_load"
        or loader.parameters.get("instance_id") != runtime_id
        or loader.status != "succeeded"
    ):
        return
    from app.llama import update_instance

    update_instance(
        session, runtime, {"status": "failed", "alive": False, "error": "Owned inference process exited"}
    )


def recover(session, runner=None):
    now = utcnow()
    read_projection(session)
    observations = list(
        session.execute(
            select(InferenceRequest.id, InferenceRequest.runtime_id, InferenceRequest.expires_at)
            .where(
                InferenceRequest.runtime_id.is_not(None),
                InferenceRequest.state.in_(ACTIVE),
                or_(InferenceRequest.state == "draining", InferenceRequest.expires_at <= now),
            )
            # Repeatedly uninspectable runtimes must not consume the whole probe budget.
            .order_by(
                func.coalesce(InferenceRequest.statistics["recovery_checked_at"].as_string(), ""),
                InferenceRequest.expires_at,
            )
            .limit(4)
        ).all()
    )
    session.commit()
    runner = runner or RunnerClient(timeout=3)
    for request_id, runtime_id, deadline in observations:
        query = urlencode({"deadline": deadline.isoformat()})
        try:
            proof = runner.request("GET", f"/v1/llama/{runtime_id}/inference/{request_id}?{query}")
        except (RunnerError, RunnerUnavailable):
            proof = {}
        row = session.get(InferenceRequest, request_id)
        if (
            row is not None
            and row.runtime_id == runtime_id
            and row.expires_at == deadline
            and row.state in ACTIVE
        ):
            if proof.get("state") not in {"finished", "not_started", "gone", "idle"}:
                row.statistics = {**row.statistics, "recovery_checked_at": now.isoformat()}
                session.commit()
                continue
            if proof.get("state") == "gone":
                confirm_gone_runtime(session, row, runtime_id)
            canceled = row.state == "draining" and row.error_code == "client_disconnected"
            finish(
                session,
                request_id,
                "canceled" if canceled else "failed",
                confirmed=True,
                code=row.error_code or "request_interrupted",
            )
        session.commit()
    completed_encoders = session.execute(
        select(InferenceRequest, Run)
        .join(Run, Run.id == InferenceRequest.statistics["worker_run_id"].as_string())
        .where(
            InferenceRequest.kind == "embedding",
            InferenceRequest.state.in_(ACTIVE),
            or_(InferenceRequest.state == "draining", InferenceRequest.expires_at <= now),
            Run.status.in_(TERMINAL),
            ~select(ResourceLock.id)
            .where(ResourceLock.run_id == Run.id, ResourceLock.released_at.is_(None))
            .correlate(Run)
            .exists(),
        )
        .limit(20)
    )
    for row, run in completed_encoders:
        canceled = row.state == "draining" and row.error_code == "client_disconnected"
        finish(
            session,
            row.id,
            "canceled" if canceled else "failed",
            confirmed=True,
            code=row.error_code or run.error_type or "request_interrupted",
        )
    session.commit()


def expire_residency(session):
    """Retire ordinary idle aliases using the existing ownership-checked stop Run."""
    from datetime import timedelta

    from fastapi import HTTPException
    from sqlalchemy import func

    from app.inference_admission import pending
    from app.inference_runtime import _owner_session
    from app.llama import instances, request_stop
    from app.models import RuntimeInstance, User

    now = utcnow()
    for runtime in instances(session):
        policy = runtime.metadata_json.get("inference_policy") or {}
        seconds = policy.get("idle_timeout_seconds")
        if runtime.status != "ready" or policy.get("residency") == "prefer_warm" or type(seconds) is not int:
            continue
        if session.scalar(
            select(InferenceRequest.id)
            .where(InferenceRequest.runtime_id == runtime.id, pending(now))
            .limit(1)
        ):
            continue
        loader = session.get(Run, runtime.metadata_json.get("load_run_id"))
        if loader is None or loader.finished_at is None:
            continue
        last_gateway = session.scalar(
            select(func.max(InferenceRequest.finished_at)).where(InferenceRequest.runtime_id == runtime.id)
        )
        last_internal = session.scalar(
            select(func.max(Run.finished_at)).where(
                Run.parameters["endpoint"].as_string() == runtime.endpoint
            )
        )
        last_use = max(
            value for value in (loader.finished_at, last_gateway, last_internal) if value is not None
        )
        if last_use + timedelta(seconds=seconds) > now:
            continue
        if loader.owner_id:
            owner = session.get(User, loader.owner_id)
            if owner is None or not owner.enabled or owner.bootstrap_pending:
                continue
        try:
            with _owner_session(session, loader.owner_id) as scoped:
                request_stop(scoped, scoped.get(RuntimeInstance, runtime.id))
        except HTTPException as error:
            if error.status_code != 409:
                raise
