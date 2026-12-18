"""Worker process. Claims durable runs and dispatches executors."""

from __future__ import annotations

import logging
import multiprocessing
import os
import signal
import socket
import time
import uuid

from app.config import get_settings
from app.db import control_session_factory, migrate, read_projection, sqlite_busy
from app.engine import tick


def worker_id() -> str:
    return os.environ.get("AI_STATION_WORKER_ID") or f"{socket.gethostname()}-{uuid.uuid4()}"


def wait_for_chat(factory, seconds, observed=frozenset()):
    """Wake idle slots on new interactive work without claiming it here.

    A blocked queue must not repeatedly trigger maintenance. Remember the IDs
    that already woke this slot until a normal tick works or the heartbeat
    expires. Every probe releases its read snapshot before sleeping.
    """
    from sqlalchemy import select

    from app.models import Run

    deadline = time.monotonic() + seconds
    queued = select(Run.id).where(
        Run.status == "queued",
        Run.executor_type.in_(
            ("chat", "assistant_controller", "assistant_decision", "assistant_tool_setup", "orchestrator")
        ),
    )
    while time.monotonic() < deadline:
        time.sleep(min(0.15, max(0, deadline - time.monotonic())))
        with factory() as probe:
            read_projection(probe)
            pending = frozenset(probe.scalars(queued))
        if pending - observed:
            return pending
        observed = pending
    return frozenset()


def worker_loop(identity: str) -> None:
    """One slot owns its sessions and renews only its own Run leases."""
    settings = get_settings()
    factory = control_session_factory()
    observed = frozenset()
    while True:
        session = factory()
        worked = False
        try:
            worked = tick(session, identity) is not None
            if not worked:
                session.rollback()
                observed = wait_for_chat(factory, settings.heartbeat_seconds, observed)
                continue
            observed = frozenset()
        except Exception as exc:
            session.rollback()
            if not sqlite_busy(exc):
                raise
            # A claimed Run retains its lease/inspection policy. Never replay an
            # executor or restart unrelated slots because a database was busy.
            logging.warning("SQLite busy; worker slot will inspect durable state on its next tick")
        finally:
            session.close()
        if not worked:
            time.sleep(settings.heartbeat_seconds)


def main() -> None:
    migrate()
    from app.account_profile import prepare_profile

    with control_session_factory()() as session:
        prepare_profile(session)
        session.commit()
    slots = get_settings().worker_slots
    identity = worker_id()
    # Spawn avoids inheriting the migration connection or sharing executor state.
    context = multiprocessing.get_context("spawn")
    children = []
    stopping = False

    def stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        for index in range(slots):
            if stopping:
                break
            slot_id = identity if slots == 1 else f"{identity}/slot-{index + 1}"
            child = context.Process(target=worker_loop, args=(slot_id,))
            child.start()
            children.append(child)
        while not stopping:
            if any(child.exitcode is not None for child in children):
                raise RuntimeError("Worker slot exited; restarting the worker group is required")
            time.sleep(0.1)
    finally:
        # Only children created here are signaled. Native jobs retain their
        # durable ownership records and follow the existing recovery policy.
        for child in children:
            if child.is_alive():
                child.terminate()
        deadline = time.monotonic() + 5
        for child in children:
            child.join(timeout=max(0, deadline - time.monotonic()))
        for child in children:
            if child.is_alive():
                child.kill()
                child.join(timeout=1)
            child.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    main()
