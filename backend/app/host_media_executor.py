"""Shared owned-process media lifecycle, GPU scheduling, cancellation and artifacts."""

import logging
import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.artifacts import adopt_existing
from app.db import sqlite_busy, utcnow
from app.events import append_event
from app.heartbeat import cancel_expired_run
from app.models import Run
from app.permissions import require
from app.resources import (
    RESOURCE_WAIT_KEY,
    memory_observation,
    release_run_locks,
    reserve_gpu,
    reserve_memory,
)
from app.runner_client import RunnerClient, RunnerError
from app.runs import mark_failed, touch_lease, transition
from app.state import TERMINAL, RunStatus

# These adapters share the exact owned-process polling/collection contract.
# Inspection may resume, but the native start operation is never repeated.
RESUMABLE_MEDIA = {
    "live_identity",
    "video_swap",
    "photo_pipe",
    "wan_video",
    "wan_svi_video",
    "echomimic",
    "sonic_whole",
    "chatterbox",
    "fish_speech",
    "mmaudio_effects",
    "effects_preview",
    "ace_step_music",
    "timeline_render",
    "motion_render",
    "media_compose",
}


class HostMediaExecutor:
    name = "host_media"
    requires_gpu = True
    suffix = ".bin"
    artifact_type = "document"
    mime_type = "application/octet-stream"

    @staticmethod
    def native_budget(run):
        raw = run.parameters.get("execution_deadline_at")
        if not raw:
            return {}
        deadline = datetime.fromisoformat(raw)
        if deadline.tzinfo is None:
            raise ValueError("Execution deadlines require an explicit time zone")
        # A multi-stage workflow may last longer than one native invocation.
        # Native journals freeze the first accepted deadline; retries cannot
        # renew it. Only a managed Wan whole recording uses the longer scope.
        maximum = 4 * 3600
        if getattr(run, "executor_type", None) == "sonic_whole":
            from app.whole_avatars import max_seconds

            maximum = max_seconds(run.parameters.get("generation_profile"))
        return {"deadline_at": min(deadline.timestamp(), time.time() + maximum)}

    def execute(self, session: Session, run: Run) -> str:
        require(run.effective_permissions, "filesystem_read")
        require(run.effective_permissions, "workspace_write")
        session.refresh(run)
        if run.metadata_json.get("media_inspection_resume"):
            return self._resume(session, run)
        if self._cancel_before_dispatch(session, run):
            return "done"
        run.metadata_json = {**run.metadata_json, "media_admission_pending": True}
        transition(session, run, RunStatus.PREPARING, event_type="executor.preparing", payload={})
        session.commit()
        runner = self.runner(run)
        hardware = runner.hardware() if self.requires_gpu or run.requested_resources.get("ram_mib") else {}
        session.refresh(run)
        if self._cancel_before_dispatch(session, run):
            return "done"
        memory_ready = reserve_memory(
            session,
            run,
            (hardware.get("memory") or {}).get("available_mib"),
            run.requested_resources.get("ram_mib", 0),
        )
        from app.inference_resources import eligible_hardware
        from app.resources import active_locks, record_gpu_binding

        eligible = eligible_hardware(session, hardware) if self.requires_gpu else hardware
        if self.requires_gpu:
            remapped = active_locks(session, hardware) - active_locks(session)
            if remapped:
                eligible = {
                    **eligible,
                    "gpus": [
                        row for row in eligible.get("gpus", []) if f"gpu:{row['index']}" not in remapped
                    ],
                }
        indexes = [int(gpu["index"]) for gpu in eligible.get("gpus", [])] if self.requires_gpu else []
        policy_wait = eligible is not hardware and (
            not indexes or (run.requested_gpu or "").isdigit() and int(run.requested_gpu) not in indexes
        )
        allocated = (
            self.reserve_devices_from_hardware(session, run, eligible)
            if self.requires_gpu and memory_ready and not policy_wait
            else None
        )
        if not memory_ready or self.requires_gpu and allocated is None:
            release_run_locks(session, run.id)
            from app.media_admission import defer_media_task

            if not defer_media_task(session, run):
                self._cancel_before_dispatch(session, run)
                return "done"
            observed = {
                "reason": "reserved_gpu" if policy_wait else "gpu" if memory_ready else "memory",
                "checked_at": utcnow().isoformat(),
                **memory_observation(
                    session,
                    run,
                    (hardware.get("memory") or {}).get("available_mib"),
                    run.requested_resources.get("ram_mib", 0),
                ),
            }
            run.metadata_json = {**run.metadata_json, "resource_wait": observed}
            transition(
                session,
                run,
                RunStatus.INTERRUPTED,
                event_type="run.interrupted",
                payload={
                    "reason": "GPU busy" if memory_ready else "Waiting for available host RAM",
                    "resource_wait": observed,
                },
            )
            wait_until = run.task.metadata_json.get(RESOURCE_WAIT_KEY)
            transition(
                session,
                run,
                RunStatus.QUEUED,
                event_type="run.requeued",
                payload={"resource_wait_until": wait_until} if wait_until else {},
            )
            run.queued_at = utcnow()
            run.finished_at = None
            run.worker_id = None
            run.lease_expires_at = None
            # An idle owned LLM can occupy both GPU and host RAM. Reclaim it
            # through the same dependency-gated stop even when RAM admission
            # failed, otherwise neither resource can become available.
            if run.status == "queued" and run.requested_gpu != "none" and not policy_wait:
                from app.llama import evict_idle_models

                if evict_idle_models(session, run, indexes):
                    # The new stop dependency gates admission until real progress;
                    # do not add a redundant timer after the GPU is released.
                    run.metadata_json = {
                        key: value for key, value in run.metadata_json.items() if key != RESOURCE_WAIT_KEY
                    }
            return "requeued" if run.status == "queued" else "done"
        if self.requires_gpu:
            record_gpu_binding(run, hardware)
        if "resource_wait" in run.metadata_json or RESOURCE_WAIT_KEY in run.metadata_json:
            run.metadata_json = {
                key: value
                for key, value in run.metadata_json.items()
                if key not in {"resource_wait", RESOURCE_WAIT_KEY}
            }
        from app.vision_inputs import verify_media_inputs

        verify_media_inputs(session, run)
        if "studio_shot" in run.parameters:
            from app.studio_shots import verify_shot_sources

            verify_shot_sources(session, run)
        self.validate_inputs(session, run)
        from app.generation_progress import begin_timing

        begin_timing(session, run, hardware)
        output = f"artifacts/{run.id[:2]}/{run.id[2:4]}/{run.id}{self.suffix}"
        # Durable before sending: even a lost response may hide a live process.
        run.metadata_json = {
            **{key: value for key, value in run.metadata_json.items() if key != "media_admission_pending"},
            "dispatch_attempted": True,
        }
        session.commit()
        try:
            started = self._start(runner, run, allocated, output)
        except RunnerError as exc:
            if exc.status_code >= 500:
                raise
            # A 409 can be an earlier accepted dispatch whose reply was lost.
            # Only an owned-journal inspection may release resources or adopt it.
            try:
                started = runner.inspect_process(run.id)
            except RunnerError as inspection:
                if inspection.status_code != 404:
                    raise
                self.fence_missing_dispatch(runner, run)
                session.refresh(run)
                run.metadata_json = {**run.metadata_json, "process_confirmed_gone": True}
                release_run_locks(session, run.id)
                mark_failed(session, run, "RunnerRejected", str(exc))
                return "done"
            if started.get("executor") != self.name:
                raise ValueError("Owned media dispatch belongs to another executor") from exc
            append_event(session, run.id, "executor.dispatch_reconciled", {"status": started.get("status")})
        session.refresh(run)
        run.pid = started.get("pid")
        run.process_group_id = started.get("process_group_id")
        run.runner_id = started.get("runner_id")
        run.stdout_log = started.get("stdout_log", "")
        run.stderr_log = started.get("stderr_log", "")
        if run.status != "cancel_requested":
            transition(
                session, run, RunStatus.RUNNING, event_type="executor.started", payload={"pid": run.pid}
            )
        session.commit()
        self._poll(session, run, runner, output)
        return "done"

    def validate_inputs(self, session, run):
        """Optional bounded source check before recording a native dispatch."""

    def runner(self, run):
        return RunnerClient()

    def fence_missing_dispatch(self, runner, run):
        """Container adapters must fence a potentially delayed dispatch before release."""

    def reserve_devices(self, session, run, indexes):
        return reserve_gpu(session, run, indexes)

    def reserve_devices_from_hardware(self, session, run, hardware):
        # Keep existing executor overrides intact while allowing a capability
        # to account for observed free VRAM from this same hardware snapshot.
        indexes = [int(gpu["index"]) for gpu in hardware.get("gpus", [])]
        return self.reserve_devices(session, run, indexes)

    def _start(self, runner, run, allocated, output):
        raise NotImplementedError

    def output_metadata(self, output):
        return {}

    def on_success(self, session, run, artifact):
        """Publish dependent work in the output/completion transaction, without I/O."""

    def on_inspection(self, session, run, info):
        """Optional progress observation; process state remains authoritative."""

    @staticmethod
    def _cancel_before_dispatch(session, run):
        cancel_expired_run(session, run.id)
        if run.status in {"canceled", "cancel_requested"}:
            if run.status == "cancel_requested":
                transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
            release_run_locks(session, run.id)
            return True
        return False

    def _database_step(self, session, run, claim, action):
        """Retry only a rolled-back database observation, never native dispatch."""
        while True:
            try:
                session.refresh(run)
                if (run.worker_id, run.claimed_at) != claim or run.status in TERMINAL:
                    session.rollback()
                    return False
                touch_lease(session, run)
                action()
                session.commit()
                return True
            except Exception as exc:
                session.rollback()
                if not sqlite_busy(exc):
                    raise
                logging.warning("SQLite busy; retaining owned media inspection without redispatch")
                time.sleep(0.2)

    def _resume(self, session, run):
        claim = (run.worker_id, run.claimed_at)
        runner = self.runner(run)
        run_id = run.id
        session.commit()
        info = runner.inspect_process(run_id)
        if info.get("run_id") != run_id or info.get("executor") != self.name:
            raise ValueError("Owned media inspection identity changed")

        def resumed():
            if run.status != "cancel_requested":
                transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
            run.pid = info.get("pid")
            run.process_group_id = info.get("process_group_id")
            run.runner_id = info.get("runner_id")
            run.stdout_log = info.get("stdout_log", run.stdout_log)
            run.stderr_log = info.get("stderr_log", run.stderr_log)
            if run.metadata_json.get("cancel_on_resume") or run.cancellation_requested_at:
                if run.status != "cancel_requested":
                    transition(session, run, RunStatus.CANCEL_REQUESTED, event_type="run.cancel_requested")
            elif run.status != "cancel_requested":
                transition(session, run, RunStatus.RUNNING, event_type="executor.inspection_resumed")

        if self._database_step(session, run, claim, resumed):
            output = f"artifacts/{run_id[:2]}/{run_id[2:4]}/{run_id}{self.suffix}"
            self._poll(session, run, runner, output)
        return "done"

    def _poll(self, session, run, runner, output):
        claim = (run.worker_id, run.claimed_at)
        run_id = run.id
        offsets = {"stdout_offset": 0, "stderr_offset": 0}
        progress_buffers = {}
        while True:
            cancel = False

            def check_cancel():
                nonlocal cancel
                cancel_expired_run(session, run_id)
                cancel = run.status == "cancel_requested"

            if not self._database_step(session, run, claim, check_cancel):
                return
            if cancel:
                runner.cancel_process(run_id)
            info = runner.inspect_process(run_id, **offsets)
            # Neither cursor nor parser state advances until its DB transaction
            # commits. Retrying a busy flush must not lose or duplicate a log page.
            next_buffers = dict(progress_buffers)

            def record():
                self.on_inspection(session, run, info)
                from app.generation_progress import observe

                observe(session, run, info, buffers=next_buffers)
                for stream in ("stdout", "stderr"):
                    if text := info.get(stream, ""):
                        append_event(session, run_id, stream, {"text": text})

            def record_page():
                next_buffers.clear()
                next_buffers.update(progress_buffers)
                record()

            if not self._database_step(session, run, claim, record_page):
                return
            progress_buffers = next_buffers
            offsets = {f"{stream}_offset": info[f"{stream}_offset"] for stream in ("stdout", "stderr")}
            if (
                not info["alive"]
                and not info.get("completion_pending")
                and not info["stdout_more"]
                and not info["stderr_more"]
            ):
                break
            if not info["stdout_more"] and not info["stderr_more"]:
                time.sleep(0.4)

        def confirmed_exit():
            release_run_locks(session, run_id)
            run.metadata_json = {**run.metadata_json, "process_confirmed_gone": True}

        if not self._database_step(session, run, claim, confirmed_exit):
            return

        publication_output, finishing_metadata = output, {}
        if info.get("exit_code") == 0 and info.get("status") not in {"canceled", "interrupted"}:
            from app.voice_level import FinishingCanceled, FinishingClaimLost, finish_generated

            try:
                publication_output, finishing_metadata = finish_generated(self, session, run, claim, output)
            except FinishingClaimLost:
                return
            except FinishingCanceled:
                pass  # The final claim-fenced transaction records ordinary cancellation.

        def finish():
            # Result/children publish atomically. Retain the independently committed
            # exit proof even if output validation fails; don't loop on bad files.
            if run.status == "cancel_requested" or info["status"] == "canceled":
                transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
            elif info["status"] == "interrupted" or info.get("exit_code") is None:
                transition(
                    session,
                    run,
                    RunStatus.INTERRUPTED,
                    event_type="run.interrupted",
                    payload={"reason": "Exit status unavailable; inspect output before retrying"},
                )
            elif info["exit_code"] != 0:
                mark_failed(session, run, "ExitCode", info.get("stderr_tail") or f"Exit {info['exit_code']}")
            else:
                if "studio_shot" in run.parameters:
                    from app.studio_shots import verify_shot_sources

                    verify_shot_sources(session, run)
                artifact = adopt_existing(
                    session,
                    relative_path=publication_output,
                    artifact_type=self.artifact_type,
                    mime_type=self.mime_type,
                    original_filename=f"{run_id}{self.suffix}",
                    run_id=run_id,
                    metadata={
                        "capability": run.capability,
                        **run.parameters,
                        **self.output_metadata(output),
                        **finishing_metadata,
                    },
                    parent_artifact_ids=run.parameters.get("parent_artifact_ids", []),
                )
                self.on_success(session, run, artifact)
                if finishing_metadata:
                    append_event(
                        session, run.id, "audio.leveling.completed", finishing_metadata["audio_leveling"]
                    )
                if run.metadata_json.get("prompt_translation"):
                    from app.media_translation import decorate_output

                    decorate_output(run, artifact)
                transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed", payload={})

        self._database_step(session, run, claim, finish)
