import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from ai_station_runner import live_api, runner_platform
from ai_station_runner.live_contract import LiveRequest
from ai_station_runner.processes import ProcessManager
from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


@pytest.fixture
def native(tmp_path, monkeypatch):
    (tmp_path / "runtime").mkdir(mode=0o700)
    monkeypatch.setattr(live_api, "get_settings", lambda: SimpleNamespace(host_data_dir=lambda: tmp_path))
    monkeypatch.setattr(live_api.runtime_install, "get_settings", live_api.get_settings)
    monkeypatch.setattr(live_api, "scope_prefix", lambda *args: [])
    ready = {
        "available": True,
        "eligible_gpu_indices": [3, 7],
        "managed_runtime": {
            "profile": "live-identity-linux-x86-64-python312-v1",
            "manifest_sha256": "a" * 64,
            "environment_id": "b" * 64,
        },
    }
    monkeypatch.setattr(live_api, "capabilities", lambda: ready)
    manager = ProcessManager(tmp_path, grace_seconds=0.05)
    original = manager.start
    launches = []

    def fake_inference(**kwargs):
        launches.append(kwargs)
        return original(**{**kwargs, "argv": [sys.executable, "-c", "import time;time.sleep(30)"]})

    monkeypatch.setattr(manager, "start", fake_inference)
    body = LiveRequest(
        run_id=uuid4(),
        managed_runtime=ready["managed_runtime"],
        image={"relative_path": "artifacts/face.jpg", "size_bytes": 3, "sha256": "c" * 64},
        gpus=[3],
        seed=42,
        deadline_at=time.time() + 60,
        permissions=["filesystem_read", "workspace_write"],
    )
    yield manager, body, launches
    manager.shutdown()


def test_lost_start_reply_adopts_same_owned_process_and_immutable_request(native):
    manager, body, launches = native
    first = live_api.start(manager, body)
    second = live_api.start(manager, body)
    assert second["pid"] == first["pid"] and len(launches) == 1
    assert launches[0]["executor"] == "live_identity"
    assert "ai_station_runner.live_job" in launches[0]["argv"]
    assert not {"HF_TOKEN", "OPENAI_API_KEY"} & launches[0]["env"].keys()
    with pytest.raises(HTTPException) as changed:
        live_api.start(manager, body.model_copy(update={"seed": 43}))
    assert changed.value.status_code == 409 and len(launches) == 1
    stopped = live_api.cancel(manager, body.run_id)
    assert stopped["status"] == "canceled" and not stopped["alive"]
    with pytest.raises(HTTPException):
        live_api.start(manager, body)


def test_stop_before_dispatch_fences_a_late_start(native):
    manager, body, launches = native
    result = live_api.cancel(manager, body.run_id)
    assert result["status"] == "canceled"
    with pytest.raises(HTTPException) as stopped:
        live_api.start(manager, body)
    assert stopped.value.status_code == 409 and launches == []


def test_live_stop_cannot_signal_a_different_executor(native):
    manager, body, launches = native
    manager.start(run_id=str(body.run_id), executor="unrelated", argv=["ignored"], cwd=manager.data_dir)
    with pytest.raises(HTTPException) as error:
        live_api.cancel(manager, body.run_id)
    assert error.value.status_code == 409
    assert manager.inspect(str(body.run_id))["alive"]


@pytest.mark.parametrize("platform", ["linux", "darwin", "unknown"])
def test_platform_dependency_supports_duplex_connections_without_bypassing_admission(monkeypatch, platform):
    app = FastAPI(dependencies=[Depends(runner_platform.require_qualified_operation)])

    @app.websocket("/v1/live/{identity}/stream")
    async def live(websocket: WebSocket, identity: str):
        await websocket.accept()
        await websocket.send_text("admitted")
        await websocket.close()

    monkeypatch.setattr(runner_platform, "sys", SimpleNamespace(platform=platform))
    with TestClient(app) as client:
        if platform == "linux":
            with client.websocket_connect("/v1/live/test/stream") as connection:
                assert connection.receive_text() == "admitted"
        else:
            with pytest.raises(WebSocketDisconnect) as blocked:
                with client.websocket_connect("/v1/live/test/stream"):
                    pytest.fail("Unqualified platform reached live transport")
            assert blocked.value.code == 1008


