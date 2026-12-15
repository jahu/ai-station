from uuid import uuid4

from app.db import control_session_factory
from app.models import Run
from app.runner_client import RunnerClient
from app.video_swap import SwapExecutor
from test_account_private_api import accounts as accounts
from test_account_private_api import private_app as private_app
from test_account_private_api import upload
from test_avatar_adaptation import movie


def test_private_queued_swap_and_retries(accounts, monkeypatch):
    owner, alice, bob = accounts
    ready = {"available": True, "eligible_gpu_indices": [7], "managed_runtime": {"profile": "test"}}

    def inspect(self, method, path):
        assert (method, path) == ("GET", "/v1/video-swap/capabilities")
        return ready

    monkeypatch.setattr(RunnerClient, "request", inspect)
    portrait, _ = upload(alice, "green")
    clip = alice.post("/api/video/uploads", files={"file": ("input.mp4", movie(), "video/mp4")})
    assert clip.status_code < 300, clip.text
    data = {
        "client_request_id": str(uuid4()),
        "image_artifact_id": portrait,
        "video_artifact_id": clip.json()["id"],
    }
    path = "/api/video-swap/runs"
    assert bob.post(path, json=data).status_code == 422
    assert alice.post(path, json={**data, "voice_artifact_id": portrait}).status_code == 422
    assert alice.post(path, json={**data, "argv": ["true"]}).status_code == 422
    ready["available"] = False
    assert alice.post(path, json=data).status_code == 409
    ready["available"] = True
    result = alice.post(path, json=data)
    assert result.status_code == 202, result.text
    run = result.json()["run"]
    assert run["status"] == "queued" and run["requested_gpu"] == "auto"
    assert run["parameters"]["voice"] is None
    assert alice.post(path, json=data).json()["run"]["id"] == run["id"]
    assert alice.post(path, json={**data, "voice_artifact_id": portrait}).status_code == 409
    assert bob.get(path).json() == owner.get(path).json() == []
    assert len(alice.get(path).json()) == 1
    with control_session_factory()() as session:
        row = session.get(Run, run["id"])
        executor = SwapExecutor()
        executor.validate_inputs(session, row)
        executor.on_inspection(session, row, {"stdout": 'noise\n{"swap_phase":"faces","frames":15}'})
        assert row.metadata_json["swap_frames"] == 15
    assert alice.post("/api/runs/" + run["id"] + "/cancel").status_code == 200
    assert alice.get(path).json()[0]["run"]["status"] == "canceled"


def test_swap_rechecks_worker_permissions_and_memory_before_dispatch():
    from types import SimpleNamespace

    import pytest
    from app.permissions import PermissionDenied

    executor = SwapExecutor()
    run = SimpleNamespace(effective_permissions=["filesystem_read"], requested_resources={})
    with pytest.raises(PermissionDenied, match="workspace_write"):
        executor._start(None, run, "0", None)
    run.effective_permissions.append("workspace_write")
    with pytest.raises(ValueError, match="RAM reservation"):
        executor._start(None, run, "0", None)
