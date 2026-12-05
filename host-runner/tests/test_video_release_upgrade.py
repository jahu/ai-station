"""Released recipe identities and synthetic on-disk recovery; no SDK, weights or GPU."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from ai_station_runner import runtime_install, svi_environment, svi_prepare, video_environment, video_prepare
from fastapi import HTTPException


@pytest.mark.parametrize(
    ("environment", "setup", "namespace", "legacy_manifest", "current_manifest"),
    [
        (
            video_environment,
            video_prepare,
            "video-environments",
            "13014b57a58c515483d8528a1fc2cb81a39bb698e6962a8cc606081d13314386",
            "d45f97ac53a2eda86f2c4b0e4765e940bd653b246ec64b28bb05b69ee6f6b2cf",
        ),
        (
            svi_environment,
            svi_prepare,
            "svi-environments",
            "89d977557bd3d7fd5d1f7251522f5ac8b5dabb32c4ac02d45bdebe8b43f83663",
            "66cf5d8cb46ade44ccf220ad0c2e53c9cfef97cfa208559db30ae16e7344a673",
        ),
    ],
)
def test_081_receipts_require_fresh_090_preparation(
    tmp_path, monkeypatch, environment, setup, namespace, legacy_manifest, current_manifest
):
    # Fingerprints computed from the checked-in 0.8.1 (170b9b25) and 0.9.0 JSON.
    frozen = environment.recipe()
    assert environment.fingerprint(frozen) == current_manifest
    runtime = tmp_path / "runtime"
    storage = runtime / namespace
    identities = environment.directory(tmp_path, f"runtime/{namespace}/identities")
    settings = SimpleNamespace(host_data_dir=lambda: tmp_path)
    monkeypatch.setattr(runtime_install, "get_settings", lambda: settings)
    monkeypatch.setattr(setup, "get_settings", lambda: settings)
    monkeypatch.setattr(setup, "scope_prefix", lambda *_: ["fake-scope"])
    monkeypatch.setattr(
        setup, "catalog", lambda: {"manifest_sha256": current_manifest, "installation_available": True}
    )

    # The real resolver still checks the exact receipt and contained interpreter.
    # The profile-specific source and model checks use fixtures in the environment suites.
    monkeypatch.setattr(environment, "model_paths", lambda *_: {})
    if environment is svi_environment:
        monkeypatch.setattr(environment, "verify_sources", lambda *_: {})
    else:
        monkeypatch.setattr(environment, "verify_source", lambda path, _: path)

    def receipt(operation, manifest):
        observation = {
            "profile": environment.PROFILE,
            "manifest_sha256": manifest,
            "operation_id": str(operation),
        }
        folder = environment.directory(storage, f"{manifest}/{operation}")
        binary = environment.directory(folder, "python/bin") / "python3.12"
        binary.touch(mode=0o700)
        (environment.directory(folder, "venv/bin") / "python").symlink_to(binary)
        runtime_install.atomic_json(
            folder,
            "ready.json",
            {
                **observation,
                "relative_path": folder.relative_to(tmp_path).as_posix(),
                "environment_prepared": True,
            },
        )
        return observation, folder / "ready.json"

    old, old_receipt = receipt(uuid4(), legacy_manifest)
    original_bytes = old_receipt.read_bytes()
    opaque = environment.public_observation(old)
    mapping = opaque["environment_id"] + ".json"
    runtime_install.atomic_json(identities, mapping, old)
    runtime_install.atomic_json(storage, "active.json", old)
    with pytest.raises(ValueError, match="differs from the reviewed recipe"):
        environment.resolve_public(tmp_path, opaque)

    processes = {}

    class Manager:
        def start(self, **args):
            processes[args["run_id"]] = dict(executor=args["executor"], status="running", alive=True)

        def inspect(self, identity, **offsets):
            from ai_station_runner.processes import ProcessNotOwned

            if identity not in processes:
                raise ProcessNotOwned(identity)
            return processes[identity].copy()

    manager = Manager()
    request = setup.Preparation(
        profile=environment.PROFILE,
        manifest_sha256=legacy_manifest,
        run_id=uuid4(),
        permissions=sorted(setup.PERMISSIONS),
        deadline_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    with pytest.raises(HTTPException) as stale:
        setup.start(manager, request)
    assert stale.value.status_code == 409 and not processes
    new_request = request.model_copy(update={"manifest_sha256": current_manifest})
    started = setup.start(manager, new_request)
    assert started["status"] == "running"
    new, _ = receipt(new_request.run_id, current_manifest)
    processes[str(new_request.run_id)].update(status="exited", alive=False, exit_code=0)
    adopted = setup.adopt(manager, new_request.run_id, new_request)
    assert adopted["environment_prepared"] is True
    assert adopted[setup.controller().name + "_inference_tested_now"] is False
    assert environment.read_json(storage / "active.json") == new
    assert environment.resolve_public(tmp_path, environment.public_observation(new))["observation"] == new
    assert old_receipt.read_bytes() == original_bytes
    assert environment.read_json(identities / mapping) == old
    with pytest.raises(ValueError, match="differs from the reviewed recipe"):
        environment.resolve_public(tmp_path, opaque)