def test_video_swap_dispatch_is_closed_owned_and_cancelable(native):
    from ai_station_runner.video_swap_contract import SwapRequest

    manager, live, launches = native
    fields = dict(
        run_id=live.run_id,
        managed_runtime=live.managed_runtime,
        image=live.image,
        seed=1,
        video={"relative_path": "artifacts/test.mov", "size_bytes": 100, "sha256": "d" * 64},
        gpu=3,
        permissions=live.permissions,
        ram_mib=12288,
    )
    for change in (
        {"argv": ["true"]},
        {"permissions": ["workspace_write"]},
        {"ram_mib": 1024},
        {"video": {**fields["video"], "relative_path": "artifacts/../test.mov"}},
    ):
        with pytest.raises(ValueError):
            SwapRequest(**{**fields, **change})
    body = SwapRequest(**fields)
    first = live_api.start(manager, body)
    assert live_api.start(manager, body)["pid"] == first["pid"] and len(launches) == 1
    assert "ai_station_runner.video_swap_job" in launches[0]["argv"]
    with pytest.raises(HTTPException):
        live_api.cancel(manager, body.run_id)
    assert live_api.cancel(manager, body.run_id, swap=True)["status"] == "canceled"
    for identity in (body.run_id, uuid4()):
        live_api.cancel(manager, identity, swap=True)
        with pytest.raises(HTTPException):
            live_api.start(manager, body.model_copy(update={"run_id": identity}))
    assert len(launches) == 1


def test_conversation_recovery_stops_exact_group_and_rejects_replaced_weights(native, monkeypatch):
    manager, original, launches = native
    runtime = original.managed_runtime.model_copy(
        update={"profile": "live-portrait-linux-x86-64-python312-v1"}
    )
    request = LiveRequest.model_validate(
        {
            **original.model_dump(),
            "mode": "conversation",
            "managed_runtime": runtime,
            "ram_mib": 16384,
            "speech_identity": "d" * 64,
            "voice": {**original.image.model_dump(), "relative_path": "uploads/voice.wav"},
        }
    )
    ready = dict(
        available=True,
        eligible_gpu_indices=[3],
        managed_runtime=runtime.model_dump(),
        speech_identity="e" * 64,
    )
    monkeypatch.setattr(live_api, "capabilities", lambda mode: ready)
    monkeypatch.setattr(live_api.avatar_runtime, "options", lambda settings: {"voice_python": "configured"})
    with pytest.raises(HTTPException) as changed:
        live_api.start(manager, request)
    assert changed.value.status_code == 409 and not launches
    ready["speech_identity"] = request.speech_identity
    first = live_api.start(manager, request)
    assert live_api.start(manager, request)["pid"] == first["pid"] and len(launches) == 1
    assert "AI_STATION_LIVE_SPEECH" in launches[0]["env"]
    assert not live_api.cancel(manager, request.run_id)["alive"]
    with pytest.raises(HTTPException):
        live_api.start(manager, request)


def test_mic_camera_dispatch_recovery_never_restarts_capture(native, monkeypatch):
    manager, original, launches = native
    runtime = original.managed_runtime.model_copy(
        update={"profile": "live-portrait-linux-x86-64-python312-v1"}
    )
    request = LiveRequest.model_validate(
        {
            **original.model_dump(),
            "mode": "mic_avatar",
            "managed_runtime": runtime,
            "renderer": "liveportrait-mic",
            "meeting_camera": "v4l2",
            "speech_identity": "d" * 64,
        }
    )
    settings = live_api.get_settings()
    settings.avatar_speech_models = "expressions"
    monkeypatch.setattr(live_api, "get_settings", lambda: settings)
    ready = dict(
        available=True,
        eligible_gpu_indices=[3],
        managed_runtime=runtime.model_dump(),
        speech_identity=request.speech_identity,
        renderer=request.renderer,
        meeting_camera="pipewire",
    )
    monkeypatch.setattr(live_api, "capabilities", lambda mode: ready)
    with pytest.raises(HTTPException):
        live_api.start(manager, request)
    ready["meeting_camera"] = "v4l2"
    first = live_api.start(manager, request)
    assert live_api.start(manager, request)["pid"] == first["pid"] and len(launches) == 1
    assert launches[0]["env"]["AI_STATION_LIVE_SPEECH"] == '{"root": "expressions"}'
    assert not live_api.cancel(manager, request.run_id)["alive"]
    with pytest.raises(HTTPException):
        live_api.start(manager, request)
