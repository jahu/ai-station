"""Persistent, idempotent ownership of Linux process groups.

Boot id and /proc start ticks disambiguate reused PIDs after runner restarts.
An unknown exit code is never translated into successful execution.
"""

from __future__ import annotations

import json
import logging
import math
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID
from weakref import WeakValueDictionary

from ai_station_runner.security import resolve_child

MAX_PROCESS_DEADLINE_SECONDS = 4 * 60 * 60

# Replacement runtime owners can coexist with an earlier owner's reaper thread
# inside the one Runner process. Their read/modify/write transactions must share
# a lock, not just atomic rename: separate locks also permit lost journal updates.
_JOURNAL_LOCKS = WeakValueDictionary()
_JOURNAL_LOCKS_GUARD = threading.Lock()


def _journal_lock(path):
    with _JOURNAL_LOCKS_GUARD:
        return _JOURNAL_LOCKS.setdefault(path, threading.RLock())


class ProcessNotOwned(KeyError):
    pass


def _identity(pid: int) -> dict | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return {
            "state": fields[0],
            "pgid": int(fields[2]),
            "session": int(fields[3]),
            "start_ticks": int(fields[19]),
        }
    except (OSError, ValueError, IndexError):
        return None


def _boot_id() -> str:
    if sys.platform != "linux":
        raise RuntimeError("Managed host process execution is not qualified on this platform")
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _group_alive(record: dict) -> bool:
    if record.get("boot_id") != _boot_id() or not record.get("start_ticks"):
        return False
    leader = _identity(record["pid"])
    if leader and leader["start_ticks"] != record["start_ticks"]:
        return False
    if (
        leader
        and leader["state"] not in {"Z", "X"}
        and leader["pgid"] == record["process_group_id"]
        and leader["session"] == record["pid"]
    ):
        # This identity already proves an owned live member. A second /proc
        # snapshot can otherwise miss both a just-exited leader and its newly
        # forked child, incorrectly releasing the whole group's ownership.
        return True
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        member = _identity(int(path.name))
        if (
            member
            and member["state"] not in {"Z", "X"}
            and member["pgid"] == record["process_group_id"]
            and member["session"] == record["pid"]
            and member["start_ticks"] >= record["start_ticks"]
        ):
            return True
    return False


