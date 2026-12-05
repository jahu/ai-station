"""Native graph and complete engine admission before shared video registration."""

import json
import tempfile
from pathlib import Path

from sqlalchemy import select

from app.artifacts import register_file
from app.db import utcnow
from app.events import append_event
from app.hub_video_candidates import PROFILE, recommendation
from app.models import ModelDefinition, ModelFile, User
from app.runs import transition
from app.runtime_readiness import valid_managed_model_binding
from app.state import RunStatus
from app.task_control import lock_task
from app.video_setup_client import VideoSetupClient

# Reviewed Wan recipes before and after the 0.9.0 PyAV wheel replacement.
WAN_081_MANIFEST = "13014b57a58c515483d8528a1fc2cb81a39bb698e6962a8cc606081d13314386"
WAN_090_MANIFEST = "d45f97ac53a2eda86f2c4b0e4765e940bd653b246ec64b28bb05b69ee6f6b2cf"


def adopt(session, run, entry, path, runner, hardware, check):
    from app.model_download_job import Stopped

    observed = path.stat()
    relative = "models/store/" + entry.file.sha256
    report = runner.verify_model(
        {
            "run_id": run.id,
            "host_path": relative,
            "app_owned": True,
            "model_sha256": entry.file.sha256,
            "size_bytes": entry.file.size_bytes,
            "mtime": observed.st_mtime,
            "checkpoint_profile": entry.slot["profile"],
            "permissions": ["filesystem_read", "manage_models"],
        }
    )
    check()
    proof = report.get("checkpoint_profile") or {}
    if not (
        report.get("present")
        and report.get("regular_file")
        and not report.get("symlink")
        and report.get("matches_observation")
        and not report.get("error")
        and report.get("relative_path") == relative
        and report.get("sha256") == entry.file.sha256
        and report.get("size_bytes") == entry.file.size_bytes
        and proof.get("source") == "safetensors_descriptors"
        and proof.get("header_sha256") == entry.configuration_sha256
        and all(
            proof.get(k) == entry.slot[k]
            for k in ("profile", "runtime_profile", "role", "tensor_count", "schema_sha256")
        )
    ):
        raise ValueError("The downloaded video graph differs from its reviewed native checkpoint slot")
    catalog = VideoSetupClient(timeout=20).runtime_setup_catalog()
    check()
    managed = catalog.get("managed_video") or {}
    if catalog.get("manifest_sha256") != entry.setup_manifest_sha256 or managed.get("available") is not True:
        raise ValueError("The reviewed video engine and companions are not ready; inspect preparation")
    runtime = managed.get("managed_runtime") or {}
    if (
        runtime.get("profile") != entry.slot["runtime_profile"]
        or runtime.get("manifest_sha256") != entry.setup_manifest_sha256
    ):
        raise ValueError("The prepared video environment differs from its reviewed recipe")
    if not recommendation(entry, hardware)["fits"]:
        raise ValueError("The video hardware profile changed before registration")
    lock_task(session, run.task)
    check(commit=False)
    if (run.task.metadata_json.get("model_download") or {}).get("workload_accepted") is not True:
        raise ValueError("The fixed video workload and CPU offload need explicit acceptance")
    if run.task.metadata_json.get("stop_requested_at") or run.status != "running":
        raise Stopped("Video installation stopped before publication")
    if run.owner_id:
        owner = session.get(User, run.owner_id, populate_existing=True, with_for_update=True)
        if owner is None or not owner.enabled or not owner.is_admin:
            raise Stopped("Video installation administrator authority changed")
    current = path.stat()
    if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
        observed.st_dev,
        observed.st_ino,
        observed.st_size,
        observed.st_mtime_ns,
    ):
        raise ValueError("The verified video object changed before registration")
    file = session.scalar(select(ModelFile).where(ModelFile.relative_path == relative))
    if file is None:
        file = ModelFile(
            host_path=None,
            relative_path=relative,
            sha256=entry.file.sha256,
            filename=entry.filename,
            size_bytes=entry.file.size_bytes,
            mtime=report["mtime"],
            format="safetensors",
            category="video",
            family=entry.architecture,
            quantization=entry.quantization,
            capabilities=["video"],
            root_label="AI Station storage",
            availability="present",
            last_seen_at=utcnow(),
        )
        session.add(file)
        session.flush()
    elif (
        file.sha256 != entry.file.sha256
        or file.size_bytes != entry.file.size_bytes
        or abs(file.mtime - report["mtime"]) > 0.001
        or file.category != "video"
    ):
        raise ValueError("The registered video object changed; inspect it before replacing anything")
    binding = {
        "checkpoint_profile": entry.slot["profile"],
        "schema_sha256": entry.slot["schema_sha256"],
        "managed_runtime": dict(runtime),
        "cpu_offload": True,
        "workload_accepted": True,
        "ram_mib": 11264,
        "minimum_physical_ram_mib": 24576,
        "minimum_vram_mib": 12288,
        "width": 1280,
        "height": 704,
        "minimum_steps": 20,
        "maximum_frames": 81,
    }
    definition = session.scalar(
        select(ModelDefinition)
        .where(ModelDefinition.file_id == file.id, ModelDefinition.binding_key.is_(None))
        .with_for_update()
    )
    if definition is not None:
        video = definition.metadata_json.get("video")
        if (
            definition.category != "video"
            or not isinstance(video, dict)
            or video.get("sha256") != file.sha256
        ):
            raise ValueError("This checkpoint already has a different video runtime binding")
        previous = video.get("binding")
        if previous != binding:
            # Only a freshly reviewed/adopted 0.9.0 engine may replace the known
            # 0.8.1 binding on the same verified file/graph and workload. Never
            # alias old native receipts or rewrite frozen Runs and artifacts.
            if not (
                isinstance(previous, dict)
                and valid_managed_model_binding(previous, PROFILE)
                and previous["managed_runtime"]["manifest_sha256"] == WAN_081_MANIFEST
                and valid_managed_model_binding(binding, PROFILE)
                and runtime["manifest_sha256"] == WAN_090_MANIFEST
                and {**previous, "managed_runtime": runtime} == binding
            ):
                raise ValueError("This checkpoint already has a different video runtime binding")
            definition.metadata_json = {
                **definition.metadata_json,
                "video": {**video, "binding": binding},
                "native_checkpoint": proof,
                "locally_qualified": False,
            }
            definition.status = "registered"
            definition.last_verify_run_id = run.id
    if definition is None:
        definition = ModelDefinition(
            name=entry.name,
            file_id=file.id,
            category="video",
            family=entry.architecture,
            capabilities=["generate", "animate", "film"],
            status="registered",
            last_verify_run_id=run.id,
            metadata_json={
                "video": {"sha256": entry.file.sha256, "binding": binding},
                "source": entry.model_dump(mode="json"),
                "native_checkpoint": proof,
                "locally_qualified": False,
            },
        )
        session.add(definition)
        session.flush()
    result = {
        "model_file_id": file.id,
        "definition_id": definition.id,
        "capability": "video",
        "relative_path": relative,
        "sha256": entry.file.sha256,
        "source_revision": entry.revision,
        "source_url": entry.source_url,
        "native_checkpoint": proof,
        "binding": binding,
        "ready_to_try": True,
        "locally_qualified": False,
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json") as receipt:
        json.dump(result, receipt)
        receipt.flush()
        register_file(
            session,
            source=Path(receipt.name),
            artifact_type="json",
            mime_type="application/json",
            original_filename="video-model-preparation.json",
            run_id=run.id,
            metadata={"video_model_preparation": True, "model_file_id": file.id},
        )
    run.metadata_json = {
        **run.metadata_json,
        "model_file_id": file.id,
        "definition_id": definition.id,
        "model_download": {
            "phase": "files_verified",
            "received_bytes": entry.file.size_bytes,
            "expected_bytes": entry.file.size_bytes,
            "ready_to_try": True,
        },
    }
    append_event(session, run.id, "model.download.verified", result)
    run.summary = "Video checkpoint and complete native engine verified; ready to try in Video."
    transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed")
    return "done"