class ProcessManager:
    @staticmethod
    def _boot_identity():
        return _boot_id()

    @staticmethod
    def _capture_identity(pid, boot_id):
        identity = _identity(pid)
        return {"start_ticks": identity["start_ticks"] if identity else None}

    @staticmethod
    def _process_alive(record):
        return _group_alive(record)

    @contextmanager
    def _launch(self, argv, *, cwd, env, stdout, stderr):
        # Platform adapters may gate exec before durable publication. The
        # qualified Linux path keeps its existing argv/session semantics.
        yield subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr, start_new_session=True)

    def __init__(self, data_dir: Path, grace_seconds: float = 3.0):
        self.data_dir = data_dir.resolve()
        self.grace_seconds = grace_seconds
        self.path = resolve_child(self.data_dir, "runtime/processes.json")
        self._lock = _journal_lock(self.path)
        self._live: dict[str, subprocess.Popen] = {}
        self._deadline_timers: dict[str, threading.Timer] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if not self.path.exists():
                self._dump({})
        # Budgets survive a native service restart. Ownership is checked again
        # when the timer fires; a stale/reused PID never authorizes a signal.
        with self._lock:
            for run_id, record in self._load().items():
                if (
                    record.get("deadline_at") is not None
                    and record["status"] in {"running", "cancel_requested"}
                    and self._process_alive(record)
                ):
                    self._arm_deadline(run_id, record["deadline_at"])

    def start(
        self,
        *,
        run_id: str,
        argv: list[str],
        cwd: Path,
        executor: str,
        env: dict | None = None,
        deadline_at: float | None = None,
        capture_output: bool = True,
    ) -> dict:
        if str(UUID(run_id)) != run_id:
            raise ValueError("Canonical UUID required")
        if not argv or any(not isinstance(part, str) or not part for part in argv):
            raise ValueError("argv must be a non-empty list of non-empty strings")
        if type(capture_output) is not bool:
            raise ValueError("Choose an explicit process output policy")
        with self._lock:
            records = self._load()
            if run_id in records:
                if records[run_id]["executor"] != executor or (
                    records[run_id].get("logs_suppressed", False) is not (not capture_output)
                ):
                    raise ValueError("Run already belongs to a different executor or output policy")
                return self.inspect(run_id)
            if deadline_at is not None and (
                type(deadline_at) not in {int, float}
                or not math.isfinite(deadline_at)
                or not 0
                < deadline_at - time.time()
                <= (8 * 3600 if executor == "sonic_whole" else MAX_PROCESS_DEADLINE_SECONDS)
            ):
                raise ValueError(
                    "Whole recording deadline must be within the next eight hours"
                    if executor == "sonic_whole"
                    else "Owned process deadline must be within the next four hours"
                )
            # An unreadable boot identity must fail before any native side
            # effect. Darwin inspection is separate from qualified execution.
            boot_id = self._boot_identity()
            if not boot_id:
                raise RuntimeError("Managed host process boot identity is unavailable")
            log_dir = resolve_child(self.data_dir, f"runs/{run_id}")
            log_dir.mkdir(parents=True, exist_ok=True)
            out = resolve_child(log_dir, "stdout.log")
            err = resolve_child(log_dir, "stderr.log")
            with out.open("ab") as stdout, err.open("ab") as stderr:
                with self._launch(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdout=stdout if capture_output else subprocess.DEVNULL,
                    stderr=stderr if capture_output else subprocess.DEVNULL,
                ) as proc:
                    identity = self._capture_identity(proc.pid, boot_id)
                    record = {
                        "run_id": run_id,
                        "pid": proc.pid,
                        "process_group_id": proc.pid,
                        "started_at": time.time(),
                        "boot_id": boot_id,
                        **identity,
                        "executor": executor,
                        "cwd": str(cwd),
                        "stdout_log": f"runs/{run_id}/stdout.log",
                        "stderr_log": f"runs/{run_id}/stderr.log",
                        "status": "running",
                        "exit_code": None,
                        **({"deadline_at": deadline_at} if deadline_at is not None else {}),
                        **({"logs_suppressed": True} if not capture_output else {}),
                    }
                    records[run_id] = record
                    try:
                        self._dump(records)
                    except BaseException:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                        raise
            self._live[run_id] = proc
            threading.Thread(target=self._wait, args=(run_id, proc), daemon=True).start()
            if deadline_at is not None:
                self._arm_deadline(run_id, deadline_at)
            return dict(record)

    def _arm_deadline(self, run_id: str, deadline_at: float) -> None:
        timer = threading.Timer(max(0, deadline_at - time.time()), self._expire, (run_id, deadline_at))
        timer.daemon = True
        self._deadline_timers[run_id] = timer
        timer.start()

    def _expire(self, run_id: str, deadline_at: float) -> None:
        try:
            with self._lock:
                records = self._load()
                record = records.get(run_id)
                if (
                    record is None
                    or record.get("deadline_at") != deadline_at
                    or not self._process_alive(record)
                ):
                    return
                record["deadline_exceeded_at"] = time.time()
                self._dump(records)
            self.cancel(run_id)
        except Exception:
            logging.exception("Could not confirm owned process deadline cancellation: %s", run_id)
        finally:
            with self._lock:
                self._deadline_timers.pop(run_id, None)

    def inspect(
        self, run_id: str, *, stdout_offset: int | None = None, stderr_offset: int | None = None
    ) -> dict:
        with self._lock:
            records = self._load()
            record = records.get(run_id)
            if record is None:
                raise ProcessNotOwned(run_id)
            alive = self._process_alive(record)
            proc = self._live.get(run_id)
            completion_pending = False
            if not alive and proc is not None:
                code = proc.poll()
                completion_pending = code is None
                if code is not None:
                    record["exit_code"] = code
            if not alive and not completion_pending and record["status"] in {"running", "cancel_requested"}:
                record["status"] = (
                    "canceled"
                    if record["status"] == "cancel_requested"
                    else "exited"
                    if record["exit_code"] is not None
                    else "interrupted"
                )
                self._dump(records)
            if not alive and not completion_pending:
                timer = self._deadline_timers.pop(run_id, None)
                if timer is not None:
                    timer.cancel()
            if (
                record["executor"]
                in {"browser", "python", "site_preview", "site_preview_action", "motion_render"}
                and not alive
                and not completion_pending
            ):
                from ai_station_runner.browser_runs import stop_containers
                from ai_station_runner.python_runs import stop_container

                try:
                    if record["executor"] == "motion_render":
                        from ai_station_runner.motion_owner import cleanup as cleanup_motion

                        confirmed = cleanup_motion(self.data_dir, run_id)
                    elif record["executor"] in {"site_preview", "site_preview_action"}:
                        from ai_station_runner.site_preview_runs import (
                            cancel_action,
                        )
                        from ai_station_runner.site_preview_runs import (
                            stop_container as stop_preview,
                        )

                        confirmed = (stop_preview if record["executor"] == "site_preview" else cancel_action)(
                            run_id
                        )
                    else:
                        confirmed = (stop_containers if record["executor"] == "browser" else stop_container)(
                            run_id
                        )
                except (OSError, RuntimeError, ValueError):
                    confirmed = False
                if not confirmed:
                    record["status"] = "interrupted"
                    self._dump(records)
            result = {
                **record,
                "alive": alive,
                "completion_pending": completion_pending,
                "stdout": _read(resolve_child(self.data_dir, record["stdout_log"])),
                "stderr_tail": _read(resolve_child(self.data_dir, record["stderr_log"]), 4000),
            }
            if (
                record["executor"]
                in {"browser", "python", "site_preview", "site_preview_action", "motion_render"}
                and not alive
                and not completion_pending
            ):
                result["cleanup_confirmed"] = confirmed
            for stream, offset in (("stdout", stdout_offset), ("stderr", stderr_offset)):
                if offset is not None:
                    path = resolve_child(self.data_dir, record[f"{stream}_log"])
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        chunk = handle.read(65536)
                    result[stream] = chunk.decode(errors="replace")
                    result[f"{stream}_offset"] = offset + len(chunk)
                    result[f"{stream}_more"] = path.stat().st_size > offset + len(chunk)
            return result

    def shutdown(self, *, preserve_executors: frozenset[str] = frozenset()) -> None:
        with self._lock:
            run_ids = [
                identity
                for identity, record in self._load().items()
                if record["executor"] not in preserve_executors
            ]
        for run_id in run_ids:
            self.cancel(run_id)

    def cancel(self, run_id: str) -> dict:
        with self._lock:
            record = self.inspect(run_id)
            if record["executor"] == "motion_render":
                from ai_station_runner.motion_owner import stop as stop_motion

                stop_motion(self.data_dir, run_id, cancel=True)
            elif record["executor"] == "browser":
                from ai_station_runner.browser_runs import cancel_browser

                cancel_browser(run_id)
            elif record["executor"] in {"site_preview", "site_preview_action"}:
                from ai_station_runner.site_preview_runs import cancel_action, cancel_preview

                (cancel_preview if record["executor"] == "site_preview" else cancel_action)(run_id)
            elif record["executor"] == "python":
                from ai_station_runner.python_runs import cancel_python

                cancel_python(run_id)
            if not record["alive"]:
                return record
            records = self._load()
            records[run_id]["status"] = "cancel_requested"
            self._dump(records)
            self._signal(record, signal.SIGTERM)
        deadline = time.monotonic() + self.grace_seconds
        while time.monotonic() < deadline and self._process_alive(record):
            time.sleep(0.02)
        self._signal(record, signal.SIGKILL)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and self._process_alive(record):
            time.sleep(0.02)
        return self.inspect(run_id)

    def _signal(self, record: dict, sig: int) -> None:
        if self._process_alive(record):
            try:
                os.killpg(record["process_group_id"], sig)
            except ProcessLookupError:
                pass

    def _wait(self, run_id: str, proc: subprocess.Popen) -> None:
        # Popen.wait() holds its internal waitpid lock while blocking. Concurrent
        # poll() can then return None even after /proc reports the child gone,
        # causing inspect() to persist a false interruption. Reap and publish
        # under the same short registry lock used by inspect(), never wait there.
        while True:
            with self._lock:
                code = proc.poll()
                if code is not None:
                    records = self._load()
                    records[run_id]["exit_code"] = code
                    self._dump(records)
                    self._live.pop(run_id, None)
                    # A forked descendant may outlive its group leader. Keep
                    # its budget until the entire owned group is gone.
                    if not self._process_alive(records[run_id]):
                        timer = self._deadline_timers.pop(run_id, None)
                        if timer is not None:
                            timer.cancel()
                    return
            time.sleep(0.05)

    def _load(self) -> dict:
        # Fail closed on a corrupt registry instead of forgetting ownership.
        return json.loads(self.path.read_text())

    def _dump(self, records: dict) -> None:
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w") as handle:
            os.chmod(temporary, 0o600)
            json.dump(records, handle)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(self.path)


def _read(path: Path, limit: int = 256_000) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - limit))
        return handle.read(limit).decode(errors="replace")
