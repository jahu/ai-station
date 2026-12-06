import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest
from app.api import app
from test_account_private_api import accounts as accounts
from test_account_private_api import private_app as private_app
from test_assistant_controller import drain, finish, tool
from test_assistant_controller import model as model
from test_assistant_react_workflow import action as react_action
from test_assistant_react_workflow import react_model as react_model
from test_assistant_web_source_bindings import URL as RESEARCH_URL
from test_assistant_web_source_bindings import web as web
from test_audio import audio_bridge as audio_bridge
from test_audio import reference as speech_reference
from test_avatars import avatar_bridge as avatar_bridge
from test_conversation_effects import cpu_film_bridge as cpu_film_bridge
from test_conversation_effects import film_bridge as film_bridge
from test_conversation_effects import mix_bridge as mix_bridge
from test_conversation_effects import sound_bridge as sound_bridge
from test_hub_music_installation import music_bridge as registered_music_bridge  # noqa: F401
from test_images import bridge as bridge
from test_images import png
from test_llama import managed as managed
from test_mcp_credentials import CREDENTIALS, PASSWORD, SETTINGS, browser, issue
from test_mcp_worker import SPORTS_CAR_REQUEST
from test_mcp_worker import sports_car_turn as sports_car_turn
from test_media_jobs import bridge as video_bridge  # noqa: F401
from test_media_language_workflows import translator as translator
from test_music import music_bridge as music_bridge
from test_projects import owned_runner as owned_runner
from test_projects import repository as repository
from test_python_data_agents import data_environment as data_environment
from test_svi_models import prepared as svi_prepared  # noqa: F401
from test_verified_image_edit import drain as drain_edits
from test_verified_image_edit import edit_runtime as edit_runtime
from test_vision import vision_runtime as vision_runtime
from test_whole_avatar_jobs import bridge as whole_avatar_bridge  # noqa: F401
from test_whole_avatars import sources as sources


async def stage_download_via_asgi(**args):
    import httpx
    from mcp_artifact_download import download_original

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        return await download_original(client, **args)


def test_mcp_transport_rejects_cookie_fallback_origins_and_revoked_tokens():
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    assert client.post("/mcp", json={}).status_code == 401
    assert client.post("/mcp/", json={}, follow_redirects=False).status_code == 401
    token = {"Authorization": f"Bearer {grant['token']}"}
    assert client.post("/mcp", json={}, headers={**token, "Host": "untrusted.example"}).status_code == 400
    assert client.get("/mcp/artifacts/malformed", headers={"Host": "untrusted.example"}).status_code == 400
    assert (
        client.post("/mcp", json={}, headers={**token, "Origin": "https://untrusted.example"}).status_code
        == 403
    )
    assert client.get("/mcp", headers={**token, "Origin": "null"}).status_code == 403
    client.delete(f"{CREDENTIALS}/{grant['credential']['id']}").raise_for_status()
    assert client.post("/mcp", json={}, headers=token).status_code == 401


@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
@pytest.mark.parametrize(
    "missing_module", ["mcp.server.streamable_http_manager", "app.mcp_protocol"], ids=["sdk", "protocol"]
)
def test_control_plane_starts_when_an_mcp_import_is_unavailable(monkeypatch, enabled, missing_module):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sys

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": enabled}).raise_for_status()
    grant = issue(client)
    headers = {
        "Authorization": f"Bearer {grant['token']}",
        "Accept": "application/json, text/event-stream",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "clientInfo": {"name": "recovery fixture", "version": "1"},
            "capabilities": {},
        },
    }

    with monkeypatch.context() as broken:
        broken.setitem(sys.modules, missing_module, None)
        with client:
            settings = client.get(SETTINGS).raise_for_status().json()
            assert settings["enabled"] is enabled and not settings["operational"]
            assert settings["loopback_endpoint_available"] and not settings["loopback_operational"]
            assert settings["credentials"] == [grant["credential"]]
            conversation = (
                client.post("/api/chat/conversations", json={"title": "Browser fixture", "model": "fixture"})
                .raise_for_status()
                .json()
            )
            if not enabled:
                assert client.post("/mcp", headers=headers, json=initialize).status_code == 401
                client.put(SETTINGS, json={"enabled": True}).raise_for_status()
            unavailable = client.post("/mcp", headers=headers, json=initialize)
            assert unavailable.status_code == 503
            assert unavailable.json() == {
                "detail": "The installed control plane is missing the MCP transport"
            }

    replacement = browser()
    replacement.cookies.update(client.cookies)
    with replacement:
        operational = replacement.get(SETTINGS).raise_for_status().json()
        assert operational["enabled"] and operational["operational"]
        assert operational["loopback_operational"]
        assert operational["credentials"] == [grant["credential"]]
        conversations = replacement.get("/api/chat/conversations").raise_for_status().json()
        assert any(row["id"] == conversation["id"] for row in conversations)
        response = replacement.post("/mcp", headers=headers, json=initialize).raise_for_status()
        result = json.loads(
            next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        )
        assert result["result"]["protocolVersion"] == "2025-11-25"


def test_mcp_rate_limit_is_per_integration_and_inflight_slots_are_returned():
    from app.mcp_limits import Admission
    from fastapi import HTTPException

    now = 60.0
    budget = Admission(max_requests=2, max_inflight=1, clock=lambda: now)
    with budget.slot("first", download=True):
        with pytest.raises(HTTPException) as concurrent:
            with budget.slot("first"):
                pass
        assert concurrent.value.status_code == 429
        with budget.slot("second"):
            pass
    with budget.slot("first"):
        pass
    with pytest.raises(HTTPException) as throttled:
        with budget.slot("first"):
            pass
    assert throttled.value.status_code == 429
    now = 121.0
    with budget.slot("first"):
        pass


def test_downloads_leave_one_global_protocol_slot_with_the_shared_total_cap():
    from contextlib import ExitStack

    from app.mcp_limits import Admission
    from fastapi import HTTPException

    budget = Admission()
    with ExitStack() as downloads:
        for _ in range(7):
            downloads.enter_context(budget.slot("first", download=True))
        with pytest.raises(HTTPException) as integration_limited, budget.slot("first", download=True):
            pytest.fail("Admission exceeded the integration's download limit")
        assert integration_limited.value.status_code == 429
        for index in range(24):
            downloads.enter_context(budget.slot(f"download-{index}", download=True))
        with pytest.raises(HTTPException) as file_limited, budget.slot("waiting", download=True):
            pytest.fail("Admission exceeded the download limit")
        assert file_limited.value.status_code == 429
        assert file_limited.value.headers == {"Retry-After": "1"}
        with budget.slot("first"):
            assert budget.total_active == 32
            with pytest.raises(HTTPException) as request_limited, budget.slot("waiting"):
                pytest.fail("Admission exceeded the shared limit")
            assert request_limited.value.status_code == 429
    assert budget.total_active == 0
    with budget.slot("waiting", download=True):
        assert budget.total_active == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_transfer", [False, True], ids=["finish", "disconnect"])
async def test_slow_download_leaves_capacity_for_operation_status_and_metadata(
    tmp_path, monkeypatch, cancel_transfer
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import suppress

    import httpx
    import httpx2
    from app.artifacts import register_file
    from app.mcp_limits import Admission
    from app.mcp_operations import integration_session
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp_artifact_download import download_original

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator)["token"]
    source = tmp_path / "polling-fixture.txt"
    original = b"A synthetic Library file for the held response.\n"
    source.write_bytes(original)
    with integration_session(app, token, write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id

    budget = Admission(max_inflight=2)
    monkeypatch.setattr(app.state, "mcp_admission", budget)
    release, body_started = asyncio.Event(), asyncio.Event()
    path = f"/mcp/artifacts/{artifact_id}"

    async def hold_range_body(scope, receive, send):
        held = scope.get("path") == path and (b"range", b"bytes=0-3") in scope["headers"]

        async def respond(message):
            if held and message["type"] == "http.response.body":
                body_started.set()
                await release.wait()
            await send(message)

        await app(scope, receive, respond)

    origin = "http://127.0.0.1:8765"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=hold_range_body), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(f"{origin}/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat", {"message": "Fixture work", "preferences": {"model": "fixture"}}
        )
        assert not accepted.is_error, accepted.structured_content
        operation_id = accepted.structured_content["operation_id"]
        download_url = f"{origin}{path}"
        held = asyncio.create_task(http.get(download_url, headers={"Range": "bytes=0-3"}))
        prefix = None

        def release_held():
            if not release.is_set() and cancel_transfer:
                held.cancel()
            release.set()

        try:
            await asyncio.wait_for(body_started.wait(), timeout=3)
            assert budget.total_active == 1
            limited = await http.get(download_url)
            assert limited.status_code == 429 and limited.headers["retry-after"] == "1"
            status = await sdk.call_tool("get_status", {"operation_id": operation_id})
            assert not status.is_error and status.structured_content["status"] == "queued"
            link = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id, "delivery": "download"})
            assert not link.is_error and link.structured_content["download_url"] == download_url
            assert budget.total_active == 1
            statuses = []
            staged = tmp_path / "staged"
            staged.mkdir(mode=0o700)

            async def forward(request):
                response = await http.get(str(request.url), headers=dict(request.headers))
                statuses.append(response.status_code)
                if statuses == [429]:
                    release_held()
                return httpx.Response(
                    response.status_code, headers=response.headers, content=response.content
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(forward)) as helper:
                result = await asyncio.wait_for(
                    download_original(
                        helper,
                        endpoint=f"{origin}/mcp",
                        token=token,
                        directory=staged,
                        artifact_id=artifact_id,
                        size_bytes=link.structured_content["size_bytes"],
                        sha256=link.structured_content["sha256"],
                    ),
                    timeout=5,
                )
            assert statuses == [429, 200]
            assert result.read_bytes() == original
        finally:
            release_held()
            with suppress(asyncio.CancelledError):
                prefix = await asyncio.wait_for(held, timeout=3)
        if cancel_transfer:
            assert held.cancelled()
        else:
            assert prefix is not None and prefix.status_code == 206 and prefix.content == original[:4]
        assert budget.total_active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["disconnect", "send-error", "stalled-send"])
@pytest.mark.parametrize("requested_range", [False, True], ids=["full", "range"])
async def test_interrupted_original_releases_admission_and_resumes_from_accepted_bytes(
    tmp_path, monkeypatch, caplog, ending, requested_range
):
    import anyio
    import httpx2
    from app import mcp_http
    from app.artifacts import register_file
    from app.mcp_limits import Admission
    from app.mcp_operations import integration_session
    from starlette.responses import FileResponse

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    source = tmp_path / "synthetic.txt"
    first_bytes = b"a" * FileResponse.chunk_size
    original = first_bytes + b"Remainder of the synthetic Library document.\n"
    source.write_bytes(original)
    sha256 = hashlib.sha256(original).hexdigest()
    with integration_session(app, token, write=True) as (session, _, _):
        artifact_id = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        ).id

    admission = Admission(max_inflight=2)
    monkeypatch.setattr(app.state, "mcp_admission", admission)
    if ending == "stalled-send":
        monkeypatch.setattr(mcp_http, "ARTIFACT_SEND_TIMEOUT", 0.15, raising=False)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    blocked, disconnected, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    prefix = bytearray()
    starts = []
    files = []
    open_file = anyio.open_file

    async def track_file(*args, **kwargs):
        handle = await open_file(*args, **kwargs)
        files.append(handle)
        return handle

    monkeypatch.setattr(anyio, "open_file", track_file)

    async def interrupted_response(scope, _receive, _send):
        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                starts.append(message)
            elif message["type"] == "http.response.body":
                if prefix:
                    blocked.set()
                    if ending == "send-error":
                        raise BrokenPipeError("Fixture client closed while receiving the file")
                    await release.wait()
                prefix.extend(message["body"])

        await app(scope, receive, send)
        raise httpx2.ReadError("Fixture stopped receiving the original before completion")

    origin = "http://127.0.0.1:8765"
    url = f"{origin}/mcp/artifacts/{artifact_id}"
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=interrupted_response), headers=headers
        ) as client,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as retry,
    ):
        initial_headers = {"Range": "bytes=0-"} if requested_range else {}
        pending = asyncio.create_task(client.get(url, headers=initial_headers))
        try:
            await asyncio.wait_for(blocked.wait(), timeout=3)
            if ending == "disconnect":
                assert admission.total_downloads == 1
                disconnected.set()
            with pytest.raises(httpx2.ReadError, match="Fixture stopped receiving the original"):
                await asyncio.wait_for(asyncio.shield(pending), timeout=2)
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)

        assert admission.total_active == admission.total_downloads == 0
        [handle] = files
        assert handle.wrapped.closed
        assert bytes(prefix) == first_bytes
        [start] = starts
        assert start["status"] == (206 if requested_range else 200)
        sent = dict(start["headers"])
        etag = sent[b"etag"].decode("ascii")
        correlation = sent[b"x-request-id"].decode("ascii")
        assert etag == f'"{sha256}"'
        [entry] = [
            record for record in caplog.records if record.message.startswith("mcp_artifact_interrupted ")
        ]
        assert json.loads(entry.message.partition(" ")[2]) == {
            "integration_id": grant["credential"]["id"],
            "correlation_id": correlation,
            "artifact_id": artifact_id,
            "reason": "send_timeout" if ending == "stalled-send" else "disconnected",
        }
        assert "Fixture client closed" not in caplog.text and token not in caplog.text

        resumed = await retry.get(url, headers={"Range": f"bytes={len(prefix)}-", "If-Range": etag})
        assert resumed.status_code == 206
        assert resumed.headers["content-range"] == f"bytes {len(prefix)}-{len(original) - 1}/{len(original)}"
        assert hashlib.sha256(prefix + resumed.content).hexdigest() == sha256
        assert admission.total_active == admission.total_downloads == 0


def test_mcp_bounds_inflight_authorization_across_protocol_and_downloads(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from uuid import uuid4

    from app import mcp_http, mcp_limits

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    valid = {"Authorization": f"Bearer {grant['token']}"}
    invalid = {"Authorization": f"Bearer ais_mcp_{'z' * 43}"}
    entered, release = Event(), Event()
    authorize = mcp_http.authorize

    def held_authorization(request):
        if request.headers.get("authorization") == invalid["Authorization"]:
            entered.set()
            assert release.wait(5), "Test authorization gate was not released"
        return authorize(request)

    monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_AUTHORIZATIONS", 1, raising=False)
    monkeypatch.setattr(app.state, "mcp_admission", mcp_limits.Admission())
    monkeypatch.setattr(mcp_http, "authorize", held_authorization)
    download_path = f"/mcp/artifacts/{uuid4()}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(browser().post, "/mcp", json={}, headers=invalid)
        try:
            assert entered.wait(5), "Test authorization never started"
            denied = client.get(download_path, headers=valid)
            assert denied.status_code == 429 and denied.headers["retry-after"] == "1"
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 401
    assert client.get(download_path, headers=valid).status_code == 404
    assert client.post("/mcp", json={}, headers=valid).status_code == 503


@pytest.mark.parametrize("boundary", ["protocol-authorization", "artifact-authorization", "artifact-lookup"])
def test_mcp_http_busy_lookup_returns_correlated_retry(monkeypatch, tmp_path, caplog, boundary):
    import sqlite3
    from uuid import UUID

    from app import mcp_operations, mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory
    from test_worker_database_busy import error

    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    headers = {"Authorization": f"Bearer {grant['token']}"}

    def busy(*_args, **_kwargs):
        raise error(sqlite3.SQLITE_BUSY)

    with browser() as client:
        if boundary == "protocol-authorization":
            method, path = "POST", "/mcp"
            request = {
                "headers": {**headers, "Accept": "application/json, text/event-stream"},
                "json": {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "fixture", "version": "1"},
                    },
                },
            }
        else:
            source = tmp_path / "retry.txt"
            expected = b"Isolated retry fixture\n"
            source.write_bytes(expected)
            with control_session_factory()() as session:
                artifact_id = register_file(
                    session,
                    source=source,
                    artifact_type="text",
                    mime_type="text/plain",
                    original_filename=source.name,
                    run_id=None,
                ).id
                session.commit()
            method, path = "GET", f"/mcp/artifacts/{artifact_id}"
            request = {"headers": headers}

        with monkeypatch.context() as patch:
            if boundary == "artifact-lookup":
                patch.setattr(mcp_transfer, "library_artifact", busy)
            else:
                patch.setattr(mcp_operations, "authenticate", busy)
            response = client.request(method, path, **request)

        assert response.status_code == 503
        assert response.headers["retry-after"] == "1"
        assert response.headers["cache-control"] == "no-store"
        request_id = response.headers["x-request-id"]
        assert str(UUID(request_id)) == request_id
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.json() == {"detail": "AI Station is saving changes. Please try again in a moment."}
        denial = {
            "correlation_id": request_id,
            "status_code": 503,
        }
        if boundary == "artifact-lookup":
            denial["integration_id"] = grant["credential"]["id"]
        assert [
            json.loads(message.removeprefix("mcp_http_denied "))
            for message in caplog.messages
            if message.startswith("mcp_http_denied ")
        ] == [denial]
        assert app.state.mcp_admission.authorizing == app.state.mcp_admission.total_active == 0

        recovered = client.request(method, path, **request).raise_for_status()
        assert recovered.status_code == 200
        if boundary == "protocol-authorization":
            reply = json.loads(
                next(line[6:] for line in recovered.text.splitlines() if line.startswith("data: "))
            )
            assert reply["result"]["serverInfo"]["name"] == "ai-station"
        else:
            assert recovered.content == expected
        assert recovered.headers["x-request-id"] != request_id


def test_recent_request_diagnostics_are_bounded_and_separated_by_token_revision(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.mcp_credentials import Integration
    from app.mcp_limits import RECENT_REQUEST_MAX_AGE, Admission

    now = 100.0
    admission = Admission(clock=lambda: now)
    revision = datetime(2026, 11, 28, tzinfo=UTC)
    retired = Integration(
        "fixture", None, "chat-first", frozenset(), revision - timedelta(hours=1), "Fixture"
    )
    current = Integration("fixture", None, "chat-first", frozenset(), revision, "Fixture")
    other = Integration("other", None, "chat-first", frozenset(), revision, "Other fixture")
    monkeypatch.setattr("app.mcp_limits.MAX_RECENT_REQUESTS", 2)
    admission.record_response(retired, "retired-first", "protocol", 200)
    admission.record_response(current, "current-request", "protocol", 200)
    admission.record_response(retired, "retired-late", "protocol", 200, tool_error=(403, "chat"))
    active = admission.recent_requests([("fixture", revision)])["fixture"]
    assert active["request_id"] == "current-request" and "tool_status_code" not in active
    old = admission.recent_requests([("fixture", retired.credential_revision)])["fixture"]
    assert (old["request_id"], old["http_status"], old["tool_status_code"]) == ("retired-late", 200, 403)
    admission.record_response(other, "other-request", "protocol", 503)
    assert admission.recent_requests([("fixture", revision)]) == {}
    assert admission.recent_requests([("other", revision)])["other"]["request_id"] == "other-request"
    now += RECENT_REQUEST_MAX_AGE
    assert admission.recent_requests([("other", revision)]) == {}


def test_private_https_requires_the_configured_socket_peer(monkeypatch):
    from app.config import clear_settings_cache
    from fastapi.testclient import TestClient

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    monkeypatch.setenv("AI_STATION_ACCESS_ORIGINS", "https://fixture.private.ts.net")
    monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", "172.20.0.1")
    clear_settings_cache()
    headers = {"Authorization": f"Bearer {grant['token']}", "X-Forwarded-Proto": "https"}

    def requester(peer):
        return TestClient(app, base_url="http://fixture.private.ts.net", client=(peer, 50001))

    assert requester("172.20.0.2").post("/mcp", headers=headers, json={}).status_code == 403
    assert requester("172.20.0.1").post("/mcp", headers=headers, json={}).status_code == 503
    different_port = {**headers, "Host": "fixture.private.ts.net:444"}
    assert requester("172.20.0.1").post("/mcp", headers=different_port, json={}).status_code == 400
    reported_https = TestClient(app, base_url="https://fixture.private.ts.net", client=("127.0.0.1", 50001))
    assert reported_https.post("/mcp", headers=headers, json={}).status_code == 403


@pytest.mark.asyncio
async def test_private_https_proxy_preserves_secure_artifact_urls(monkeypatch, tmp_path):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.artifacts import register_file
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(browser_client)
    origin = "https://fixture.private.ts.net"
    peer = "172.20.0.1"
    monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", peer)
    monkeypatch.setenv("AI_STATION_ACCESS_ORIGINS", origin)
    clear_settings_cache()
    sample = tmp_path / "fixture.txt"
    sample.write_bytes(b"Isolated proxy fixture\n")
    with control_session_factory()() as session:
        artifact_id = register_file(
            session,
            source=sample,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=sample.name,
            run_id=None,
        ).id
        session.commit()

    async def proxy(scope, receive, send):
        assert scope["scheme"] == "https"
        headers = [
            (name, value) for name, value in scope["headers"] if name not in {b"host", b"x-forwarded-proto"}
        ]
        headers.extend([(b"host", b"Fixture.Private.TS.Net:443"), (b"x-forwarded-proto", b"https")])
        await app({**scope, "scheme": "http", "client": (peer, 50001), "headers": headers}, receive, send)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=proxy),
            headers={"Authorization": f"Bearer {grant['token']}", "Origin": origin},
        ) as http,
        streamable_http_client(origin + "/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        assert (await sdk.initialize()).server_info.name == "ai-station"
        result = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id, "delivery": "download"})
        download = result.structured_content["download_url"]
        assert download == f"{origin}/mcp/artifacts/{artifact_id}"
        reply = await http.get(
            download, headers={"Range": "bytes=0-7", "Origin": "https://Fixture.Private.TS.Net:443"}
        )
        assert reply.status_code == 206 and reply.content == sample.read_bytes()[:8]
        assert reply.headers["cache-control"] == "private, no-store"
        unauthorized = await http.get(download, headers={"Authorization": ""})
        assert unauthorized.status_code == 401
        assert (await http.get(download, headers={"Origin": "https://unrelated.example"})).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["https", "forwarded"])
@pytest.mark.parametrize("phase", ["wait", "inline", "range"])
async def test_retired_private_endpoint_cannot_finish_an_inflight_response(monkeypatch, transport, phase):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from threading import Event
    from uuid import uuid4

    import httpx2
    from app import mcp_protocol, mcp_transfer
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from app.models import McpOperation, Run, Setting
    from app.private_ui_state import DEFAULT, KEY
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    origin = "https://station.private-fixture.ts.net"
    local_endpoint = "http://127.0.0.1:8765/mcp"
    peer = "172.20.0.1"
    with control_session_factory()() as session:
        policy = session.get(Setting, KEY)
        assert policy is not None
        policy.value = {
            **DEFAULT,
            "revision": 1,
            "enabled": True,
            "password_required": True,
            "origin": origin,
            "node_id": "fixture",
        }
        session.commit()

    async def proxy(scope, receive, send):
        assert scope["scheme"] == "https"
        headers = [*scope["headers"], (b"x-forwarded-proto", b"https")]
        await app({**scope, "scheme": "http", "client": (peer, 50001), "headers": headers}, receive, send)

    if transport == "forwarded":
        monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", peer)
        clear_settings_cache()

    reached, release = Event(), Event()
    wait_for_result = mcp_protocol.wait_for_result
    read_file = mcp_transfer._bounded_file
    range_response = mcp_transfer.ArtifactDownload.response

    def wait_at_boundary(value):
        reached.set()
        assert release.wait(5), "The private access fixture did not release the request"
        return value

    async def paused_wait(ctx, incoming, result, args, details):
        await asyncio.to_thread(wait_at_boundary, None)
        return await wait_for_result(ctx, incoming, result, args, details)

    def paused_inline(path):
        return wait_at_boundary(read_file(path))

    def paused_range(download):
        return wait_at_boundary(range_response(download))

    headers = {"Authorization": f"Bearer {grant['token']}"}
    generation = {
        "message": "Fixture queued work",
        "preferences": {"model": "fixture"},
        "idempotency_key": "test-private-origin",
    }
    record = b"An ordinary synthetic Library document.\n"
    sha256 = hashlib.sha256(record).hexdigest()
    range_headers = {"Range": "bytes=6-", "If-Range": f'"{sha256}"'}
    async with app.router.lifespan_context(app):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=proxy if transport == "forwarded" else app),
                headers={**headers, "Origin": origin},
            ) as http,
            streamable_http_client(origin + "/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            if phase == "wait":
                accepted = await sdk.call_tool("chat", generation)
                assert not accepted.is_error and accepted.structured_content["status"] == "queued"
                args = {"operation_id": accepted.structured_content["operation_id"]}
            else:
                uploaded = await sdk.call_tool(
                    "upload_artifact",
                    {
                        "filename": "fixture.txt",
                        "kind": "document",
                        "data_base64": base64.b64encode(record).decode(),
                    },
                )
                assert not uploaded.is_error
                args = {"artifact_id": uploaded.structured_content["id"]}
                download_url = uploaded.structured_content["download_url"]
            with monkeypatch.context() as patch:
                if phase == "wait":
                    patch.setattr(mcp_protocol, "wait_for_result", paused_wait)
                    pending = asyncio.create_task(
                        sdk.call_tool("wait_for_result", {**args, "wait_seconds": 0.1})
                    )
                elif phase == "inline":
                    patch.setattr(mcp_transfer, "_bounded_file", paused_inline)
                    pending = asyncio.create_task(sdk.call_tool("get_artifact", args))
                else:
                    patch.setattr(mcp_transfer.ArtifactDownload, "response", paused_range)
                    pending = asyncio.create_task(http.get(download_url, headers=range_headers))
                try:
                    assert await asyncio.to_thread(reached.wait, 3)
                    response = await asyncio.to_thread(
                        operator.post,
                        "/api/private-access",
                        json={
                            "operation": "disable",
                            "expected_revision": 1,
                            "client_request_id": str(uuid4()),
                        },
                    )
                    assert response.status_code == 202, response.text
                    disable_run_id = response.json()["id"]
                finally:
                    release.set()
                    result = await asyncio.wait_for(pending, timeout=5)

            if phase == "range":
                assert result.status_code == 400
                assert result.json() == {"detail": "Invalid MCP Host header"}
                assert "etag" not in result.headers and "content-range" not in result.headers
                assert result.headers["cache-control"] == "no-store" and result.headers["x-request-id"]
            else:
                assert result.is_error and result.structured_content == {
                    "error": "Invalid MCP Host header",
                    "status_code": 400,
                }
                assert len(result.content) == 1 and isinstance(result.content[0], types.TextContent)
            assert (await http.get(origin + "/mcp")).status_code == 400

        async with (
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            streamable_http_client(local_endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            if phase == "wait":
                status = await sdk.call_tool("get_status", args)
                assert not status.is_error and status.structured_content["status"] == "queued"
                replayed = await sdk.call_tool("chat", generation)
                assert (
                    not replayed.is_error
                    and replayed.structured_content["operation_id"] == args["operation_id"]
                )
            else:
                recovered = await sdk.call_tool("get_artifact", args)
                assert not recovered.is_error and recovered.structured_content["sha256"] == sha256
                new_url = recovered.structured_content["download_url"]
                assert new_url == f"{local_endpoint}/artifacts/{args['artifact_id']}"
                response = await http.get(new_url, headers=range_headers)
                assert response.status_code == 206 and response.content == record[6:]

    with control_session_factory()() as session:
        assert session.get(Run, disable_run_id).status == "queued"
        if phase == "wait":
            [saved] = session.scalars(select(McpOperation))
            assert saved.id == args["operation_id"] and session.get(Run, saved.run_id).status == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize("access_source", ["managed", "manual-default-port"])
async def test_private_https_settings_reports_the_viewed_endpoint_for_a_named_account(
    private_app, monkeypatch, access_source
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from app.models import Setting
    from app.private_ui_state import DEFAULT, KEY
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_account_private_api import PASSWORD as ACCOUNT_PASSWORD

    origin = "https://station.fixture-tailnet.ts.net"
    endpoint = origin + "/mcp"
    peer = "172.20.0.1"
    account = {"username": "Owner", "password": ACCOUNT_PASSWORD}
    record = b"An isolated private HTTPS Library file."

    async def proxy(scope, receive, send):
        assert scope["scheme"] == "https"
        headers = [(key, value) for key, value in scope["headers"] if key != b"x-forwarded-proto"]
        headers.append((b"x-forwarded-proto", b"https"))
        await private_app(
            {**scope, "scheme": "http", "client": (peer, 50001), "headers": headers}, receive, send
        )

    monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", "172.20.0.2")
    clear_settings_cache()
    async with (
        private_app.router.lifespan_context(private_app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=private_app), base_url="http://127.0.0.1:8765"
        ) as local,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=proxy), base_url=origin) as secure_browser,
    ):
        (await local.post("/api/auth/setup", json=account)).raise_for_status()
        (await local.put(SETTINGS, json={"enabled": True})).raise_for_status()
        if access_source == "manual-default-port":
            monkeypatch.setenv("AI_STATION_ACCESS_ORIGINS", "https://Station.Fixture-Tailnet.TS.Net:443")
            clear_settings_cache()
        else:
            with control_session_factory()() as session:
                session.add(
                    Setting(
                        key=KEY,
                        value={
                            **DEFAULT,
                            "revision": 1,
                            "enabled": True,
                            "password_required": True,
                            "origin": origin,
                        },
                    )
                )
                session.commit()
        signed_in = await secure_browser.post("/api/auth/login", headers={"Origin": origin}, json=account)
        assert "; secure" in signed_in.raise_for_status().headers["Set-Cookie"].lower()
        grant = (
            (
                await secure_browser.post(
                    CREDENTIALS, headers={"Origin": origin}, json={"name": "HTTPS fixture"}
                )
            )
            .raise_for_status()
            .json()
        )
        assert grant["credential"]["owner_id"]
        settings = (await secure_browser.get(SETTINGS)).raise_for_status()
        assert grant["token"] not in settings.text
        remote = settings.json()
        assert remote["enabled"] and remote["loopback_endpoint_available"]
        assert remote["loopback_operational"]
        assert remote["private_https_endpoints"] == [endpoint]
        assert (await local.get(SETTINGS)).raise_for_status().json()["operational"]
        headers = {"Authorization": f"Bearer {grant['token']}", "Origin": origin}
        assert (await secure_browser.get("/mcp", headers=headers)).status_code == 403
        assert remote["operational"] is False
        other_port = origin + ":444"
        assert (await secure_browser.get(other_port + SETTINGS)).status_code == 400
        assert (await secure_browser.get(other_port + "/mcp", headers=headers)).status_code == 403

        monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", peer)
        clear_settings_cache()
        assert (await secure_browser.get(SETTINGS)).raise_for_status().json()["operational"]
        assert (await secure_browser.get("/mcp", headers={"Origin": origin})).status_code == 401
        assert (await secure_browser.get(other_port + "/mcp", headers=headers)).status_code == 400
        assert (
            await secure_browser.post(
                CREDENTIALS, headers={"Origin": other_port}, json={"name": "Other port fixture"}
            )
        ).status_code == 403

        async with (
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=proxy), headers=headers) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            assert (await sdk.initialize()).server_info.name == "ai-station"
            stored = await sdk.call_tool(
                "upload_artifact",
                {
                    "kind": "document",
                    "filename": "private-https.txt",
                    "data_base64": base64.b64encode(record).decode("ascii"),
                },
            )
            assert not stored.is_error
            artifact_id = stored.structured_content["id"]
            download = await sdk.call_tool(
                "get_artifact", {"artifact_id": artifact_id, "delivery": "download"}
            )
            assert not download.is_error
            url = download.structured_content["download_url"]
            assert url == f"{endpoint}/artifacts/{artifact_id}"
            assert (await http.get(url)).raise_for_status().content == record
            assert (await http.get(origin + SETTINGS)).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("protocol_version", "request_kind", "code", "message"),
    [
        ("2025-11-25", "envelope", -32602, "Invalid request envelope"),
        ("2025-11-25", "json", -32700, "Parse error"),
        ("2025-11-25", "oversized-error", -32600, "Invalid request"),
        ("2026-07-28", "envelope", -32600, "Body must be a single JSON-RPC request or notification object"),
        ("2026-07-28", "json", -32700, "Parse error"),
    ],
    ids=["legacy-envelope", "legacy-json", "bounded-error", "modern-envelope", "modern-json"],
)
async def test_invalid_mcp_envelope_has_private_diagnostics(
    protocol_version, request_kind, code, message, caplog, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_http
    from app.db import control_session_factory
    from app.models import McpOperation
    from sqlalchemy import func, select

    if request_kind == "oversized-error":
        monkeypatch.setattr(mcp_http, "MAX_ENVELOPE_ERROR_BYTES", 256, raising=False)
    fixture_text = "A synthetic observation about red and blue paint."
    encoded = json.dumps(
        {"jsonrpc": "2.0", "id": 42, "method": "tools/call", "params": [fixture_text]}
    ).encode()
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {grant['token']}"},
        ) as http,
    ):
        response = await http.post(
            "http://127.0.0.1:8765/mcp",
            content=encoded[:-1] if request_kind == "json" else encoded,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": protocol_version,
            },
        )
        assert response.status_code == 400
        assert "blue paint" not in response.text and "blue paint" not in caplog.text
        assert response.json() == {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}
        assert response.headers["cache-control"] == "no-store"
        assert int(response.headers["content-length"]) == len(response.content)
        request_id = response.headers["x-request-id"]
        record = (
            operator.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]
        )
        assert (record["request_id"], record["http_status"]) == (request_id, 400)
        [event] = [record for record in caplog.records if record.message.startswith("mcp_envelope_rejected ")]
        assert json.loads(event.message.partition(" ")[2]) == {
            "correlation_id": request_id,
            "integration_id": grant["credential"]["id"],
            "error_code": code,
        }
        with control_session_factory()() as session:
            assert session.scalar(select(func.count()).select_from(McpOperation)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["2025-11-25", "2026-07-28"])
async def test_settings_shows_latest_completed_mcp_response(protocol):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {
        "Authorization": f"Bearer {grant['token']}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": protocol,
    }
    started, release = asyncio.Event(), asyncio.Event()

    def recent():
        return operator.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]

    async def hold_after_headers(scope, receive, send):
        async def delayed_send(message):
            await send(message)
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                started.set()
                await release.wait()

        await app(scope, receive, delayed_send)

    async def call(http, request_id, name):
        params = {"name": name, "arguments": {}}
        request_headers = {}
        if protocol == "2026-07-28":
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": protocol,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
            request_headers = {"MCP-Method": "tools/call", "MCP-Name": name}
        return await http.post(
            endpoint,
            headers=request_headers,
            json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": params},
        )

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=hold_after_headers), headers=headers
        ) as delayed_http,
    ):
        first = await call(http, 1, "get_capabilities")
        assert first.status_code == 200, first.text
        assert recent()["request_id"] == first.headers["x-request-id"]
        original = recent()
        delayed = asyncio.create_task(call(delayed_http, 2, "generate_image"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert recent() == original
            later = (await call(http, 3, "get_capabilities")).raise_for_status()
            assert recent()["request_id"] == later.headers["x-request-id"]
        finally:
            release.set()
            rejected = (await asyncio.wait_for(delayed, timeout=5)).raise_for_status()

        diagnostic = recent()
        assert diagnostic.pop("responded_at")
        assert diagnostic == {
            "request_id": rejected.headers["x-request-id"],
            "http_status": 200,
            "surface": "protocol",
            "tool_status_code": 403,
            "tool_name": "generate_image",
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("ending", ["stalled-progress", "closed-result"])
async def test_interrupted_mcp_response_releases_admission_and_preserves_a_keyed_operation(
    monkeypatch, caplog, protocol, ending
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_http
    from app.db import control_session_factory
    from app.models import AccountEvent, McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    credential_id = grant["credential"]["id"]
    endpoint = "http://127.0.0.1:8765/mcp"
    bearer = {"Authorization": f"Bearer {grant['token']}"}
    arguments = {
        "message": "Keep this fixture queued after disconnect.",
        "preferences": {"model": "fixture"},
        "idempotency_key": "interrupted-response-fixture",
    }
    monkeypatch.setattr(mcp_http, "PROTOCOL_SEND_TIMEOUT", 0.2, raising=False)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    blocked, release = asyncio.Event(), asyncio.Event()
    starts = []

    def recent():
        return operator.get(SETTINGS).raise_for_status().json()["recent_requests"][credential_id]

    async def interrupt_send(scope, receive, _send):
        async def send(message):
            if message["type"] == "http.response.start":
                starts.append(dict(message["headers"])[b"x-request-id"].decode("ascii"))
            for line in message.get("body", b"").splitlines():
                if not line.startswith(b"data: "):
                    continue
                event = json.loads(line.removeprefix(b"data: "))
                if ending == "stalled-progress" and event.get("method") == "notifications/progress":
                    blocked.set()
                    await release.wait()
                if ending == "closed-result" and "result" in event:
                    blocked.set()
                    raise BrokenPipeError("Fixture client closed while receiving the result")

        await app(scope, receive, send)
        raise httpx2.ReadError("Fixture client did not receive the operation receipt")

    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": protocol}
    meta = {"progressToken": "response-delivery-fixture"}
    if protocol == "2026-07-28":
        headers.update({"MCP-Method": "tools/call", "MCP-Name": "chat"})
        meta.update(
            {
                "io.modelcontextprotocol/protocolVersion": protocol,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        )
    body = {
        "jsonrpc": "2.0",
        "id": 71,
        "method": "tools/call",
        "params": {"name": "chat", "arguments": {**arguments, "wait_seconds": 0.1}, "_meta": meta},
    }
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=bearer) as fresh,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=interrupt_send), headers=bearer) as broken,
    ):
        async with (
            streamable_http_client(endpoint, http_client=fresh) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            assert not (await sdk.call_tool("get_capabilities", {})).is_error
        previous = recent()
        pending = asyncio.create_task(broken.post(endpoint, headers=headers, json=body))
        try:
            await asyncio.wait_for(blocked.wait(), timeout=4)
            done, _ = await asyncio.wait({pending}, timeout=1.5)
            assert pending in done, "The interrupted MCP response kept its request slot"
            with pytest.raises(httpx2.ReadError, match="did not receive the operation receipt"):
                pending.result()
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
        assert app.state.mcp_admission.total_active == 0
        assert recent() == previous
        with control_session_factory()() as session:
            accepted = session.scalars(select(McpOperation)).one()
            operation_id, run_id = accepted.id, accepted.run_id
            run = session.get(Run, run_id)
            assert run.status == "queued" and run.cancellation_requested_at is None
            event = session.scalars(
                select(AccountEvent).where(AccountEvent.action == "mcp.operation_accepted")
            ).one()
            [correlation] = starts
            assert event.details["correlation_id"] == correlation
        [interruption] = [
            json.loads(record.getMessage().removeprefix("mcp_protocol_interrupted "))
            for record in caplog.records
            if record.getMessage().startswith("mcp_protocol_interrupted ")
        ]
        assert interruption == {
            "integration_id": credential_id,
            "correlation_id": correlation,
            "reason": "send_timeout" if ending == "stalled-progress" else "disconnected",
        }
        async with (
            streamable_http_client(endpoint, http_client=fresh) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            if protocol == "2025-11-25":
                await sdk.discover()
            else:
                await sdk.initialize()
            replay = await sdk.call_tool("chat", arguments)
            assert not replay.is_error and replay.structured_content["operation_id"] == operation_id
            assert replay.structured_content["run_ids"] == [run_id]
            polled = await sdk.call_tool("get_status", {"operation_id": operation_id})
            assert not polled.is_error and polled.structured_content == replay.structured_content
        with control_session_factory()() as session:
            assert session.scalars(select(McpOperation.id)).one() == operation_id


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True], ids=["before-body", "during-body"])
async def test_client_disconnect_before_request_body_is_complete_preserves_diagnostics(partial, caplog):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory
    from app.models import McpOperation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select

    note = "This synthetic note belongs only to the conversation."
    args = {"message": note, "preferences": {"model": "fixture"}, "idempotency_key": "disconnected-chat"}

    async def disconnected_client(scope, receive, send):
        sent_chunk = False

        async def interrupted_receive():
            nonlocal sent_chunk
            if partial and not sent_chunk:
                message = await receive()
                assert message["type"] == "http.request"
                sent_chunk = True
                return {**message, "body": message["body"][: len(message["body"]) // 2], "more_body": True}
            return {"type": "http.disconnect"}

        await app(scope, interrupted_receive, send)

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {"Authorization": f"Bearer {grant['token']}"}
    caplog.set_level("INFO")

    def recent():
        return operator.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=disconnected_client), headers=headers
        ) as dropped,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        assert (await sdk.initialize()).server_info.name == "ai-station"
        assert not (await sdk.call_tool("get_capabilities", {})).is_error
        original_diagnostic = recent()
        caplog.clear()
        response = await dropped.post(
            endpoint,
            headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
            json={
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {"name": "chat", "arguments": args},
            },
        )
        # ASGI captures the fallback response even though a disconnected socket cannot receive it.
        assert response.status_code == 400
        assert response.headers["cache-control"] == "no-store"
        assert recent() == original_diagnostic
        assert app.state.mcp_admission.total_active == 0
        with control_session_factory()() as session:
            assert session.scalar(select(func.count()).select_from(McpOperation)) == 0
        assert all(record.levelname != "ERROR" for record in caplog.records)
        [entry] = [record for record in caplog.records if record.message.startswith("mcp_body_disconnected ")]
        assert json.loads(entry.message.partition(" ")[2]) == {
            "correlation_id": response.headers["x-request-id"],
            "integration_id": grant["credential"]["id"],
        }
        assert note not in caplog.text and grant["token"] not in caplog.text

        retried = await sdk.call_tool("chat", args)
        assert not retried.is_error and retried.structured_content["status"] == "queued"
        with control_session_factory()() as session:
            assert session.scalar(select(func.count()).select_from(McpOperation)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("protocol", "method"),
    [("2025-11-25", "initialize"), ("2025-11-25", "tools/list"), ("2026-07-28", "tools/list")],
    ids=["initialize", "legacy-discovery", "discovery"],
)
@pytest.mark.parametrize("authority_change", ["revoke", "rotate", "disable"])
async def test_post_rechecks_authority_after_streaming_request_body(protocol, method, authority_change):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    credential_url = f"{CREDENTIALS}/{grant['credential']['id']}"
    envelope = {"jsonrpc": "2.0", "id": 41, "method": method}
    if method == "initialize":
        envelope["params"] = {
            "protocolVersion": protocol,
            "clientInfo": {"name": "streaming request fixture", "version": "1"},
            "capabilities": {},
        }
    elif protocol == "2026-07-28":
        envelope["params"] = {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": protocol,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        }
    data = json.dumps(envelope).encode()
    midpoint = len(data) // 2
    upload_paused, release_upload = asyncio.Event(), asyncio.Event()

    async def delayed_request():
        yield data[:midpoint]
        upload_paused.set()
        await release_upload.wait()
        yield data[midpoint:]

    headers = {
        "Authorization": f"Bearer {grant['token']}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": protocol,
    }
    if protocol == "2026-07-28":
        headers["MCP-Method"] = method
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
    ):
        baseline = (await http.post(endpoint, content=data, headers=headers)).raise_for_status()
        assert ('"serverInfo"' if method == "initialize" else '"tools"') in baseline.text
        pending = asyncio.create_task(http.post(endpoint, content=delayed_request(), headers=headers))
        token = grant["token"]
        try:
            await asyncio.wait_for(upload_paused.wait(), timeout=5)
            assert app.state.mcp_admission.total_active == 1
            if authority_change == "revoke":
                (await asyncio.to_thread(operator.delete, credential_url)).raise_for_status()
                token = (await asyncio.to_thread(issue, operator))["token"]
            elif authority_change == "rotate":
                rotated = await asyncio.to_thread(operator.post, credential_url + "/rotate")
                token = rotated.raise_for_status().json()["token"]
            else:
                disabled = await asyncio.to_thread(operator.put, SETTINGS, json={"enabled": False})
                disabled.raise_for_status()
        finally:
            release_upload.set()
            rejected = await asyncio.wait_for(pending, timeout=5)

        assert rejected.status_code == 401
        assert rejected.json() == {"detail": "An active integration credential is required"}
        assert rejected.headers["www-authenticate"].startswith("Bearer")
        assert rejected.headers["cache-control"] == "no-store" and rejected.headers["x-request-id"]
        assert app.state.mcp_admission.total_active == 0
        if authority_change == "disable":
            operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
        restored = await http.post(
            endpoint, content=data, headers={**headers, "Authorization": f"Bearer {token}"}
        )
        assert restored.status_code == 200 and restored.text == baseline.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "delays"),
    [("POST", (0.24,)), ("POST", (0.075, 0.075, 0.075)), ("DELETE", (0.24,))],
    ids=["first-chunk", "whole-body", "session-close"],
)
async def test_request_body_deadline_releases_admission_and_preserves_tool_wait(
    monkeypatch, method, delays, caplog
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_http
    from app.db import control_session_factory
    from app.models import McpOperation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select

    monkeypatch.setattr(mcp_http, "REQUEST_BODY_TIMEOUT", 0.16, raising=False)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    note = "A synthetic request body that belongs only in its conversation."
    args = {"message": note, "preferences": {"model": "fixture"}, "idempotency_key": "upload-retry"}
    encoded_call = json.dumps(
        {"jsonrpc": "2.0", "id": 41, "method": "tools/call", "params": {"name": "chat", "arguments": args}}
    ).encode()
    body = encoded_call if method == "POST" else b""
    body_closed = asyncio.Event()

    async def delayed_request():
        try:
            width = len(body) // len(delays)
            for index, delay in enumerate(delays):
                await asyncio.sleep(delay)
                end = (index + 1) * width if index + 1 < len(delays) else len(body)
                yield body[index * width : end]
        finally:
            body_closed.set()

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {grant['token']}"},
        ) as http,
    ):
        expired = await http.request(
            method,
            endpoint,
            content=delayed_request(),
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": "2025-11-25",
            },
        )
        assert expired.status_code == 408
        assert expired.headers["cache-control"] == "no-store"
        assert expired.headers["connection"] == "close"
        assert expired.headers["x-request-id"]
        assert body_closed.is_set(), "The pending request body was not canceled"
        admission = app.state.mcp_admission
        assert admission.total_active == 0
        with control_session_factory()() as session:
            assert session.scalar(select(func.count()).select_from(McpOperation)) == 0
        recent = (
            operator.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]
        )
        assert recent["http_status"] == 408
        assert recent["request_id"] == expired.headers["x-request-id"]
        assert note not in caplog.text and grant["token"] not in caplog.text

        async with (
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            assert (await sdk.initialize()).server_info.name == "ai-station"
            result = await sdk.call_tool("chat", {**args, "wait_seconds": 0.32})
            assert not result.is_error, result.structured_content
            receipt = result.structured_content
            assert receipt["operation_id"] and receipt["status"] == "queued"
            assert not receipt.get("status_stale")
            with control_session_factory()() as session:
                assert session.scalar(select(func.count()).select_from(McpOperation)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "commit"),
    [
        ("image", "success"),
        ("image", "before"),
        ("image", "after"),
        ("audio", "before"),
        ("document", "before"),
        ("create_document", "before"),
    ],
)
async def test_keyed_upload_retry_preserves_only_committed_library_files(
    private_app, monkeypatch, kind, commit
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    import sqlite3
    from contextlib import asynccontextmanager
    from threading import Event

    import httpx2
    from app import mcp_protocol
    from app.config import get_settings
    from app.db import control_session_factory
    from app.models import Artifact, McpMutationReceipt
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session
    from test_account_private_api import PASSWORD as ACCOUNT_PASSWORD
    from test_transcription import wav

    origin = "http://127.0.0.1:8765"
    root = get_settings().data_dir
    data = {"image": png, "audio": wav}.get(kind, lambda: b"New synthetic Library document.\n")()
    filename = {"image": "fixture.png", "audio": "fixture.wav"}.get(kind, "fixture.txt")
    tool = "create_document" if kind == "create_document" else "upload_artifact"
    payload = (
        {"content": data.decode("utf-8")}
        if tool == "create_document"
        else {"kind": kind, "data_base64": base64.b64encode(data).decode("ascii")}
    )
    args = {"filename": filename, "idempotency_key": "test-keyed-upload", **payload}

    def files():
        return {
            path
            for family in ("artifacts", "thumbnails")
            for path in (root / family).rglob("*")
            if path.is_file()
        }

    reached_commit, second_called, release = Event(), Event(), Event()
    calls = 0
    commit_session, scoped_call = Session.commit, mcp_protocol.scoped_call

    def hold_first_commit(session):
        nonlocal calls
        if session.info.get("mcp_correlation"):
            calls += 1
            if calls == 1:
                reached_commit.set()
                assert release.wait(5)
                if commit != "before":
                    commit_session(session)
                if commit != "success":
                    error = sqlite3.OperationalError("Fixture commit interrupted")
                    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    raise OperationalError(None, None, error)
                return
        commit_session(session)

    def observe_call(request, definition, arguments):
        if getattr(arguments, "idempotency_key", None) == args["idempotency_key"] and reached_commit.is_set():
            second_called.set()
        return scoped_call(request, definition, arguments)

    async with (
        private_app.router.lifespan_context(private_app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=private_app), base_url=origin) as browser,
    ):
        account = {"username": "Owner", "password": ACCOUNT_PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "Upload fixture", "profile": "extended"}))
            .raise_for_status()
            .json()
        )
        headers = {"Authorization": f"Bearer {grant['token']}"}

        @asynccontextmanager
        async def connected():
            async with (
                httpx2.AsyncClient(transport=httpx2.ASGITransport(app=private_app), headers=headers) as http,
                streamable_http_client(origin + "/mcp", http_client=http) as (read, write),
                ClientSession(read, write, read_timeout_seconds=8) as sdk,
            ):
                await sdk.initialize()
                yield sdk, http

        async with connected() as (first_sdk, _), connected() as (second_sdk, http):
            sentinel = await first_sdk.call_tool(
                "create_document",
                {"filename": "existing.txt", "content": "Existing fixture owned by the account."},
            )
            assert not sentinel.is_error
            existing = files()
            assert len(existing) == 1
            [existing_file] = existing
            existing_bytes = existing_file.read_bytes()
            with monkeypatch.context() as patch:
                patch.setattr(Session, "commit", hold_first_commit)
                patch.setattr(mcp_protocol, "scoped_call", observe_call)
                pending = [asyncio.create_task(first_sdk.call_tool(tool, args))]
                try:
                    assert await asyncio.to_thread(reached_commit.wait, 3)
                    initially_written = files() - existing
                    assert len(initially_written) == (2 if kind == "image" else 1)
                    pending.append(asyncio.create_task(second_sdk.call_tool(tool, args)))
                    assert await asyncio.to_thread(second_called.wait, 3)
                finally:
                    release.set()
                    responses = await asyncio.wait_for(asyncio.gather(*pending), timeout=8)

            first, second = responses
            assert not second.is_error
            if commit == "success":
                assert not first.is_error and first.structured_content == second.structured_content
            else:
                assert first.is_error and first.structured_content["status_code"] == 503
            metadata = second.structured_content
            result = (await http.get(metadata["download_url"])).raise_for_status()
            assert result.content == data and metadata["sha256"] == hashlib.sha256(data).hexdigest()
            replayed = await second_sdk.call_tool(tool, args)
            assert not replayed.is_error and replayed.structured_content == metadata
            conflict = await second_sdk.call_tool(tool, {**args, "filename": "different-" + filename})
            assert conflict.is_error and conflict.structured_content["status_code"] == 409

    with control_session_factory()() as session:
        [receipt] = session.scalars(select(McpMutationReceipt))
        assert receipt.entity_id == metadata["id"]
        rows = list(session.scalars(select(Artifact)))
        assert {row.id for row in rows} == {metadata["id"], sentinel.structured_content["id"]}
        assert all(row.owner_id == grant["credential"]["owner_id"] for row in rows)
        row = session.get(Artifact, metadata["id"])
        expected = {root / path for path in (row.relative_path, row.thumbnail_relative_path) if path}
    assert files() == existing | expected
    assert existing_file.read_bytes() == existing_bytes
    if commit == "before":
        assert initially_written.isdisjoint(expected)
    else:
        assert initially_written == expected


@pytest.mark.asyncio
async def test_standards_client_enforces_stream_and_artifact_upload_limits():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    import wave
    from io import BytesIO

    import httpx2
    from app.mcp_http import MAX_BODY
    from app.mcp_transfer import MAX_UPLOAD_BYTES
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    def recording(size):
        buffer = BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setparams((1, 1, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x80" * (size - 44))
        data = buffer.getvalue()
        assert len(data) == size
        return data

    async def stream_ping(size):
        prefix = b'{"jsonrpc":"2.0","id":39,"method":"ping"}'
        yield prefix
        remaining = size - len(prefix)
        while remaining:
            chunk = min(remaining, 64 * 1024)
            yield b" " * chunk
            remaining -= chunk

    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(browser_client, profile="custom", capabilities=["artifacts"])
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as sdk,
    ):
        initialized = await sdk.initialize()
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": initialized.protocol_version,
        }
        exact = await http.post(endpoint, headers=headers, content=stream_ping(MAX_BODY))
        assert "content-length" not in exact.request.headers and exact.status_code == 200
        larger = await http.post(endpoint, headers=headers, content=stream_ping(MAX_BODY + 1))
        assert "content-length" not in larger.request.headers and larger.status_code == 413
        assert larger.headers["cache-control"] == "no-store" and larger.headers["x-request-id"]
        assert "too large" in larger.text.lower()
        recent = browser_client.get(SETTINGS).raise_for_status().json()["recent_requests"]
        contact = recent[grant["credential"]["id"]]
        assert contact["request_id"] == larger.headers["x-request-id"]
        assert contact["http_status"] == 413

        args = {"filename": "limit.wav", "kind": "audio", "idempotency_key": "recording-limit"}
        for extra in (1, 3):
            rejected = await sdk.call_tool(
                "upload_artifact",
                {**args, "data_base64": base64.b64encode(recording(MAX_UPLOAD_BYTES + extra)).decode()},
            )
            assert rejected.is_error and rejected.structured_content == {
                "error": "Upload a file between one byte and 1 MiB",
                "status_code": 413,
            }

        data = recording(MAX_UPLOAD_BYTES)
        args["data_base64"] = base64.b64encode(data).decode()
        created = await sdk.call_tool("upload_artifact", args)
        assert not created.is_error
        artifact = created.structured_content
        assert artifact["size_bytes"] == MAX_UPLOAD_BYTES
        assert artifact["sha256"] == hashlib.sha256(data).hexdigest()
        replayed = await sdk.call_tool("upload_artifact", args)
        assert replayed.structured_content == artifact
        library = await sdk.call_tool("list_artifacts", {"kind": "audio"})
        assert [item["id"] for item in library.structured_content["artifacts"]] == [artifact["id"]]
        retrieved = await http.get(artifact["download_url"])
        assert retrieved.raise_for_status().content == data


def test_mcp_legacy_wire_negotiation_tool_filter_and_real_queue(caplog, monkeypatch):
    pytest.importorskip("mcp", reason="Requires locked MCP SDK dependencies")
    import sqlite3

    from app import mcp_protocol
    from fastapi.testclient import TestClient
    from test_worker_database_busy import error

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    request_ids = []

    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
        client.put(SETTINGS, json={"enabled": True}).raise_for_status()
        grant = issue(client, profile="custom", capabilities=["text"])
        headers = {
            "Authorization": f"Bearer {grant['token']}",
            "Accept": "application/json, text/event-stream",
        }

        def send(method, params):
            response = client.post(
                "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            )
            response.raise_for_status()
            request_ids.append(response.headers["x-request-id"])
            if response.headers["content-type"].startswith("text/event-stream"):
                return json.loads(
                    next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
                )
            return response.json()

        initialize = send(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "test", "version": "1"},
                "capabilities": {},
            },
        )
        assert initialize["result"]["protocolVersion"] == "2025-11-25"
        headers["MCP-Protocol-Version"] = "2025-11-25"
        tools = send("tools/list", {})["result"]["tools"]
        assert [tool["name"] for tool in tools] == [
            "chat",
            "get_status",
            "wait_for_result",
            "cancel",
            "get_capabilities",
            "list_conversations",
            "get_conversation",
            "list_models",
            "get_model_info",
        ]
        unknown_name = "fixture-unlisted-tool"
        invalid_value = "fixture-invalid-conversation"
        unknown_field = "fixture-private-form-label"
        rejected = {}

        def reject(name, arguments, status, event, *, catalog_name=None):
            reply = send("tools/call", {"name": name, "arguments": arguments})["result"]
            assert reply["isError"] is True
            assert reply["structuredContent"]["status_code"] == status
            fields = {"status_code": status}
            if catalog_name is not None:
                fields["tool_name"] = catalog_name
            rejected[request_ids[-1]] = (event, fields)
            diagnostics = client.get(SETTINGS).raise_for_status().json()["recent_requests"]
            recent = diagnostics[grant["credential"]["id"]]
            assert recent["request_id"] == request_ids[-1]
            assert (recent["http_status"], recent["tool_status_code"]) == (200, status)
            assert recent.get("tool_name") == catalog_name
            assert name == catalog_name or name not in json.dumps(recent)
            assert invalid_value not in json.dumps(recent)
            assert unknown_field not in json.dumps(recent)
            assert unknown_field not in json.dumps(reply)
            return reply["structuredContent"]

        reject("generate_image", {}, 403, "mcp_tool_denied", catalog_name="generate_image")
        reject(unknown_name, {}, 403, "mcp_tool_denied")
        reject("chat", {"conversation_id": invalid_value}, 422, "mcp_tool_invalid", catalog_name="chat")
        chat = {"message": "Hello", "preferences": {"model": "fixture"}}
        invalid = reject(
            "chat",
            {
                **chat,
                unknown_field: "top level",
                "preferences": {**chat["preferences"], unknown_field: "nested"},
            },
            422,
            "mcp_tool_invalid",
            catalog_name="chat",
        )
        assert invalid["fields"] == [
            {"path": ["preferences"], "type": "extra_forbidden"},
            {"path": [], "type": "extra_forbidden"},
        ]

        def busy(*_):
            raise error(sqlite3.SQLITE_BUSY)

        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "scoped_call", busy)
            for name in ("get_status", "wait_for_result"):
                status = reject(
                    name,
                    {"operation_id": "091a8d1c-0101-4625-9b7c-600975317213"},
                    503,
                    "mcp_tool_rejected",
                    catalog_name=name,
                )
                assert status == {
                    "status_code": 503,
                    "error": "Operation status is temporarily unavailable. Retry with the same operation ID.",
                }
            rejected_chat = reject("chat", chat, 503, "mcp_tool_rejected", catalog_name="chat")
            assert rejected_chat["error"] == "AI Station is busy. Retry the request in a moment."
        accepted = send(
            "tools/call",
            {"name": "chat", "arguments": chat},
        )
        assert accepted["result"]["structuredContent"]["status"] == "queued"
        recent = client.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]
        assert recent["request_id"] == request_ids[-1] and "tool_status_code" not in recent
        observed = {}
        for record in caplog.records:
            if record.name != "uvicorn.error.mcp" or not record.getMessage().startswith("mcp_tool_"):
                continue
            event, _, details = record.getMessage().partition(" ")
            assert all(marker not in details for marker in (unknown_name, invalid_value, unknown_field))
            fields = json.loads(details)
            correlation = fields.pop("correlation_id")
            if correlation in rejected:
                assert fields.pop("integration_id") == grant["credential"]["id"]
                observed[correlation] = (event, fields)
        assert observed == rejected


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
@pytest.mark.parametrize("error_type", ["RuntimeError", "OperationalError"])
async def test_unexpected_tool_failure_preserves_private_diagnostics(monkeypatch, caplog, modern, error_type):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3

    import httpx2
    from app import mcp_tools
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy.exc import OperationalError

    marker = "synthetic internal exception detail"
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    request_ids = []

    async def record_response(response):
        if response.request.method == "POST":
            request_ids.append(response.headers["X-Request-ID"])

    def fail_readiness(*_args):
        if error_type == "OperationalError":
            raise OperationalError(None, None, sqlite3.OperationalError(marker))
        raise RuntimeError(marker)

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    integration_id = grant["credential"]["id"]
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {grant['token']}"},
            event_hooks={"response": [record_response]},
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        if modern:
            await sdk.discover()
        else:
            await sdk.initialize()
        with monkeypatch.context() as failed:
            failed.setattr(mcp_tools, "readiness", fail_readiness)
            result = await sdk.call_tool("get_capabilities", {})
        correlation = request_ids[-1]
        assert result.is_error and marker not in result.model_dump_json()
        assert result.structured_content == {
            "error": "AI Station could not complete the MCP tool request",
            "status_code": 500,
        }
        diagnostic = client.get(SETTINGS).raise_for_status().json()["recent_requests"][integration_id]
        assert (diagnostic["request_id"], diagnostic["http_status"]) == (correlation, 200)
        assert (diagnostic["tool_name"], diagnostic["tool_status_code"]) == ("get_capabilities", 500)
        [failed_event] = [
            json.loads(record.getMessage().removeprefix("mcp_tool_failed "))
            for record in caplog.records
            if record.name == "uvicorn.error.mcp" and record.getMessage().startswith("mcp_tool_failed ")
        ]
        assert failed_event.pop("elapsed_ms") >= 0
        assert failed_event == {
            "integration_id": integration_id,
            "correlation_id": correlation,
            "tool_name": "get_capabilities",
            "status_code": 500,
            "error_type": error_type,
        }
        result = await sdk.call_tool("get_capabilities", {})
        assert not result.is_error
        recovered = client.get(SETTINGS).raise_for_status().json()["recent_requests"][integration_id]
        assert recovered["request_id"] == request_ids[-1] != correlation
        assert "tool_status_code" not in recovered and marker not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["get_capabilities", "get_model_info"])
async def test_runtime_observation_deadline_preserves_discovery_and_polling(
    session, request, monkeypatch, tool_name
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from threading import Event

    import httpx2
    from app import mcp_limits, mcp_protocol
    from app.runner_client import RunnerClient, RunnerUnavailable
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_svi_models import install

    if tool_name == "get_capabilities":
        passive_args, check = {}, {"check_runtime": "image"}
        expected_request = ("GET", "/v1/photo/capabilities")
        expected = {"runtime": "image", "status": "available"}
    else:
        definition, _ = install(session, request.getfixturevalue("svi_prepared"))
        session.commit()
        passive_args, check = {"model_id": definition.id}, {"check_svi_format": "portrait"}
        expected_request = ("POST", "/v1/video/svi/model-capabilities")
        expected = {"format": "portrait", "width": 480, "height": 832, "status": "unknown"}

    arguments = {**passive_args, **check}
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "images", "video", "artifacts"])
    entered, release = Event(), Event()
    probes = []

    def observe(runner, method, path, body=None):
        assert runner.timeout == 2.0 and (method, path) == expected_request
        probes.append((method, path))
        entered.set()
        assert release.wait(5), "The fixture did not release its Runner check"
        if tool_name == "get_model_info":
            raise RunnerUnavailable("Synthetic offline Runner")
        return {"available": True}

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Queue a fixture turn",
                "preferences": {"model": "fixture"},
                "idempotency_key": "probe",
            },
        )
        assert not accepted.is_error
        operation_id = accepted.structured_content["operation_id"]
        admission = app.state.mcp_admission
        monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_RUNTIME_PROBES", 1, raising=False)
        monkeypatch.setattr(mcp_protocol, "RUNTIME_PROBE_TIMEOUT", 0.4, raising=False)
        monkeypatch.setattr(RunnerClient, "request", observe)
        pending = asyncio.create_task(sdk.call_tool(tool_name, arguments))
        try:
            assert await asyncio.to_thread(entered.wait, 3), "The fixture did not reach the Runner probe"
            delayed = await asyncio.wait_for(asyncio.shield(pending), 2)
            assert delayed.is_error and delayed.structured_content["status_code"] == 503
            assert len(admission.runtime_probes) == 1
            busy = await sdk.call_tool(tool_name, arguments)
            assert busy.is_error and busy.structured_content == delayed.structured_content
            assert probes == [expected_request]
            assert "get_capabilities" in {tool.name for tool in (await sdk.list_tools()).tools}
            passive = await sdk.call_tool(tool_name, passive_args)
            assert not passive.is_error
            details = passive.structured_content
            if tool_name == "get_capabilities":
                assert details["readiness"]["runtime_observation"] is None
            else:
                [entry] = details["models"]
                assert entry["id"] == arguments["model_id"] and "runtime_observation" not in entry
            status = await sdk.call_tool("get_status", {"operation_id": operation_id})
            assert not status.is_error and status.structured_content["status"] == "queued"
            assert probes == [expected_request]
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            async with asyncio.timeout(3):
                while getattr(admission, "runtime_probes", ()):
                    await asyncio.sleep(0.01)

        recovered = await sdk.call_tool(tool_name, arguments)
        assert not recovered.is_error
        details = recovered.structured_content
        observed = details["readiness"] if tool_name == "get_capabilities" else details["models"][0]
        assert observed["runtime_observation"] == expected
        assert probes == [expected_request, expected_request]


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
async def test_standards_client_can_initialize_call_and_reconnect(tmp_path, modern, caplog, monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app import mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory, reset_engine
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from PIL import Image

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    prompt = "A synthetic prompt that should stay out of MCP diagnostics"

    async def negotiate(sdk):
        if modern:
            assert "2026-07-28" in (await sdk.discover()).supported_versions
        else:
            assert (await sdk.initialize()).server_info.name == "ai-station"

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    png = tmp_path / "sdk-image.png"
    Image.new("RGB", (9, 6), "pink").save(png)
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=png,
            artifact_type="image",
            mime_type="image/png",
            original_filename=png.name,
            run_id=None,
        )
        key = artifact.id
        session.commit()
    origin = "http://127.0.0.1:8765"
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
    ) as http:
        async with app.router.lifespan_context(app):
            async with streamable_http_client(origin + "/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=5) as sdk:
                    await negotiate(sdk)
                    catalog = {tool.name: tool for tool in (await sdk.list_tools()).tools}
                    assert "chat" in catalog
                    assert "check_runtime" in catalog["get_capabilities"].input_schema["properties"]
                    observed = await sdk.call_tool("get_capabilities", {"check_runtime": "image"})
                    assert observed.structured_content["readiness"]["runtime_observation"] == {
                        "runtime": "image",
                        "status": "unknown",
                    }
                    for runtime in ("krea2", "svi"):
                        engine = await sdk.call_tool("get_capabilities", {"check_runtime": runtime})
                        assert engine.structured_content["readiness"]["runtime_observation"] == {
                            "runtime": runtime,
                            "status": "unknown",
                        }
                    accepted = await sdk.call_tool(
                        "chat",
                        {
                            "message": prompt,
                            "preferences": {"model": "fixture"},
                            "idempotency_key": "sdk-queue",
                        },
                    )
                    assert accepted.is_error is False
                    operation_id = accepted.structured_content["operation_id"]
        reset_engine()
        async with app.router.lifespan_context(app):
            async with streamable_http_client(origin + "/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=5) as sdk:
                    await negotiate(sdk)
                    result = await sdk.call_tool("get_status", {"operation_id": operation_id})
                    assert result.structured_content["status"] == "queued"
                    invalid = await sdk.call_tool("get_status", {"operation_id": "fixture-invalid-id"})
                    assert invalid.is_error and invalid.structured_content["status_code"] == 422
                    recent = client.get(SETTINGS).raise_for_status().json()["recent_requests"]
                    diagnostic = recent[grant["credential"]["id"]]
                    assert (diagnostic["http_status"], diagnostic["tool_status_code"]) == (200, 422)
                    assert diagnostic["tool_name"] == "get_status"
                    assert "fixture-invalid-id" not in json.dumps(diagnostic)
                    progress = []

                    async def notification(value, total, message):
                        progress.append((value, total, message))

                    waited = await sdk.call_tool(
                        "wait_for_result",
                        {"operation_id": operation_id, "wait_seconds": 0.1},
                        progress_callback=notification,
                    )
                    assert waited.structured_content["status"] == "queued"
                    assert progress and progress[-1][2] == "queued"

                    def original_disappeared(path):
                        assert path.is_file()
                        raise FileNotFoundError("Fixture original became unavailable at open")

                    with monkeypatch.context() as patch:
                        patch.setattr(mcp_transfer, "_bounded_file", original_disappeared)
                        unavailable = await sdk.call_tool("get_artifact", {"artifact_id": key})
                    assert unavailable.is_error and unavailable.structured_content == {
                        "error": "Artifact file is unavailable",
                        "status_code": 404,
                    }
                    assert [item.type for item in unavailable.content] == ["text"]
                    recent = client.get(SETTINGS).raise_for_status().json()["recent_requests"]
                    diagnostic = recent[grant["credential"]["id"]]
                    assert (diagnostic["http_status"], diagnostic["tool_status_code"]) == (200, 404)
                    assert diagnostic["tool_name"] == "get_artifact"

                    media = await sdk.call_tool("get_artifact", {"artifact_id": key})
                    [image] = [item for item in media.content if isinstance(item, types.ImageContent)]
                    assert image.mime_type == "image/png"
                    assert base64.b64decode(image.data) == png.read_bytes()
                    stopped = await sdk.call_tool("cancel", {"operation_id": operation_id})
                    assert stopped.structured_content["status"] == "canceled"
                    stopped_timing = stopped.structured_content["run_timing"]
                    assert stopped_timing["finished_at"] is not None
                    assert stopped_timing["started_at"] is None and stopped_timing["execution_ms"] is None
    traces = {
        record["tool_name"]: record
        for entry in caplog.records
        if entry.name == "uvicorn.error.mcp" and entry.message.startswith("mcp_tool_completed ")
        for record in [json.loads(entry.message.split(" ", 1)[1])]
    }
    assert traces["get_artifact"]["artifact_ids"] == [key]
    assert traces["cancel"]["operation_id"] == operation_id
    assert traces["cancel"]["task_id"] == accepted.structured_content["task_id"]
    assert traces["cancel"]["terminal"] is True
    assert traces["cancel"]["run_count"] == len(stopped.structured_content["run_ids"])
    assert traces["cancel"]["correlation_id"]
    assert traces["cancel"]["integration_id"] == grant["credential"]["id"]
    for value in (grant["token"], prompt, png.name):
        assert value not in json.dumps(traces)
    diagnostics = client.get(SETTINGS).raise_for_status().json()["recent_requests"]
    contact = diagnostics[grant["credential"]["id"]]
    assert contact["request_id"] == traces["cancel"]["correlation_id"]
    assert (contact["http_status"], contact["surface"]) == (200, "protocol")


@pytest.mark.asyncio
@pytest.mark.parametrize("account_mode", [False, True], ids=["operator", "named-account"])
async def test_disabling_mcp_keeps_accepted_work_available_to_browser_and_reconnect(
    model, request, account_mode, caplog
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from datetime import datetime

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    if account_mode:
        station, client, _ = request.getfixturevalue("accounts")
    else:
        station = client = browser()
        station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    endpoint = "http://127.0.0.1:8765/mcp"
    model["outcomes"] = [{"kind": "text", "count": 1, "description": "A short answer"}]
    model["decisions"] = [tool("chat.reply", instruction="Answer the question")]
    model["reply"] = "The queued turn completed."
    submission = {
        "message": "Give me a short answer.",
        "preferences": {"model": "test-model"},
        "idempotency_key": "disable-while-queued",
    }

    @asynccontextmanager
    async def connected(http):
        async with (
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    def finish_accepted_turn():
        for index in range(10):
            with control_session_factory()() as session:
                if tick(session, f"mcp-disable-fixture-{index}") is None:
                    return
        pytest.fail("The isolated worker did not finish the accepted turn")

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
    ):
        async with connected(http) as sdk:
            accepted = await sdk.call_tool("chat", submission)
            assert not accepted.is_error
            receipt = accepted.structured_content
            assert receipt["status"] == "queued"
            [run_id] = receipt["run_ids"]
            run_url = f"/api/runs/{run_id}"
            queued = client.get(run_url).raise_for_status().json()
            timing = receipt["run_timing"]
            assert timing == {
                "run_id": run_id,
                "queued_at": queued["queued_at"],
                "started_at": None,
                "finished_at": None,
                "execution_ms": None,
            }

        station.put(SETTINGS, json={"enabled": False}).raise_for_status()
        disabled = client.get(SETTINGS).raise_for_status().json()
        assert not disabled["enabled"] and disabled["credentials"] == [grant["credential"]]
        assert (await http.get(endpoint)).status_code == 401
        await asyncio.to_thread(finish_accepted_turn)
        history = (
            client.get(f"/api/chat/conversations/{receipt['conversation_id']}").raise_for_status().json()
        )
        assert [(entry["role"], entry["content"]) for entry in history["messages"]] == [
            ("user", submission["message"]),
            ("assistant", model["reply"]),
        ]
        assert (await http.get(endpoint)).status_code == 401

        station.put(SETTINGS, json={"enabled": True}).raise_for_status()
        completed = client.get(run_url).raise_for_status().json()
        execution = datetime.fromisoformat(completed["finished_at"]) - datetime.fromisoformat(
            completed["started_at"]
        )
        finished_timing = {
            "run_id": run_id,
            **{key: completed[key] for key in ("queued_at", "started_at", "finished_at")},
            "execution_ms": round(execution.total_seconds() * 1000),
        }
        async with connected(http) as sdk:
            status = await sdk.call_tool("get_status", {"operation_id": receipt["operation_id"]})
            replay = await sdk.call_tool("chat", submission)
            for result in (status, replay):
                assert not result.is_error
                assert result.structured_content["operation_id"] == receipt["operation_id"]
                assert result.structured_content["status"] == "succeeded"
                assert result.structured_content["assistant_message"] == model["reply"]
                assert result.structured_content["run_timing"] == finished_timing

    events = [
        json.loads(message.removeprefix("mcp_tool_completed "))
        for message in caplog.messages
        if message.startswith("mcp_tool_completed ")
    ]
    [polled] = [entry for entry in events if entry["tool_name"] == "get_status"]
    assert polled["run_timing"] == finished_timing
    assert polled["elapsed_ms"] >= 0 and polled["correlation_id"]


@pytest.mark.asyncio
async def test_mcp_operator_integration_resumes_under_sole_account_after_rotation(react_model):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from contextlib import asynccontextmanager, contextmanager

    import httpx2
    from app.db import control_session_factory, reset_engine
    from app.engine import tick
    from app.models import Artifact, McpOperation, Run, Task, User
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    origin = "http://127.0.0.1:8765"
    endpoint = origin + "/mcp"
    original_bytes = b"The cabinet has four shelves."
    submission = {
        "message": "How many shelves does the attached note describe?",
        "preferences": {"model": "test-model"},
        "idempotency_key": "operator-account-cutover",
    }
    react_model["immediate"] = [{"kind": "text", "description": "Answer from the attached note"}]
    react_model["actions"] = [
        react_action("artifact_read", artifacts=["input:text:1"]),
        react_action("chat_reply", instruction="Answer using the note"),
    ]

    @asynccontextmanager
    async def connected(token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {token}"},
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    def finish_accepted_turn():
        for index in range(16):
            with control_session_factory()() as session:
                if tick(session, f"mcp-cutover-fixture-{index}") is None:
                    return
        pytest.fail("The isolated worker did not finish the adopted turn")

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=origin) as operator,
    ):
        (await operator.put("/api/operator-auth", json={"password": PASSWORD})).raise_for_status()
        (await operator.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (
                await operator.post(
                    CREDENTIALS,
                    json={
                        "name": "Legacy fixture",
                        "profile": "custom",
                        "capabilities": ["text", "documents", "artifacts"],
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        original = grant["credential"]
        assert original["owner_id"] is None
        token = grant["token"]
        async with connected(token) as sdk:
            stored = await sdk.call_tool(
                "upload_artifact",
                {
                    "kind": "document",
                    "filename": "cutover-note.txt",
                    "data_base64": base64.b64encode(original_bytes).decode("ascii"),
                },
            )
            assert not stored.is_error, stored.structured_content
            artifact_id = stored.structured_content["id"]
            submission["input_artifact_ids"] = [artifact_id]
            response = await sdk.call_tool("chat", submission)
            assert not response.is_error, response.structured_content
            accepted = response.structured_content
            assert accepted["status"] == "queued"

    reset_engine()
    activate = contextmanager(private_app.__wrapped__)
    with pytest.MonkeyPatch.context() as patch, activate(patch):
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=origin) as member,
        ):
            legacy_bearer = {"Authorization": f"Bearer {token}"}
            assert (await member.get(endpoint, headers=legacy_bearer)).status_code == 401
            with control_session_factory()() as session:
                [owner] = session.scalars(select(User))
                owner_id, username = owner.id, owner.username
            login = await member.post("/api/auth/login", json={"username": username, "password": PASSWORD})
            login.raise_for_status()
            settings = (await member.get(SETTINGS)).raise_for_status().json()
            assert settings["operational"]
            assert settings["credentials"] == [{**original, "owner_id": owner_id, "requires_rotation": True}]
            credential_path = f"{CREDENTIALS}/{original['id']}"
            replacement = (await member.post(credential_path + "/rotate")).raise_for_status().json()
            renewed = replacement["credential"]
            assert renewed["id"] == original["id"] and renewed["owner_id"] == owner_id
            assert renewed["profile"] == "custom" and renewed["capabilities"] == original["capabilities"]
            assert not renewed["requires_rotation"]
            assert (await member.get(endpoint, headers=legacy_bearer)).status_code == 401
            async with connected(replacement["token"]) as sdk:
                status = await sdk.call_tool("get_status", {"operation_id": accepted["operation_id"]})
                assert not status.is_error and status.structured_content == accepted
                replay = await sdk.call_tool("chat", submission)
                assert not replay.is_error and replay.structured_content == accepted
                conversation = await sdk.call_tool(
                    "get_conversation", {"conversation_id": accepted["conversation_id"]}
                )
                assert not conversation.is_error
                [message] = conversation.structured_content["messages"]
                assert message["message"] == submission["message"]
                assert message["operation_id"] == accepted["operation_id"]
                assert message["input_artifact_ids"] == [artifact_id]

                await asyncio.to_thread(finish_accepted_turn)
                finished = await sdk.call_tool("get_status", {"operation_id": accepted["operation_id"]})
                assert not finished.is_error, finished.structured_content
                terminal = finished.structured_content
                assert terminal["terminal"] and terminal["status"] == "succeeded", terminal["error"]
                assert terminal["assistant_message"] == original_bytes.decode()
                assert not react_model["actions"]
                assert original_bytes.decode() in json.dumps(react_model["calls"])
                replay = await sdk.call_tool("chat", submission)
                assert not replay.is_error and replay.structured_content == terminal
                retrieved = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
                assert not retrieved.is_error
                assert retrieved.structured_content["sha256"] == hashlib.sha256(original_bytes).hexdigest()
                [resource] = [block.resource for block in retrieved.content if block.type == "resource"]
                assert base64.b64decode(resource.blob) == original_bytes
                assert (await member.get(endpoint, headers=legacy_bearer)).status_code == 401
        with control_session_factory()() as session:
            [operation] = session.scalars(select(McpOperation))
            assert operation.id == accepted["operation_id"]
            assert session.get(Artifact, artifact_id).owner_id == owner_id
            runs = list(session.scalars(select(Run)))
            assert {run.id for run in runs} == set(terminal["run_ids"])
            assert {run.owner_id for run in runs} == {owner_id}
            tasks = list(session.scalars(select(Task)))
            assert {task.id for task in tasks} == {run.task_id for run in runs}
            assert {task.owner_id for task in tasks} == {owner_id}
            assert sum(run.executor_type == "assistant_artifact" for run in runs) == 1


@pytest.mark.parametrize(
    "gpu_detail",
    [
        {"gpu_memory": [{"index": 7, "free_mib": 1024, "total_mib": 24000}]},
        {"requested_gpu_indices": [2, 7]},
    ],
    ids=["free-memory", "requested-gpus"],
)
def test_compact_resource_wait_keeps_the_canonical_observation(monkeypatch, gpu_detail):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    compact_fields = {
        "run_id": "00000000-0000-0000-0000-000000000001",
        "reason": "gpu",
        "checked_at": "2026-10-23T12:00:00+00:00",
        "required_mib": 16384,
        "available_mib": 64000,
        "reserved_mib": 0,
        "headroom_mib": 1024,
    }
    complete = {**compact_fields, **gpu_detail}
    timing = {
        "run_id": "00000000-0000-0000-0000-000000000003",
        "queued_at": "2026-10-23T11:58:00+00:00",
        "started_at": None,
        "finished_at": None,
        "execution_ms": None,
    }
    run_ids = [str(UUID(int=index)) for index in range(1, 513)]
    data = {
        "operation_id": "00000000-0000-0000-0000-000000000002",
        "status": "waiting_for_resources",
        "run_status": "queued",
        "run_ids": run_ids,
        "terminal": False,
        "run_timing": timing,
        "resource_wait": complete,
        "assistant_message": "The station is waiting for resources. " * 600,
    }
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8 * 1024)
    result = mcp_protocol.tool_result(data)
    assert mcp_protocol.fits_event(result)
    assert result.structured_content["details_truncated"]
    text = json.loads(result.content[0].text)
    assert text["resource_wait"] == complete
    assert result.structured_content["resource_wait"] == complete
    for receipt in (text, result.structured_content):
        assert receipt["run_status"] == "queued"
        assert receipt["run_timing"] == timing
        assert receipt["run_ids"] == run_ids[:8]
        assert receipt["run_ids_truncated"] is True


@pytest.mark.parametrize("keep_jobs", [True, False], ids=["text-only-compact", "both-compact"])
@pytest.mark.parametrize("late_output_on_page", [False, True], ids=["off-page-outputs", "late-page"])
def test_compact_media_progress_for_large_results(monkeypatch, keep_jobs, late_output_on_page):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    jobs = [
        {
            "task_id": str(UUID(int=index)),
            "kind": "video",
            "total_segments": 2,
            "completed_segments": 1,
            "scenes": [{"status": "succeeded"}, {"status": status}],
        }
        for index, status in enumerate(["running", "failed"] * 50, start=1)
    ]
    jobs.append(
        {
            "task_id": str(UUID(int=101)),
            "kind": "avatar",
            "total_stages": 4,
            "completed_stages": 2,
        }
    )
    outputs = [
        {
            "task_id": str(UUID(int=200 + index)),
            "kind": "video" if index % 2 else "avatar",
            "final_artifact_id": str(UUID(int=300 + index)),
        }
        for index in range(5)
    ]
    jobs.extend(
        {**item, "status": "succeeded", "total_segments": 1, "completed_segments": 1} for item in outputs
    )
    data = {
        "operation_id": str(UUID(int=102)),
        "status": "running",
        "terminal": False,
        "media_jobs": jobs,
    }
    expected_outputs = outputs[:4]
    if late_output_on_page:
        data["artifacts"] = [{"id": outputs[-1]["final_artifact_id"]}]
        expected_outputs = [outputs[-1], *outputs[:3]]
    limit = 4 * 1024
    if keep_jobs:
        full = mcp_protocol.tool_result(data).model_dump_json(by_alias=True, exclude_unset=True)
        limit = len(full.encode("utf-8")) - 1
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", limit)
    result = mcp_protocol.tool_result(data)
    assert mcp_protocol.fits_event(result)
    progress = {
        "completed_segments": 105,
        "total_segments": 205,
        "completed_stages": 2,
        "total_stages": 4,
        "completed_scenes": 100,
        "total_scenes": 200,
        "running_scenes": 50,
        "failed_scenes": 50,
    }
    text = json.loads(result.content[0].text)
    assert text["media_progress"] == progress
    assert text["media_outputs"] == expected_outputs and text["media_outputs_truncated"] is True
    if keep_jobs:
        assert result.structured_content == data
    else:
        assert result.structured_content["details_truncated"]
        assert "media_jobs" not in result.structured_content
        assert result.structured_content["media_progress"] == progress
        assert result.structured_content["media_outputs"] == expected_outputs
        assert result.structured_content["media_outputs_truncated"] is True


@pytest.mark.parametrize("keep_mixes", [True, False], ids=["text-only-compact", "both-compact"])
def test_compact_receipts_keep_verified_soundtrack_links(monkeypatch, keep_mixes):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    mixes = [
        {
            **({"kind": "music"} if index % 2 else {}),
            "run_id": str(UUID(int=4 * index + 1)),
            "video_artifact_id": str(UUID(int=4 * index + 2)),
            "source_video_artifact_id": str(UUID(int=4 * index + 3)),
            "soundtrack_artifact_id": str(UUID(int=4 * index + 4)) if index % 2 else None,
        }
        for index in range(40)
    ]
    data = {
        "operation_id": str(UUID(int=1000)),
        "status": "succeeded",
        "terminal": True,
        "soundtrack_mixes": mixes,
    }
    limit = 6 * 1024
    if keep_mixes:
        full = mcp_protocol.tool_result(data).model_dump_json(by_alias=True, exclude_unset=True)
        limit = len(full.encode("utf-8")) - 32
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", limit)
    result = mcp_protocol.tool_result(data)
    assert mcp_protocol.fits_event(result)
    text = json.loads(result.content[0].text)
    assert text["soundtrack_mixes"] == mixes[:4]
    assert text["soundtrack_mixes_truncated"] is True
    if keep_mixes:
        assert result.structured_content == data
    else:
        assert result.structured_content["details_truncated"]
        assert result.structured_content["soundtrack_mixes"] == mixes[:4]
        assert result.structured_content["soundtrack_mixes_truncated"] is True


@pytest.mark.parametrize("keep_models", [True, False], ids=["text-only-compact", "both-compact"])
def test_compact_receipts_keep_frozen_media_selections(monkeypatch, keep_models):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    models = [
        {
            "run_id": str(UUID(int=index)),
            "capability": "image.generate",
            "model_id": str(UUID(int=100 + index)),
            "model": f"Image fixture {index}",
            "settings": {"width": 768, "height": 1024, "steps": 8},
        }
        for index in range(1, 49)
    ]
    data = {
        "operation_id": str(UUID(int=200)),
        "status": "preparing",
        "terminal": False,
        "media_models": models,
    }
    limit = 6 * 1024
    if keep_models:
        full = mcp_protocol.tool_result(data).model_dump_json(by_alias=True, exclude_unset=True)
        limit = len(full.encode("utf-8")) - 32
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", limit)
    result = mcp_protocol.tool_result(data)
    assert mcp_protocol.fits_event(result)
    text = json.loads(result.content[0].text)
    assert text["media_models"] == models[:4]
    assert text["media_models_truncated"] is True
    if keep_models:
        assert result.structured_content == data
    else:
        assert result.structured_content["details_truncated"]
        assert result.structured_content["media_models"] == models[:4]
        assert result.structured_content["media_models_truncated"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("different_run", [False, True], ids=["blocker-kind", "blocked-run"])
async def test_standards_client_retains_resource_wait_details_and_reports_blocker_changes(
    video_bridge,  # noqa: F811
    monkeypatch,
    caplog,
    different_run,
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import datetime, timedelta

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory, utcnow
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Run
    from app.resources import release_run_locks, reserve_gpu
    from app.runner_client import RunnerClient
    from app.runs import create_run, create_task, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["video"])["token"]
    with control_session_factory()() as session:
        task = create_task(session, title="Occupied GPU fixture", prompt="", capability="test")
        holder = create_run(
            session, task, run_type="test", capability="test", executor_type="fake", requested_gpu="7"
        )
        for state in (RunStatus.CLAIMED, RunStatus.PREPARING, RunStatus.RUNNING):
            transition(session, holder, state, event_type="fixture.resource")
        holder.worker_id = "fixture-gpu-holder"
        holder.lease_expires_at = utcnow() + timedelta(hours=1)
        assert reserve_gpu(session, holder, [7]) == "7"
        holder_id = holder.id
        session.commit()

    available = 64000 if different_run else 12272
    monkeypatch.setattr(
        RunnerClient, "hardware", lambda _: {"gpus": [{"index": 7}], "memory": {"available_mib": available}}
    )

    def advance(stage_id, *, after_deferral=None, release_holder=False):
        with control_session_factory()() as session:
            if after_deferral:
                stage = session.get(Run, after_deferral)
                wait_until = (
                    stage.metadata_json.get("resource_wait_until")
                    or stage.task.metadata_json["resource_wait_until"]
                )
                deadline = datetime.fromisoformat(wait_until)
                monkeypatch.setattr("app.runs.utcnow", lambda: deadline + timedelta(microseconds=1))
            if release_holder:
                release_run_locks(session, holder_id)
                transition(
                    session, session.get(Run, holder_id), RunStatus.SUCCEEDED, event_type="fixture.free"
                )
                session.commit()
            assert tick(session, "fixture-resource-observer") == stage_id

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        args = {"prompt": "A forest", "duration_seconds": 1, "width": 128, "height": 128}
        if different_run:
            args.update(
                duration_seconds=2,
                composition_mode="shots",
                scenes=[
                    {"prompt": "A clearing", "duration_seconds": 1},
                    {"prompt": "A creek", "duration_seconds": 1},
                ],
            )
        accepted = await sdk.call_tool("generate_video", args)
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        with control_session_factory()() as session:
            segments = sorted(
                (
                    run
                    for run_id in accepted.structured_content["run_ids"]
                    if (run := session.get(Run, run_id)).executor_type == "wan_video"
                ),
                key=lambda run: run.parameters["media_segment"]["index"],
            )
            segment_ids = [run.id for run in segments]
            for run in segments:
                run.requested_resources = {"ram_mib": 16384}
            session.commit()
        first, last = segment_ids[0], segment_ids[-1]
        initial_reason = "gpu" if different_run else "memory"
        initial_label = "GPU" if different_run else "host memory"
        await asyncio.to_thread(advance, first)
        pending = (await sdk.call_tool("get_status", operation)).structured_content
        assert pending["status"] == "waiting_for_resources"
        assert (
            pending["resource_wait"]["reason"] == initial_reason
            and pending["resource_wait"]["run_id"] == first
        )
        assert not video_bridge

        scoped_call = mcp_protocol.scoped_call
        recorded_next_wait = False

        def observe_next_wait_before_poll(request, tool, args):
            nonlocal available, recorded_next_wait
            if tool is TOOLS["get_status"] and not recorded_next_wait:
                available = 64000
                advance(last, after_deferral=first)
                recorded_next_wait = True
            return scoped_call(request, tool, args)

        progress = []

        async def receive_progress(_value, _maximum, message):
            progress.append(message)

        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "scoped_call", observe_next_wait_before_poll)
            waited = await sdk.call_tool(
                "wait_for_result", {**operation, "wait_seconds": 3}, progress_callback=receive_progress
            )
        assert not waited.is_error, waited.structured_content
        assert waited.structured_content["status"] == "waiting_for_resources"
        assert [message.split(",", 1)[0] for message in progress] == [
            f"waiting_for_resources ({initial_label})",
            "waiting_for_resources (GPU)",
        ]
        assert f"Run {first} waiting for {initial_label}" in progress[0]
        assert f"Run {last} waiting for GPU" in progress[1]
        assert all(holder_id not in message for message in progress)
        assert not video_bridge

        gpu = await sdk.call_tool("get_status", operation)
        observation = gpu.structured_content["resource_wait"]
        assert observation["reason"] == "gpu" and observation["run_id"] == last
        assert observation["available_mib"] == available
        full_size = len(gpu.model_dump_json(by_alias=True, exclude_unset=True).encode())
        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
            compact = await sdk.call_tool("get_status", operation)
            assert mcp_protocol.fits_event(compact)
        receipt = json.loads(compact.content[0].text)
        assert receipt["resource_wait"] == observation
        assert holder_id not in compact.content[0].text

        await asyncio.to_thread(advance, first, after_deferral=last, release_holder=True)
        await asyncio.to_thread(drain)
        finished = (await sdk.call_tool("get_status", operation)).structured_content
        assert finished["terminal"] and finished["status"] == "succeeded", finished["error"]
        assert finished["resource_wait"] is None and video_bridge == segment_ids

    events = [
        json.loads(message.removeprefix("mcp_tool_completed "))
        for message in caplog.messages
        if message.startswith("mcp_tool_completed ")
    ]
    assert {event["resource_wait_reason"] for event in events if "resource_wait_reason" in event} == {
        initial_reason,
        "gpu",
    }
    assert {event["resource_wait_run_id"] for event in events if "resource_wait_reason" in event} == {
        first,
        last,
    }


@pytest.mark.asyncio
async def test_chat_keeps_independent_shots_in_the_canonical_film_plan(video_bridge, react_model):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    scenes = [
        {"prompt": "Morning fog among trees", "duration_seconds": 3},
        {"prompt": "A stream in a clearing", "duration_seconds": 2},
    ]
    react_model["immediate"] = [{"kind": "video", "description": "A five-second film with two forest shots"}]
    react_model["actions"] = [
        react_action(
            "video_generate",
            instruction="A quiet forest in natural light",
            duration_seconds=5,
            composition_mode="shots",
            scenes=scenes,
        ),
        "Thought: The two shots were composed.\nAnswer: Your forest film is ready.",
    ]
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator)["token"]
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Make a five-second film with two independent shots. "
                "First show morning fog among trees for three seconds, then a stream in a clearing for two.",
                "preferences": {"model": "test-model"},
            },
        )
        assert not accepted.is_error, accepted.structured_content
        receipt = accepted.structured_content
        root_id = receipt["run_ids"][0]

        def complete_the_first_decision():
            with control_session_factory()() as session:
                assert tick(session, "film-controller") == root_id
                root = session.get(Run, root_id)
                assert root.status == "waiting_for_tool"
                decision_id = root.metadata_json["decision_run_id"]
            with control_session_factory()() as session:
                assert tick(session, "film-decision") == decision_id
                assert session.get(Run, decision_id).status == "succeeded"

        await asyncio.to_thread(complete_the_first_decision)
        notifications = []

        async def record_progress(_value, _total, message):
            notifications.append(message)

        waiting = await sdk.call_tool(
            "wait_for_result",
            {"operation_id": receipt["operation_id"], "wait_seconds": 0.05},
            progress_callback=record_progress,
        )
        assert not waiting.is_error
        state = waiting.structured_content
        assert state["status"] == "queued" and notifications == ["queued"]
        assert state["run_status"] == "waiting_for_tool" and not state["terminal"]
        assert state["next_action"]["operation_id"] == receipt["operation_id"]

        await asyncio.to_thread(drain)
        result = (
            await sdk.call_tool("get_status", {"operation_id": receipt["operation_id"]})
        ).structured_content
        assert result["status"] == "succeeded", result
        assert result["assistant_message"] == "Your forest film is ready."
        [media] = result["media_jobs"]
        assert media["duration_seconds"] == 5 and media["completed_segments"] == media["total_segments"] == 2
        assert media["scenes"] == [
            {
                "index": index,
                "duration_seconds": scene["duration_seconds"],
                "status": "succeeded",
                "completed_segments": 1,
                "total_segments": 1,
            }
            for index, scene in enumerate(scenes)
        ]
        plan = operator.get(f"/api/media/jobs/{media['task_id']}").raise_for_status().json()
        assert plan["request"]["composition_mode"] == "shots" and plan["request"]["scenes"] == scenes
        with control_session_factory()() as session:
            shots = [session.get(Run, run_id).parameters for run_id in video_bridge]
            assert [shot["scene_index"] for shot in shots] == [0, 1]
            assert [shot["prompt"] for shot in shots] == [
                f"A quiet forest in natural light\n\n{scene['prompt']}" for scene in scenes
            ]
        [film] = result["artifacts"]
        assert film["id"] == media["final_artifact_id"]
        original = (await http.get(film["download_url"])).raise_for_status()
        assert hashlib.sha256(original.content).hexdigest() == film["sha256"]


@pytest.mark.asyncio
async def test_chat_compact_receipt_identifies_final_film_on_a_later_page(
    video_bridge,  # noqa: F811
    react_model,
    monkeypatch,
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from io import BytesIO

    import av
    import httpx2
    from app import mcp_protocol
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    subjects = ["fog", "a stream", "leaves", "a tree", "a rock"]
    react_model["immediate"] = [
        {"kind": "video", "count": len(subjects), "description": "Five separate one-second forest clips"}
    ]
    react_model["actions"] = [
        *(
            react_action("video_generate", instruction=f"A forest clip showing {subject}", duration_seconds=1)
            for subject in subjects
        ),
        "Thought: All five clips are ready.\nAnswer: Your five clips are ready.",
    ]
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator)["token"]
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        submitted = await sdk.call_tool(
            "chat",
            {
                "message": "Create five separate one-second forest clips showing "
                + ", ".join(subjects)
                + ".",
                "preferences": {"model": "test-model"},
            },
        )
        assert not submitted.is_error, submitted.structured_content
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        await asyncio.to_thread(drain)
        first = await sdk.call_tool("get_status", {**operation, "artifact_cursor": {}, "artifact_limit": 4})
        assert not first.is_error, first.structured_content
        first_page = first.structured_content
        assert first_page["terminal"] and first_page["status"] == "succeeded", first_page["error"]
        assert len(video_bridge) == len(first_page["media_jobs"]) == len(subjects)
        outputs = [
            {key: job[key] for key in ("task_id", "kind", "final_artifact_id")}
            for job in first_page["media_jobs"]
        ]
        assert [artifact["id"] for artifact in first_page["artifacts"]] == [
            output["final_artifact_id"] for output in outputs[:4]
        ]

        next_page = {**operation, "artifact_cursor": first_page["next_artifact_cursor"], "artifact_limit": 1}
        full = await sdk.call_tool("get_status", next_page)
        assert not full.is_error and full.structured_content["next_artifact_cursor"] is None
        [film] = full.structured_content["artifacts"]
        assert film["id"] == outputs[-1]["final_artifact_id"]
        full_size = len(
            mcp_protocol.tool_result(full.structured_content)
            .model_dump_json(by_alias=True, exclude_unset=True)
            .encode()
        )
        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
            compact = await sdk.call_tool("get_status", next_page)
            assert not compact.is_error and mcp_protocol.fits_event(compact)
        receipt = json.loads(compact.content[0].text)
        assert receipt["artifact_ids"] == [film["id"]] and receipt["next_artifact_cursor"] is None
        assert receipt["media_outputs_truncated"] is True
        assert receipt["media_outputs"] == [outputs[-1], *outputs[:3]]

        final_id = receipt["media_outputs"][0]["final_artifact_id"]
        result = await sdk.call_tool("get_artifact", {"artifact_id": final_id, "delivery": "download"})
        assert not result.is_error and result.structured_content["operation_id"] == operation["operation_id"]
        downloaded = (await http.get(result.structured_content["download_url"])).raise_for_status().content
        assert hashlib.sha256(downloaded).hexdigest() == film["sha256"]
        with av.open(BytesIO(downloaded)) as media:
            assert sum(1 for _ in media.decode(video=0)) == 24


@pytest.mark.asyncio
async def test_standards_client_sees_running_shot_and_waiting_sibling(video_bridge, monkeypatch):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from concurrent.futures import ThreadPoolExecutor

    import httpx2
    from ai_station_runner import app as host_app
    from app import mcp_protocol, mcp_results
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_parallel_media_shots import await_state, hold_videos, stage_ids, work

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["video", "artifacts"])["token"]
    start_video = host_app.start_video
    gates = hold_videos(monkeypatch, devices=(7,))

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        request = {
            "prompt": "Independent shots of a forest",
            "duration_seconds": 5,
            "composition_mode": "shots",
            "scenes": [
                {"prompt": "Morning fog among trees", "duration_seconds": 3},
                {"prompt": "A stream in a clearing", "duration_seconds": 2},
            ],
            "width": 128,
            "height": 128,
            "idempotency_key": "parallel-shot-status",
        }
        accepted = await sdk.call_tool("generate_video", request)
        assert not accepted.is_error, accepted.structured_content
        operation_id = accepted.structured_content["operation_id"]
        task_id = accepted.structured_content["task_id"]
        metadata = client.get(f"/api/media/jobs/{task_id}").raise_for_status().json()
        assert metadata["request"]["composition_mode"] == "shots"
        assert metadata["request"]["scenes"] == request["scenes"]
        changed = await sdk.call_tool(
            "generate_video",
            {**request, "scenes": [request["scenes"][0]]},
        )
        assert changed.is_error and changed.structured_content["status_code"] == 422
        short = await sdk.call_tool(
            "generate_video",
            {"prompt": request["prompt"], "composition_mode": "shots", "frames": 49},
        )
        assert short.is_error and short.structured_content["status_code"] == 422
        assert short.structured_content["fields"][0]["type"] == "video_composition_requires_duration"
        replayed = await sdk.call_tool("generate_video", request)
        assert replayed.structured_content["operation_id"] == operation_id
        [first_shot, second_shot], _ = stage_ids(client, task_id)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(work, "held-first-shot")
            try:
                await asyncio.to_thread(
                    await_state, client, task_id, lambda job: job["running_segments"] == 1, [first]
                )
                assert await asyncio.to_thread(work, "blocked-second-shot") == second_shot
                assert video_bridge == [first_shot]

                result = await sdk.call_tool("get_status", {"operation_id": operation_id})
                assert not result.is_error, result.structured_content
                receipt = result.structured_content
                assert receipt["resource_wait"]["run_id"] == second_shot
                assert receipt["resource_wait"]["reason"] == "gpu"
                assert receipt["media_jobs"][0]["status"] == "generating"
                assert receipt["status"] == "running" and not receipt["terminal"]
                [active, waiting] = receipt["media_jobs"][0]["scenes"]
                assert active == {
                    "index": 0,
                    "duration_seconds": 3,
                    "status": "running",
                    "completed_segments": 0,
                    "total_segments": 1,
                }
                assert waiting == {
                    "index": 1,
                    "duration_seconds": 2,
                    "status": "queued",
                    "completed_segments": 0,
                    "total_segments": 1,
                    "resource_wait": {"run_id": second_shot, "reason": "gpu"},
                }
                browser_job = client.get(f"/api/media/jobs/{task_id}").raise_for_status().json()
                assert browser_job["scenes"][1]["resource_wait"] == receipt["resource_wait"]
                progress = []

                async def receive_progress(_value, _total, message):
                    progress.append(message)

                waited = await sdk.call_tool(
                    "wait_for_result",
                    {"operation_id": operation_id, "wait_seconds": 0.1},
                    progress_callback=receive_progress,
                )
                assert waited.structured_content["media_jobs"][0]["scenes"] == [active, waiting]
                assert progress == [
                    f"running, Run {second_shot} waiting for GPU, "
                    "0/2 media segments complete, 0/2 scenes complete, 1 scene active"
                ]

                with monkeypatch.context() as limits:
                    limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
                    limits.setattr(mcp_results, "assistant_text", lambda *_: "\x1b" * 31_000)
                    compact = await sdk.call_tool("get_status", {"operation_id": operation_id})
                    assert not compact.is_error and mcp_protocol.fits_event(compact)
                assert compact.structured_content["details_truncated"]
                assert compact.structured_content["media_jobs"][0]["scenes"] == [active, waiting]
                compact_text = json.loads(compact.content[0].text)
                assert compact_text["resource_wait"]["run_id"] == second_shot
                assert compact_text["media_progress"] == {
                    "completed_segments": 0,
                    "total_segments": 2,
                    "completed_scenes": 0,
                    "total_scenes": 2,
                    "running_scenes": 1,
                    "failed_scenes": 0,
                }
            finally:
                for gate in gates.values():
                    gate.touch()
                await asyncio.to_thread(first.result, 15)

        parked = (await sdk.call_tool("get_status", {"operation_id": operation_id})).structured_content
        assert parked["status"] == "waiting_for_resources" and not parked["terminal"]
        assert parked["media_jobs"][0]["completed_segments"] == 1
        assert [scene["status"] for scene in parked["media_jobs"][0]["scenes"]] == ["succeeded", "queued"]
        monkeypatch.setattr(host_app, "start_video", start_video)
        await asyncio.to_thread(drain)
        finished = (await sdk.call_tool("get_status", {"operation_id": operation_id})).structured_content
        assert finished["terminal"] and finished["status"] == "succeeded", finished["error"]
        assert [
            (scene["status"], scene["completed_segments"], scene.get("resource_wait"))
            for scene in finished["media_jobs"][0]["scenes"]
        ] == [("succeeded", 1, None), ("succeeded", 1, None)]
        assert video_bridge == [first_shot, second_shot]
        [film] = finished["artifacts"]
        assert film["type"] == "video" and film["duration_seconds"] == 5
        original = (await http.get(film["download_url"])).raise_for_status()
        assert hashlib.sha256(original.content).hexdigest() == film["sha256"]


@pytest.mark.asyncio
async def test_resumed_film_reports_a_failed_scene_while_its_sibling_runs(video_bridge, monkeypatch):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.executors import EXECUTORS
    from app.models import Run, Task
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_parallel_media_shots import await_state, hold_videos, work

    class FailedShot:
        def __init__(self, message):
            self.message = message

        def execute(self, _session, _run):
            raise ValueError(self.message)

    def fail_first_shot(task_id, message):
        with control_session_factory()() as session:
            plan = session.get(Task, task_id).metadata_json["media_plan"]
            executors = {**EXECUTORS, "wan_video": FailedShot(message)}
            first, second = plan["segment_run_ids"]
            assert tick(session, "failed-shot", executors=executors) == first
            assert session.get(Run, first).status == "failed"
            return first, second, plan["compose_run_id"]

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["video", "artifacts"])["token"]
    gates = hold_videos(monkeypatch, devices=(7,))
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        args = {
            "prompt": "Independent morning shots",
            "duration_seconds": 4,
            "composition_mode": "shots",
            "scenes": [
                {"prompt": "A meadow", "duration_seconds": 2},
                {"prompt": "A creek", "duration_seconds": 2},
            ],
            "width": 128,
            "height": 128,
            "translation": {"mode": "off"},
            "idempotency_key": "resumed-failed-scene",
        }
        accepted = (await sdk.call_tool("generate_video", args)).structured_content
        task_id = accepted["task_id"]
        operation = {"operation_id": accepted["operation_id"]}
        first_attempt, _, _ = await asyncio.to_thread(fail_first_shot, task_id, "Earlier fixture failure")
        client.post(f"/api/media/jobs/{task_id}/cancel").raise_for_status()
        client.post(
            f"/api/media/jobs/{task_id}/resume",
            json={"expected_revision": 1, "client_request_id": str(uuid4())},
        ).raise_for_status()
        failure_message = "Replacement shot fixture failed"
        failed, viable, assemble = await asyncio.to_thread(fail_first_shot, task_id, failure_message)
        assert failed != first_attempt
        error = {"type": "ValueError", "message": failure_message, "run_id": failed}

        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(work, "viable-shot")
            try:
                await asyncio.to_thread(
                    await_state, client, task_id, lambda job: job["running_segments"] == 1, [running]
                )
                notifications = []

                async def receive_progress(_value, _total, message):
                    notifications.append(message)

                active = await sdk.call_tool(
                    "wait_for_result", {**operation, "wait_seconds": 0.1}, progress_callback=receive_progress
                )
                result = active.structured_content
                assert result["status"] == "running" and not result["terminal"] and result["error"] is None
                [job] = result["media_jobs"]
                assert (
                    job["revision"] == 2
                    and result["next_action"]["operation_id"] == operation["operation_id"]
                )
                [failed_scene, running_scene] = job["scenes"]
                assert failed_scene["status"] == "failed" and failed_scene["error"] == error
                assert running_scene["status"] == "running" and "error" not in running_scene
                assert notifications == [
                    "running, 0/2 media segments complete, 0/2 scenes complete, 1 scene active, 1 scene failed"
                ]
            finally:
                for gate in gates.values():
                    gate.touch()
                assert await asyncio.to_thread(running.result, 15) == viable

        assert await asyncio.to_thread(work, "assemble-failed-fixture") == assemble
        finished = (await sdk.call_tool("get_status", operation)).structured_content
        assert finished["status"] == "failed" and finished["terminal"] and finished["error"] == error
        [job] = finished["media_jobs"]
        assert job["completed_segments"] == 1
        assert [scene["status"] for scene in job["scenes"]] == ["failed", "succeeded"]
        assert job["scenes"][0]["error"] == error
        assert finished["artifacts"] == [] and video_bridge == [viable]
        assert (await sdk.call_tool("generate_video", args)).structured_content == finished


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("seconds", "completes"),
    [(4, False), (0.1, False), (0.1, True)],
    ids=["continuing-polls", "last-poll-active", "last-poll-completed"],
)
async def test_wait_reports_video_segments_even_on_the_last_poll(
    film_bridge, monkeypatch, seconds, completes
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["video", "artifacts"])["token"]
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        video_request = {
            "prompt": "A forest",
            "duration_seconds": 12,
            "width": 128,
            "height": 128,
            "idempotency_key": "segmented-video",
        }
        accepted = await sdk.call_tool("generate_video", video_request)
        assert not accepted.is_error, accepted.structured_content
        operation = accepted.structured_content
        operation_id = operation["operation_id"]
        # An explicitly supplied default is still invalid with duration_seconds.
        rejected = await sdk.call_tool("generate_video", {**video_request, "frames": 49})
        assert rejected.is_error and rejected.structured_content["status_code"] == 422
        assert rejected.structured_content["fields"][0]["type"] == "video_length_conflict"
        replayed = await sdk.call_tool("generate_video", {**video_request, "composition_mode": "continuous"})
        assert replayed.structured_content["operation_id"] == operation_id
        [planned] = operation["media_jobs"]
        total = planned["total_segments"]
        assert operation["status"] == "queued" and planned["completed_segments"] == 0 and total > 2
        original_call = mcp_protocol.scoped_call
        poll_count = 0

        def advance_before_poll(request, tool, args):
            nonlocal poll_count
            if tool is TOOLS["get_status"] and str(args.operation_id) == operation_id:
                poll_count += 1
                if poll_count == 1:
                    for _ in range(total if completes else 2):
                        with control_session_factory()() as session:
                            run_id = tick(session, "mcp video progress fixture")
                            stage = session.get(Run, run_id)
                            assert stage.executor_type == "wan_video" and stage.status == "succeeded"
                    if completes:
                        with control_session_factory()() as session:
                            run_id = tick(session, "mcp video assembly fixture")
                            assembly = session.get(Run, run_id)
                            assert (
                                assembly.executor_type == "media_compose" and assembly.status == "succeeded"
                            )
            return original_call(request, tool, args)

        progress = []

        async def receive_progress(value, maximum, message):
            progress.append((value, maximum, message))

        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "scoped_call", advance_before_poll)
            waited = await sdk.call_tool(
                "wait_for_result",
                {"operation_id": operation_id, "wait_seconds": seconds},
                progress_callback=receive_progress,
            )
        assert not waited.is_error, waited.structured_content
        if seconds < 1:
            assert poll_count == 1
        else:
            assert poll_count >= 2
        status = "succeeded" if completes else "queued"
        completed = total if completes else 2
        assert [message for _, _, message in progress] == [
            f"queued, 0/{total} media segments complete",
            f"{status}, {completed}/{total} media segments complete",
        ]
        assert 0 <= progress[0][0] < progress[1][0] <= seconds
        assert all(maximum == seconds for _, maximum, _ in progress)
        assert (
            waited.structured_content["terminal"] is completes
            and waited.structured_content["status"] == status
        )
        assert waited.structured_content["media_jobs"][0]["completed_segments"] == completed

        await asyncio.to_thread(drain)
        finished = await sdk.call_tool("get_status", {"operation_id": operation_id})
        payload = finished.structured_content
        assert payload["status"] == "succeeded"
        [job] = payload["media_jobs"]
        assert job["completed_segments"] == total
        [artifact] = payload["artifacts"]
        assert job["final_artifact_id"] == artifact["id"]
        past_end = await sdk.call_tool("get_status", {"operation_id": operation_id, "artifact_offset": 1})
        assert past_end.structured_content["artifacts"] == []
        assert past_end.structured_content["media_jobs"] == [job]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["initial", "initial-zero", "poll"])
async def test_slow_wait_read_releases_response_and_holds_slot_until_completion(monkeypatch, phase):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from threading import Event

    import httpx2
    from app import mcp_limits, mcp_protocol
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import McpOperation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    entered, release = Event(), Event()
    calls = []
    original_call = mcp_protocol.scoped_call
    original_read = mcp_protocol.bounded_status_read
    blocked = TOOLS["get_status" if phase == "poll" else "wait_for_result"]
    unavailable = {
        "status_code": 503,
        "error": "Operation status is temporarily unavailable. Retry with the same operation ID.",
    }

    def slow_status(request, tool, args):
        if tool is blocked:
            calls.append(str(args.operation_id))
            entered.set()
            assert release.wait(timeout=5), "Fixture did not release the blocked read"
        return original_call(request, tool, args)

    async def bound_stalled_read(request, tool, args, budget):
        # Shorten the deadline only while exercising the injected stall.
        if tool is blocked and not release.is_set():
            budget = min(budget, 0.2)
        return await original_read(request, tool, args, budget)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat", {"message": "Fixture work", "preferences": {"model": "fixture"}}
        )
        assert not accepted.is_error and accepted.structured_content.get("status") == "queued", (
            accepted.structured_content
        )
        monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_WAIT_READS", 1)
        monkeypatch.setattr(mcp_protocol, "scoped_call", slow_status)
        monkeypatch.setattr(mcp_protocol, "bounded_status_read", bound_stalled_read)
        operation_id = accepted.structured_content["operation_id"]
        args = {
            "operation_id": operation_id,
            "artifact_limit": 1,
            # Give initial authorization and progress time to finish before testing the poll deadline.
            "wait_seconds": {"initial": 0.05, "initial-zero": 0, "poll": 1.0}[phase],
        }
        waiting = asyncio.create_task(sdk.call_tool("wait_for_result", args))
        try:
            assert await asyncio.to_thread(entered.wait, 3), (
                waiting.result().structured_content if waiting.done() else "The blocked read did not start"
            )
            completed, _ = await asyncio.wait({waiting}, timeout=1)
            assert waiting in completed, "A stalled status read delayed the wait response"
            receipt = waiting.result()
            if phase == "poll":
                assert not receipt.is_error and receipt.structured_content["status_stale"]
                assert receipt.structured_content["operation_id"] == operation_id
                assert receipt.structured_content["next_action"]["artifact_limit"] == 1
                assert "artifacts" not in receipt.structured_content
            else:
                assert receipt.is_error and receipt.structured_content == unavailable
            second = await sdk.call_tool("wait_for_result", args)
            assert second.is_error and second.structured_content == unavailable
            if phase != "poll":
                current = await sdk.call_tool("get_status", {"operation_id": operation_id})
                assert not current.is_error and current.structured_content["status"] == "queued"
            assert calls == [operation_id]
        finally:
            release.set()
            await waiting
        active_reads = list(app.state.mcp_admission.wait_reads)
        await asyncio.gather(*active_reads)
        refreshed = await sdk.call_tool("wait_for_result", args)
        assert not refreshed.is_error and "status_stale" not in refreshed.structured_content
        assert refreshed.structured_content["status"] == "queued" and calls == [operation_id] * 2
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
@pytest.mark.parametrize("late_error", [False, True], ids=["finishes", "late-error"])
async def test_stalled_get_status_releases_the_response_and_preserves_a_wait_read(
    monkeypatch, modern, late_error
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from threading import Event
    from time import sleep

    import httpx2
    from app import mcp_limits, mcp_protocol
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import McpOperation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    entered, release = Event(), Event()
    calls = []
    original_call = mcp_protocol.scoped_call
    original_read = mcp_protocol._read_with_budget

    def stall_poll(request, tool, args):
        if tool is TOOLS["get_status"]:
            calls.append(str(args.operation_id))
            entered.set()
            assert release.wait(5), "The test did not release its stalled poll"
            if late_error and len(calls) == 1:
                error = sqlite3.OperationalError("Fixture poll failed after the response")
                error.sqlite_errorcode = sqlite3.SQLITE_IOERR
                raise OperationalError(None, None, error)
            if len(calls) == 2:
                # The recovery read may finish within the production budget even
                # if it is slower than the deliberately shortened stall budget.
                sleep(0.35)
        return original_call(request, tool, args)

    async def bound_stalled_poll(read, request, tool, args, budget, start_read):
        if (
            tool is TOOLS["get_status"]
            and start_read == request.app.state.mcp_admission.start_poll_read
            and not release.is_set()
        ):
            budget = min(budget, 0.2)
        return await original_read(read, request, tool, args, budget, start_read)

    unavailable = {
        "status_code": 503,
        "error": "Operation status is temporarily unavailable. Retry with the same operation ID.",
    }
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        if modern:
            await sdk.discover()
        else:
            await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Keep this fixture available for polling.",
                "preferences": {"model": "fixture"},
                "idempotency_key": "direct-poll-fixture",
            },
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation_id = accepted.structured_content["operation_id"]
        args = {"operation_id": operation_id, "artifact_offset": 1, "artifact_limit": 1}
        monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_POLL_READS", 1)
        monkeypatch.setattr(mcp_protocol, "scoped_call", stall_poll)
        monkeypatch.setattr(mcp_protocol, "_read_with_budget", bound_stalled_poll)
        stalled = asyncio.create_task(sdk.call_tool("get_status", args))
        admission = app.state.mcp_admission
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            completed, _ = await asyncio.wait({stalled}, timeout=1)
            assert stalled in completed, "A stalled direct poll exceeded its response budget"
            refused = stalled.result()
            assert refused.is_error and refused.structured_content == unavailable
            assert admission.total_active == 0
            [held_read] = admission.poll_reads
            rejected = await sdk.call_tool("get_status", args)
            assert rejected.is_error and rejected.structured_content == unavailable
            waited = await sdk.call_tool("wait_for_result", {**args, "wait_seconds": 0})
            assert not waited.is_error and waited.structured_content["operation_id"] == operation_id
            assert waited.structured_content["next_action"]["artifact_offset"] == 1
            assert calls == [operation_id]
        finally:
            release.set()
            await stalled
        [completed_read] = await asyncio.gather(held_read, return_exceptions=True)
        if late_error:
            assert isinstance(completed_read, OperationalError)
        else:
            observed, _ = completed_read
            assert observed["operation_id"] == operation_id
        assert not admission.poll_reads
        refreshed = await sdk.call_tool("get_status", args)
        assert not refreshed.is_error and refreshed.structured_content == waited.structured_content
        assert calls == [operation_id, operation_id]
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "page"),
    [
        pytest.param("chat", {}, id="chat"),
        pytest.param("wait_for_result", {}, id="wait_for_result"),
        pytest.param(
            "wait_for_result",
            {"artifact_offset": 1, "artifact_limit": 2, "assistant_message_offset": 0},
            id="selected-page",
        ),
        pytest.param("wait_for_result", {"artifact_cursor": {}, "artifact_limit": 2}, id="cursor-page"),
        pytest.param(
            "wait_for_result",
            {
                "artifact_cursor": {
                    "after": "2026-07-28T08:30:00Z",
                    "after_id": "00000000-0000-0000-0000-000000000001",
                },
                "artifact_limit": 2,
                "assistant_message_offset": 0,
            },
            id="continued-cursor-and-reply",
        ),
    ],
)
@pytest.mark.parametrize("failure", ["busy", "io_error", "projection_error"])
@pytest.mark.parametrize("first_modern", [False, True], ids=["legacy-first", "modern-first"])
async def test_busy_wait_preserves_accepted_receipt_for_reconnect(
    monkeypatch, tool_name, page, failure, first_modern
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.mcp_results import StatusRequest
    from app.mcp_tools import TOOLS
    from app.models import McpOperation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_worker_database_busy import error

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    endpoint = "http://127.0.0.1:8765/mcp"
    chat = {"message": "Fixture work", "preferences": {"model": "fixture"}}
    polls = []
    original_call = mcp_protocol.scoped_call

    def failed_status(request, tool, args):
        if tool is TOOLS["get_status"] and not (tool_name == "chat" and isinstance(args, StatusRequest)):
            polls.append((str(args.operation_id), getattr(args, "assistant_message_offset", None)))
            if failure == "projection_error":
                raise ValueError("Synthetic non-database status projection failure")
            raise error(sqlite3.SQLITE_BUSY if failure == "busy" else sqlite3.SQLITE_IOERR)
        return original_call(request, tool, args)

    @asynccontextmanager
    async def connected(*, modern):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            if modern:
                await sdk.discover()
                assert sdk.protocol_version == "2026-07-28"
            else:
                initialized = await sdk.initialize()
                assert initialized.protocol_version == "2025-11-25"
            yield sdk

    async with app.router.lifespan_context(app):
        async with connected(modern=first_modern) as sdk:
            arguments = chat
            if tool_name == "wait_for_result":
                accepted = await sdk.call_tool("chat", chat)
                assert not accepted.is_error
                arguments = {"operation_id": accepted.structured_content["operation_id"], **page}
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "scoped_call", failed_status)
                waited = await sdk.call_tool(tool_name, {**arguments, "wait_seconds": 0.05})
            assert not waited.is_error, waited.structured_content
            receipt = waited.structured_content
            operation_id = receipt["operation_id"]
            assert polls == [(operation_id, page.get("assistant_message_offset"))]
            text_receipt = json.loads(waited.content[0].text)
            assert text_receipt == receipt
            poll_arguments = text_receipt["next_action"]
            poll_tool = poll_arguments.pop("tool")
            assert poll_tool == "get_status"
            assert poll_arguments.pop("suggested_poll_interval_seconds") == 3
            assert poll_arguments == {"operation_id": operation_id, **page}
        async with connected(modern=not first_modern) as sdk:
            status = await sdk.call_tool(poll_tool, poll_arguments)
            assert not status.is_error
            current = status.structured_content
            assert current["status"] == "queued" and "status_stale" not in current
            assert ("next_artifact_offset" in current) is ("artifact_offset" in page)
            assert ("next_artifact_cursor" in current) is ("artifact_cursor" in page)
            assert current.get("assistant_message_offset") == page.get("assistant_message_offset")
            assert receipt == {
                key: current[key]
                for key in ("operation_id", "conversation_id", "task_id", "status", "terminal", "next_action")
            } | {"status_stale": True}
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["chat", "generate_video"])
async def test_sdk_receipt_is_durable_while_initial_status_projection_stalls(
    monkeypatch,
    video_bridge,  # noqa: F811
    tool_name,
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from contextlib import closing
    from threading import Event

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory, get_engine
    from app.models import McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator, profile="extended")["token"]
    entered, release = Event(), Event()
    original = mcp_results.operation_runs

    def stalled_projection(session, root):
        entered.set()
        assert release.wait(5), "Fixture did not release the status projection"
        return original(session, root)

    monkeypatch.setattr(mcp_results, "operation_runs", stalled_projection)
    monkeypatch.setattr(mcp_protocol, "WAIT_READ_TIMEOUT", 0.15)
    arguments = (
        {"message": "Synthetic accepted operation", "preferences": {"model": "fixture"}}
        if tool_name == "chat"
        else {"prompt": "A lake", "duration_seconds": 1, "width": 128, "height": 128}
    ) | {"idempotency_key": "projection-delay", "wait_seconds": 10}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        submission = asyncio.create_task(sdk.call_tool(tool_name, arguments))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            # Taking a second writer lock checks the scheduler boundary while the projection is still blocked.
            with closing(sqlite3.connect(get_engine().url.database, timeout=0.05)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                [(operation_id, run_id)] = writer.execute("SELECT id, run_id FROM mcp_operations")
                writer.rollback()
            completed, _ = await asyncio.wait({submission}, timeout=1)
            assert submission in completed, "Projection delayed the accepted operation receipt"
            receipt = submission.result()
            assert not receipt.is_error
            assert receipt.structured_content["operation_id"] == operation_id
            assert receipt.structured_content["status_stale"] is True
            assert (
                "status" not in receipt.structured_content and "artifacts" not in receipt.structured_content
            )
            assert receipt.structured_content["next_action"] == {
                "tool": "get_status",
                "operation_id": operation_id,
                "suggested_poll_interval_seconds": 3,
            }
        finally:
            release.set()
            if not submission.done():
                submission.cancel()
            await asyncio.gather(submission, return_exceptions=True)
        assert len(app.state.mcp_admission.wait_reads) <= 1
        await asyncio.gather(*list(app.state.mcp_admission.wait_reads))
        current = await sdk.call_tool("get_status", {"operation_id": operation_id})
        assert not current.is_error and current.structured_content["status"] == "queued"
        assert run_id in current.structured_content["run_ids"]
        replay = await sdk.call_tool(tool_name, {**arguments, "wait_seconds": 0})
        assert not replay.is_error and replay.structured_content == current.structured_content
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]
        assert set(session.scalars(select(Run.id))) == set(current.structured_content["run_ids"])
    assert video_bridge == []


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
@pytest.mark.parametrize("revoke", [False, True], ids=["current", "revoked"])
@pytest.mark.parametrize("failure", ["database", "projection"])
async def test_sdk_rechecks_committed_receipt_after_status_database_error(
    monkeypatch, caplog, modern, revoke, failure
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from threading import Event

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.models import McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    integration_id = grant["credential"]["id"]
    entered, release = Event(), Event()
    marker = "synthetic status projection error detail"

    def failed_projection(*_args):
        entered.set()
        assert release.wait(5), "Fixture did not release the status projection"
        if failure == "projection":
            raise ValueError(marker)
        raise OperationalError(None, None, sqlite3.OperationalError(marker))

    monkeypatch.setattr(mcp_protocol, "WAIT_READ_TIMEOUT", 4)
    arguments = {
        "message": "Synthetic status recovery",
        "preferences": {"model": "fixture"},
    }
    if failure == "database":
        arguments["idempotency_key"] = "status-read-error"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {grant['token']}"},
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        if modern:
            await sdk.discover()
        else:
            await sdk.initialize()
        await sdk.list_tools()
        with monkeypatch.context() as failed:
            failed.setattr(mcp_results, "operation_runs", failed_projection)
            submission = asyncio.create_task(sdk.call_tool("chat", arguments))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                with control_session_factory()() as session:
                    accepted = session.scalars(select(McpOperation)).one()
                    operation_id, run_id = accepted.id, accepted.run_id
                    conversation_id, task_id = accepted.conversation_id, accepted.task_id
                if revoke:
                    operator.delete(f"{CREDENTIALS}/{integration_id}").raise_for_status()
            finally:
                release.set()
            result = await submission
            if failure == "projection" and not revoke:
                unavailable = await sdk.call_tool("get_status", {"operation_id": operation_id})
                assert unavailable.is_error and unavailable.structured_content == {
                    "error": "AI Station could not complete the MCP tool request",
                    "status_code": 500,
                }

        assert marker not in result.model_dump_json() and marker not in caplog.text
        if revoke:
            assert result.is_error and result.structured_content["status_code"] == 401
            assert operation_id not in result.model_dump_json()
        else:
            assert not result.is_error
            assert result.structured_content == {
                "operation_id": operation_id,
                "conversation_id": conversation_id,
                "task_id": task_id,
                "status_stale": True,
                "next_action": {
                    "tool": "get_status",
                    "operation_id": operation_id,
                    "suggested_poll_interval_seconds": 3,
                },
            }
            current = await sdk.call_tool("get_status", {"operation_id": operation_id})
            assert not current.is_error and current.structured_content["status"] == "queued"
            assert current.structured_content["run_ids"] == [run_id]
            if "idempotency_key" in arguments:
                replay = await sdk.call_tool("chat", arguments)
                assert not replay.is_error and replay.structured_content == current.structured_content

    [logged] = [
        json.loads(record.getMessage().removeprefix("mcp_status_projection_failed "))
        for record in caplog.records
        if record.name == "uvicorn.error.mcp"
        and record.getMessage().startswith("mcp_status_projection_failed ")
    ]
    assert logged["operation_id"] == operation_id and logged["integration_id"] == integration_id
    assert logged["error_type"] == ("OperationalError" if failure == "database" else "ValueError")
    assert logged["tool_name"] == "chat"
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]
        assert list(session.scalars(select(Run.id))) == [run_id]


@pytest.mark.asyncio
async def test_sdk_stop_is_durable_while_status_projection_stalls(video_bridge, monkeypatch):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from contextlib import closing
    from datetime import timedelta
    from threading import Event

    import httpx2
    from app import mcp_limits, mcp_protocol, mcp_results
    from app.db import control_session_factory, get_engine, utcnow
    from app.events import list_events
    from app.models import Run
    from app.recovery import recover_stale
    from app.runs import claim_next, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator, profile="extended")["token"]
    entered, release = Event(), Event()
    original = mcp_results.operation_runs
    normal_read_timeout = mcp_protocol.WAIT_READ_TIMEOUT

    def stalled_projection(session, root):
        entered.set()
        assert release.wait(5), "Fixture did not release the status projection"
        return original(session, root)

    class StoppedVideo:
        def inspect_process(self, run_id):
            assert run_id == child_id
            return {"run_id": run_id, "executor": "wan_video", "alive": False, "cleanup_confirmed": True}

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "generate_video", {"prompt": "A lake", "duration_seconds": 1, "width": 128, "height": 128}
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        with control_session_factory()() as session:
            child = claim_next(session, "mcp-stop-projection-fixture")
            assert child.executor_type == "wan_video" and child.id in accepted.structured_content["run_ids"]
            transition(session, child, RunStatus.PREPARING, event_type="fixture.preparing")
            transition(session, child, RunStatus.RUNNING, event_type="fixture.running")
            child.metadata_json = {**child.metadata_json, "dispatch_attempted": True}
            child_id = child.id
            session.commit()
        monkeypatch.setattr(mcp_results, "operation_runs", stalled_projection)
        monkeypatch.setattr(mcp_protocol, "WAIT_READ_TIMEOUT", 0.15)
        monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_WAIT_READS", 1)
        stopping = asyncio.create_task(sdk.call_tool("cancel", operation))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            with closing(sqlite3.connect(get_engine().url.database, timeout=0.05)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                assert writer.execute("SELECT status FROM runs WHERE id = ?", (child_id,)).fetchone() == (
                    "cancel_requested",
                )
                writer.rollback()
            completed, _ = await asyncio.wait({stopping}, timeout=1)
            assert stopping in completed, "Projection delayed acknowledgment of the committed Stop"
            receipt = stopping.result()
            assert not receipt.is_error and receipt.structured_content == {
                **operation,
                "conversation_id": accepted.structured_content["conversation_id"],
                "task_id": accepted.structured_content["task_id"],
                "status_stale": True,
                "next_action": {"tool": "get_status", **operation, "suggested_poll_interval_seconds": 3},
            }
            repeated = await asyncio.wait_for(sdk.call_tool("cancel", operation), timeout=1)
            assert not repeated.is_error and repeated.structured_content == receipt.structured_content
            with control_session_factory()() as session:
                session.get(Run, child_id).lease_expires_at = utcnow() - timedelta(seconds=1)
                session.commit()
                assert recover_stale(session, runner=StoppedVideo()) == [child_id]
                session.commit()
                assert session.get(Run, child_id).status == "canceled"
                assert (
                    sum(item.event_type == "task.stop_requested" for item in list_events(session, child_id))
                    == 1
                )
        finally:
            release.set()
            if not stopping.done():
                stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)
        await asyncio.gather(*list(app.state.mcp_admission.wait_reads))
        assert not app.state.mcp_admission.wait_reads
        monkeypatch.setattr(mcp_protocol, "WAIT_READ_TIMEOUT", normal_read_timeout)
        refreshed = await sdk.call_tool("get_status", operation)
        assert not refreshed.is_error and refreshed.structured_content["status"] == "canceled"
        assert (
            refreshed.structured_content["terminal"] and child_id in refreshed.structured_content["run_ids"]
        )
        assert (await sdk.call_tool("cancel", operation)).structured_content == refreshed.structured_content
    assert video_bridge == []


@pytest.mark.asyncio
async def test_sdk_recovers_receipt_and_retries_stop_after_sqlite_writer_contention():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import sqlite3
    from contextlib import asynccontextmanager, closing

    import httpx2
    from app.db import control_session_factory, get_engine
    from app.models import McpOperation, Run, RunEvent
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import event, select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    request_ids = []

    async def record_response(response):
        if request_id := response.headers.get("x-request-id"):
            request_ids.append(request_id)

    @asynccontextmanager
    async def connected():
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {grant['token']}"},
                event_hooks={"response": [record_response]},
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    def short_timeout(connection, *_):
        connection.execute("PRAGMA busy_timeout=25")

    chat = {
        "message": "Synthetic writer-contention receipt",
        "preferences": {"model": "fixture"},
        "idempotency_key": "writer-fixture-key",
    }
    async with app.router.lifespan_context(app):
        async with connected() as sdk:
            accepted = await sdk.call_tool("chat", chat)
            assert not accepted.is_error
            receipt = accepted.structured_content
            operation = {"operation_id": receipt["operation_id"]}
            [run_id] = receipt["run_ids"]
            engine = get_engine()
            event.listen(engine, "checkout", short_timeout)
            try:
                with closing(sqlite3.connect(engine.url.database)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    saved = await sdk.call_tool("get_status", operation)
                    waited = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
                    replay = await sdk.call_tool("chat", chat)
                    stopped = await sdk.call_tool("cancel", operation)
                    stop_request_id = request_ids[-1]
                    writer.rollback()
            finally:
                event.remove(engine, "checkout", short_timeout)
            assert not saved.is_error and saved.structured_content == receipt
            assert not waited.is_error and waited.structured_content == receipt
            assert replay.is_error and replay.structured_content == {
                "status_code": 503,
                "error": "AI Station is busy. Retry with the same idempotency key",
            }
            assert stopped.is_error and stopped.structured_content == {
                "status_code": 503,
                "error": "AI Station is busy. Retry Stop with the same operation ID.",
            }
            recent = (
                operator.get(SETTINGS).raise_for_status().json()["recent_requests"][grant["credential"]["id"]]
            )
            assert recent["request_id"] == stop_request_id
            assert (recent["http_status"], recent["tool_status_code"], recent["tool_name"]) == (
                200,
                503,
                "cancel",
            )
        async with connected() as sdk:
            current = await sdk.call_tool("get_status", operation)
            assert not current.is_error and current.structured_content == receipt
            assert (await sdk.call_tool("chat", chat)).structured_content == receipt
            stopped = await sdk.call_tool("cancel", operation)
            assert not stopped.is_error and stopped.structured_content["status"] == "canceled"
            assert stopped.structured_content["terminal"]
            assert (await sdk.call_tool("cancel", operation)).structured_content == stopped.structured_content
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation["operation_id"]]
        assert list(session.scalars(select(Run.id))) == [run_id]
        assert (
            len(
                list(
                    session.scalars(
                        select(RunEvent.id).where(
                            RunEvent.run_id == run_id, RunEvent.event_type == "task.stop_requested"
                        )
                    )
                )
            )
            == 1
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "change"),
    [
        ("chat", "rotate"),
        ("chat", "revoke"),
        ("wait_for_result", "rotate"),
        ("wait_for_result", "revoke"),
        ("chat", "authorization-stalls"),
    ],
)
async def test_stale_receipt_rechecks_credentials_when_status_reads_are_full(monkeypatch, tool_name, change):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from threading import Event

    import httpx2
    from app import mcp_http, mcp_limits, mcp_protocol
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    credential = f"{CREDENTIALS}/{grant['credential']['id']}"
    next_read, allow_read, allow_slot = asyncio.Event(), asyncio.Event(), asyncio.Event()
    recheck_started, allow_recheck = Event(), Event()
    bounded_read, authorize = mcp_protocol.bounded_status_read, mcp_http.authorize
    saved = {}

    async def wait_at_projection(request, tool, args, budget):
        if tool is TOOLS["get_status"] and not next_read.is_set():
            saved["operation_id"] = str(args.operation_id)
            next_read.set()
            await asyncio.wait_for(allow_read.wait(), timeout=5)
        return await bounded_read(request, tool, args, budget)

    def stall_reauthorization(request):
        if getattr(request.state, "mcp_integration", None) is not None:
            recheck_started.set()
            assert allow_recheck.wait(5), "Fixture did not release credential recheck"
        return authorize(request)

    monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_WAIT_READS", 1)
    if change == "authorization-stalls":
        monkeypatch.setattr(mcp_http, "authorize", stall_reauthorization)
        monkeypatch.setattr(mcp_protocol, "RECEIPT_AUTH_TIMEOUT", 0.15, raising=False)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        await sdk.list_tools()
        arguments = {
            "message": "Fixture work",
            "preferences": {"model": "fixture"},
            "idempotency_key": "busy-check",
        }
        if tool_name == "wait_for_result":
            accepted = await sdk.call_tool("chat", arguments)
            assert not accepted.is_error
            arguments = {"operation_id": accepted.structured_content["operation_id"], "wait_seconds": 0.05}
        monkeypatch.setattr(mcp_protocol, "bounded_status_read", wait_at_projection)
        pending = asyncio.create_task(sdk.call_tool(tool_name, arguments))
        blocker = None
        try:
            await asyncio.wait_for(next_read.wait(), timeout=3)
            admission = app.state.mcp_admission
            blocker = admission.start_wait_read(allow_slot.wait)
            assert blocker is not None
            if change == "rotate":
                (await asyncio.to_thread(operator.post, credential + "/rotate")).raise_for_status()
            elif change == "revoke":
                (await asyncio.to_thread(operator.delete, credential)).raise_for_status()
            allow_read.set()
            completed, _ = await asyncio.wait({pending}, timeout=2)
            assert pending in completed, "Receipt reauthorization exceeded the test budget"
            denied = pending.result()
            assert denied.is_error
            assert set(denied.structured_content) == {"error", "status_code"}
            assert denied.structured_content["status_code"] == (
                503 if change == "authorization-stalls" else 401
            )
            if change == "authorization-stalls":
                assert recheck_started.is_set() and admission.authorizing == 1
            assert admission.wait_reads == {blocker}
        finally:
            allow_read.set()
            allow_slot.set()
            allow_recheck.set()
            await asyncio.gather(pending, return_exceptions=True)
            if blocker is not None:
                await blocker
            await asyncio.gather(*app.state.mcp_admission.authorization_checks, return_exceptions=True)
        assert admission.authorizing == 0 and not admission.wait_reads and not admission.authorization_checks
    with control_session_factory()() as session:
        [operation] = list(session.scalars(select(McpOperation)))
        assert operation.id == saved["operation_id"]
        assert session.get(Run, operation.run_id).status == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("read_kind", "change"),
    [
        ("status", "rotate"),
        ("wait-receipt", "revoke"),
        ("artifact-metadata", "disable"),
        ("wait-progress", "rotate"),
        ("write-receipt", "rotate"),
    ],
)
async def test_mcp_rechecks_authority_after_a_successful_projection(tmp_path, monkeypatch, read_kind, change):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from threading import Event

    import httpx2
    from app import mcp_protocol
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import McpOperation, Run
    from app.runs import transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    credential_url = f"{CREDENTIALS}/{grant['credential']['id']}"
    entered, release = Event(), Event()
    original = mcp_protocol.scoped_call
    messages = []
    projected_operation = None
    tool_name = {
        "status": "get_status",
        "wait-receipt": "wait_for_result",
        "artifact-metadata": "get_artifact",
        "wait-progress": "wait_for_result",
        "write-receipt": "chat",
    }[read_kind]
    read_tool = "get_status" if read_kind in {"wait-progress", "write-receipt"} else tool_name

    def pause_after_projection(request, tool, args):
        nonlocal projected_operation
        result, inline = original(request, tool, args)
        if read_kind == "wait-progress" and tool is TOOLS["wait_for_result"]:
            assert result["status"] == "queued"
            mark_running(str(args.operation_id))
        if tool is TOOLS[read_tool] and not entered.is_set():
            if read_kind == "wait-progress":
                assert result["status"] == "running"
            if read_kind == "write-receipt":
                assert result["status"] == "queued"
                projected_operation = result["operation_id"]
            entered.set()
            assert release.wait(6), "Fixture did not release the projected result"
        return result, inline

    @asynccontextmanager
    async def connected(bearer_token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {bearer_token}"}
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=8) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    def mark_running(operation_id):
        with control_session_factory()() as session:
            run = session.get(Run, session.get(McpOperation, operation_id).run_id)
            transition(session, run, RunStatus.CLAIMED, event_type="fixture.claimed")
            transition(session, run, RunStatus.PREPARING, event_type="fixture.preparing")
            transition(session, run, RunStatus.RUNNING, event_type="fixture.running")
            session.commit()

    async def on_progress(_elapsed, _total, message):
        messages.append(message)

    async with app.router.lifespan_context(app), asyncio.timeout(15):
        async with connected(token) as sdk:
            await sdk.list_tools()
            if read_kind == "artifact-metadata":
                source = tmp_path / "readable.txt"
                source.write_text("Synthetic Library data.\n", encoding="utf-8")
                with control_session_factory()() as session:
                    artifact = register_file(
                        session,
                        source=source,
                        artifact_type="text",
                        mime_type="text/plain",
                        original_filename=source.name,
                        run_id=None,
                    )
                    arguments = {"artifact_id": artifact.id, "delivery": "download"}
                    session.commit()
            elif read_kind == "write-receipt":
                arguments = {
                    "message": "Fixture",
                    "preferences": {"model": "fixture"},
                    "idempotency_key": "verify-egress",
                }
            else:
                accepted = await sdk.call_tool(
                    "chat", {"message": "Fixture", "preferences": {"model": "fixture"}}
                )
                assert not accepted.is_error
                arguments = {"operation_id": accepted.structured_content["operation_id"]}
                if read_kind.startswith("wait-"):
                    arguments["wait_seconds"] = 2 if read_kind == "wait-progress" else 0
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "scoped_call", pause_after_projection)
                pending = asyncio.create_task(
                    sdk.call_tool(
                        tool_name,
                        arguments,
                        progress_callback=on_progress if read_kind == "wait-progress" else None,
                    )
                )
                try:
                    assert await asyncio.to_thread(entered.wait, 6), (
                        "The status or file snapshot was not projected"
                    )
                    if change == "rotate":
                        changed = await asyncio.to_thread(operator.post, credential_url + "/rotate")
                        replacement = changed.raise_for_status().json()["token"]
                    elif change == "revoke":
                        (await asyncio.to_thread(operator.delete, credential_url)).raise_for_status()
                        replacement = (await asyncio.to_thread(issue, operator))["token"]
                    else:
                        (
                            await asyncio.to_thread(operator.put, SETTINGS, json={"enabled": False})
                        ).raise_for_status()
                        replacement = token
                finally:
                    release.set()
                denied = await pending
            assert denied.is_error and denied.structured_content == {
                "error": "An active integration credential is required",
                "status_code": 401,
            }
            if read_kind == "wait-progress":
                assert messages == ["queued"]
        if change == "disable":
            (await asyncio.to_thread(operator.put, SETTINGS, json={"enabled": True})).raise_for_status()
        async with connected(replacement) as sdk:
            if read_kind == "artifact-metadata":
                current = await sdk.call_tool("get_artifact", arguments)
                assert not current.is_error and current.structured_content["id"] == arguments["artifact_id"]
            elif read_kind == "write-receipt":
                replay = await sdk.call_tool("chat", arguments)
                assert (
                    not replay.is_error and replay.structured_content["operation_id"] == projected_operation
                )
                assert replay.structured_content["status"] == "queued"
                with control_session_factory()() as session:
                    assert session.scalars(select(McpOperation.id)).all() == [projected_operation]
                    assert len(session.scalars(select(Run.id)).all()) == 1
            else:
                current = await sdk.call_tool("get_status", {"operation_id": arguments["operation_id"]})
                if change == "revoke":
                    assert current.is_error and current.structured_content["status_code"] == 404
                else:
                    assert not current.is_error
                    assert current.structured_content["status"] == (
                        "running" if read_kind == "wait-progress" else "queued"
                    )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rotate", "revoke"])
@pytest.mark.parametrize("mutation", ["chat", "cancel"])
async def test_mcp_postcommit_projection_rechecks_credentials(monkeypatch, change, mutation):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.models import McpOperation, Run, RunEvent
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    path = f"{CREDENTIALS}/{grant['credential']['id']}"
    endpoint = "http://127.0.0.1:8765/mcp"
    entered, release = asyncio.Event(), asyncio.Event()
    original = mcp_protocol.bounded_status_read
    operation = {}

    async def pause_projection(request, tool, args, budget):
        operation["operation_id"] = str(args.operation_id)
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=5)
        return await original(request, tool, args, budget)

    @asynccontextmanager
    async def connected(token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    chat = {"message": "Fixture work", "preferences": {"model": "fixture"}, "idempotency_key": "boundary"}
    expected_status = "queued" if mutation == "chat" else "canceled"
    async with app.router.lifespan_context(app):
        async with connected(grant["token"]) as sdk:
            arguments = chat
            if mutation == "cancel":
                accepted = await sdk.call_tool("chat", chat)
                assert not accepted.is_error
                arguments = {"operation_id": accepted.structured_content["operation_id"]}
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "bounded_status_read", pause_projection)
                pending = asyncio.create_task(sdk.call_tool(mutation, arguments))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    with control_session_factory()() as session:
                        saved = session.get(McpOperation, operation["operation_id"])
                        run_id = saved.run_id
                        assert session.get(Run, run_id).status == expected_status
                    if change == "rotate":
                        changed = await asyncio.to_thread(client.post, path + "/rotate")
                        replacement = changed.raise_for_status().json()
                        assert replacement["credential"]["id"] == grant["credential"]["id"]
                    else:
                        (await asyncio.to_thread(client.delete, path)).raise_for_status()
                        replacement = await asyncio.to_thread(issue, client)
                finally:
                    release.set()
                    rejected = await pending
            assert rejected.is_error and rejected.structured_content == {
                "error": "An active integration credential is required",
                "status_code": 401,
            }
        async with connected(replacement["token"]) as sdk:
            status = await sdk.call_tool("get_status", operation)
            if change == "rotate":
                assert not status.is_error and status.structured_content["status"] == expected_status
                replayed = await sdk.call_tool(mutation, arguments)
                assert not replayed.is_error and replayed.structured_content == status.structured_content
            else:
                assert status.is_error and status.structured_content["status_code"] == 404
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation["operation_id"]]
        assert list(session.scalars(select(Run.id))) == [run_id]
        stop_events = session.scalars(select(RunEvent).where(RunEvent.event_type == "task.stop_requested"))
        assert len(list(stop_events)) == int(mutation == "cancel")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rotate", "revoke"])
async def test_active_mcp_wait_rechecks_credentials_without_canceling_accepted_work(monkeypatch, change):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.models import McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    token = grant["token"]
    path = f"{CREDENTIALS}/{grant['credential']['id']}"
    endpoint = "http://127.0.0.1:8765/mcp"
    entered, changed = asyncio.Event(), asyncio.Event()
    original_wait = mcp_protocol.wait_for_result

    async def hold_wait(ctx, request, result, args, details):
        entered.set()
        await asyncio.wait_for(changed.wait(), timeout=5)
        return await original_wait(ctx, request, result, args, details)

    monkeypatch.setattr(mcp_protocol, "wait_for_result", hold_wait)
    async with app.router.lifespan_context(app):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            accepted = await sdk.call_tool(
                "chat", {"message": "Fixture work", "preferences": {"model": "fixture"}}
            )
            operation_id = accepted.structured_content["operation_id"]
            pending = asyncio.create_task(
                sdk.call_tool("wait_for_result", {"operation_id": operation_id, "wait_seconds": 0.2})
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                if change == "rotate":
                    response = await asyncio.to_thread(client.post, path + "/rotate")
                    replacement = response.raise_for_status().json()
                    assert replacement["credential"]["id"] == grant["credential"]["id"]
                else:
                    response = await asyncio.to_thread(client.delete, path)
                    response.raise_for_status()
                    replacement = await asyncio.to_thread(issue, client)
            finally:
                changed.set()
            rejected = await pending
            assert rejected.is_error
            assert rejected.structured_content == {
                "error": "An active integration credential is required",
                "status_code": 401,
            }
        replacement_token = replacement["token"]
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {replacement_token}"},
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            status = await sdk.call_tool("get_status", {"operation_id": operation_id})
            if change == "rotate":
                assert not status.is_error and status.structured_content["status"] == "queued"
            else:
                assert status.is_error and status.structured_content["status_code"] == 404
    with control_session_factory()() as session:
        operation = session.get(McpOperation, operation_id)
        assert session.get(Run, operation.run_id).status == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", [True, False], ids=["granted", "missing-run-permission"])
async def test_standards_client_requires_external_provider_consent_at_dispatch(
    react_model, monkeypatch, permission
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    secret = "synthetic-provider-authorization"
    monkeypatch.setenv("AI_STATION_OPENAI_API_KEY", secret)
    react_model["immediate"] = [{"kind": "text", "description": "Report the shelf count"}]
    react_model["actions"] = ["Thought: Report the shelf count.\nAnswer: The cabinet has four shelves."]
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    provider = (
        client.post(
            "/api/chat/providers",
            json={
                "key": "fixture-external",
                "name": "Fixture external provider",
                "location": "external",
                "endpoint": "https://api.example.test/v1",
                "secret_ref": "env:AI_STATION_OPENAI_API_KEY",
                "default_model": "fixture-external-model",
            },
        )
        .raise_for_status()
        .json()
    )
    grant = issue(client, profile="custom", capabilities=["text", "external_ai"])
    token = grant["token"]

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        message = "How many shelves does the cabinet have?"
        preferences = {"provider": provider["key"]}
        denied = await sdk.call_tool("chat", {"message": message, "preferences": preferences})
        assert denied.is_error and denied.structured_content["status_code"] == 403
        assert not react_model["calls"]
        with control_session_factory()() as session:
            assert session.scalar(select(Run.id)) is None

        accepted = await sdk.call_tool(
            "chat", {"message": message, "preferences": {**preferences, "local_only": False}}
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        [root_id] = accepted.structured_content["run_ids"]
        with control_session_factory()() as session:
            assert tick(session, "external-consent-fixture") == root_id
            decision = session.scalar(select(Run).where(Run.parent_run_id == root_id))
            assert decision is not None and decision.executor_type == "assistant_decision"
            decision_id = decision.id
            assert decision.parameters["location"] == "external"
            assert "external_ai" in decision.effective_permissions
            if not permission:
                decision.effective_permissions = []
                session.commit()
        await asyncio.to_thread(drain)
        result = await sdk.call_tool(
            "get_status", {"operation_id": accepted.structured_content["operation_id"]}
        )
        assert secret not in result.model_dump_json() and token not in result.model_dump_json()
        if permission:
            assert result.structured_content["status"] == "succeeded"
            assert result.structured_content["assistant_message"] == "The cabinet has four shelves."
            assert react_model["calls"]
            for call in react_model["calls"]:
                assert (call["location"], call["endpoint"]) == ("external", provider["endpoint"])
                assert call["headers"]["Authorization"] == f"Bearer {secret}"
        else:
            assert result.structured_content["status"] == "failed"
            assert not react_model["calls"]
            with control_session_factory()() as session:
                assert session.get(Run, decision_id).error_message == "Missing permission: external_ai"


@pytest.mark.asyncio
async def test_standards_client_reports_the_frozen_media_model_without_checkpoint_details(
    caplog, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.models import ModelDefinition
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_image_models import registered

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    with control_session_factory()() as session:
        model, checkpoint = registered(session)
        model_id, name, path = model.id, model.name, checkpoint.host_path
        session.commit()
    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(browser_client, profile="custom", capabilities=["images"])
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "generate_image",
            {"model": model_id, "prompt": "Fixture prompt", "width": 768, "height": 1024, "steps": 8},
        )
        with control_session_factory()() as session:
            session.get(ModelDefinition, model_id).name = "Renamed after submission"
            session.commit()
        status = await sdk.call_tool(
            "get_status", {"operation_id": accepted.structured_content["operation_id"]}
        )
        selection = {
            "run_id": status.structured_content["run_ids"][0],
            "capability": "image.generate",
            "model_id": model_id,
            "model": name,
            "settings": {"width": 768, "height": 1024, "steps": 8},
        }
        assert status.structured_content["media_models"] == [selection]
        assert path not in status.model_dump_json()
        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8192)
            limits.setattr(mcp_results, "assistant_text", lambda *_: "Synthetic reply. " + "Ł" * 20_000)
            compact = await sdk.call_tool(
                "get_status", {"operation_id": accepted.structured_content["operation_id"]}
            )
        assert not compact.is_error and mcp_protocol.fits_event(compact)
        assert compact.structured_content["details_truncated"]
        assert compact.structured_content["model"] == name
        text = json.loads(compact.content[0].text)
        assert text["model"] == name and text["media_models"] == [selection]
        assert compact.structured_content["media_models"] == [selection]
        assert path not in compact.model_dump_json()
    completed = [
        json.loads(entry.message.split(" ", 1)[1])
        for entry in caplog.records
        if entry.name == "uvicorn.error.mcp" and entry.message.startswith("mcp_tool_completed ")
    ]
    assert [entry["media_models"] for entry in completed] == [[selection]] * 3
    assert path not in json.dumps(completed)


@pytest.mark.asyncio
async def test_standards_client_reports_the_frozen_music_selection(registered_music_bridge, caplog):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory
    from app.models import McpOperation, ModelDefinition
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_hub_music_installation import prepared

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    installed = await asyncio.to_thread(prepared, client)
    model_id = installed["definition_id"]
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["audio"])
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        catalog = await sdk.call_tool("list_models", {"category": "audio"})
        [model] = catalog.structured_content["models"]
        assert model["id"] == model_id and model["availability"] == "registered"
        accepted = await sdk.call_tool(
            "generate_music", {"model_id": model_id, "caption": "Quiet piano", "duration_seconds": 10}
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        with control_session_factory()() as session:
            definition = session.get(ModelDefinition, model_id)
            definition.name = "Renamed after submission"
            settings = definition.metadata_json["music"]
            binding = {key: value for key, value in settings["binding"].items() if key != "managed_runtime"}
            definition.metadata_json = {**definition.metadata_json, "music": {**settings, "binding": binding}}
            session.commit()
        status = await sdk.call_tool(
            "get_status", {"operation_id": accepted.structured_content["operation_id"]}
        )
        selection = {
            "run_id": status.structured_content["run_ids"][0],
            "capability": "audio.music",
            "model_id": model_id,
            "model": model["name"],
            "settings": {"duration_seconds": 10},
        }
        for result in (accepted, status):
            assert result.structured_content["model"] == model["name"]
            assert result.structured_content["media_models"] == [selection]
            assert registered_music_bridge["sha"] not in result.model_dump_json()
        rejected = await sdk.call_tool(
            "generate_music", {"model_id": model_id, "caption": "New piano piece", "duration_seconds": 10}
        )
        assert rejected.is_error and rejected.structured_content == {
            "error": "Selected music model is unavailable or needs its reviewed workload",
            "status_code": 409,
        }
    completed = [
        json.loads(entry.message.split(" ", 1)[1])
        for entry in caplog.records
        if entry.name == "uvicorn.error.mcp" and entry.message.startswith("mcp_tool_completed ")
    ]
    assert [entry["media_models"] for entry in completed if "operation_id" in entry] == [
        [selection],
        [selection],
    ]
    assert registered_music_bridge["sha"] not in json.dumps(completed)
    assert not registered_music_bridge["starts"]
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [accepted.structured_content["operation_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["catalog", "specialists", "browser"])
async def test_mcp_media_model_selection_handles_saved_non_object_definitions(tmp_path, monkeypatch, surface):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.models import McpOperation, ModelDefinition, Run, Task
    from app.runner_client import RunnerClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select
    from test_image_models import registered
    from test_transcription import wav

    def reject_probe(*args, **kwargs):
        pytest.fail("A saved definition without a media binding must not reach the Runner")

    monkeypatch.setattr(RunnerClient, "request", reject_probe)
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator, profile="custom", capabilities=["images", "video", "audio", "artifacts"])

    source = tmp_path / "voice.wav"
    source.write_bytes(wav())
    with control_session_factory()() as session:
        image, _ = registered(session)
        healthy = image.id
        saved = {}
        for label, category, value in (
            ("Image selection fixture", "image", "old definition"),
            ("Speech selection fixture", "audio", None),
            ("Music selection fixture", "audio", 7),
            ("Video selection fixture", "video", False),
            ("Avatar selection fixture", "video", ["old definition"]),
        ):
            model = ModelDefinition(name=label, category=category, status="registered", metadata_json=value)
            session.add(model)
            session.flush()
            saved[label] = {
                "id": model.id,
                "name": label,
                "category": category,
                "availability": "unavailable",
            }
        reference = register_file(
            session,
            source=source,
            artifact_type="audio",
            mime_type="audio/wav",
            original_filename=source.name,
            run_id=None,
        ).id
        session.commit()

    if surface == "browser":
        image_choices = operator.get("/api/images/models").raise_for_status().json()["items"]
        assert healthy in {item["id"] for item in image_choices if item["available"]}
        assert saved["Image selection fixture"]["id"] not in {item["id"] for item in image_choices}
        for label, path in (
            ("Speech selection fixture", "/api/audio/models"),
            ("Music selection fixture", "/api/audio/music/models"),
            ("Video selection fixture", "/api/video/models"),
            ("Avatar selection fixture", "/api/avatars/models"),
        ):
            assert operator.get(path).raise_for_status().json()["items"] == []
            unavailable = operator.get(f"{path}/{saved[label]['id']}/capabilities")
            assert unavailable.status_code == 409 and "unavailable" in unavailable.json()["detail"]
        return

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        if surface == "catalog":
            listing = await sdk.call_tool("list_models", {})
            assert not listing.is_error, listing.structured_content
            entries = {item["id"]: item for item in listing.structured_content["models"]}
            assert entries[healthy]["availability"] == "registered"
            for entry in saved.values():
                assert entries[entry["id"]] == entry
                detail = await sdk.call_tool("get_model_info", {"model_id": entry["id"]})
                assert not detail.is_error, detail.structured_content
                assert detail.structured_content["models"] == [entry]
        else:
            for name, arguments, status in (
                ("generate_image", {"prompt": "Fixture still", "model": "Image selection fixture"}, 422),
                (
                    "generate_video",
                    {"prompt": "Fixture clip", "model_id": saved["Video selection fixture"]["id"]},
                    409,
                ),
                (
                    "generate_speech",
                    {
                        "text": "Fixture speech",
                        "model_id": saved["Speech selection fixture"]["id"],
                        "reference_artifact_id": reference,
                    },
                    409,
                ),
                (
                    "generate_music",
                    {"caption": "Fixture score", "model_id": saved["Music selection fixture"]["id"]},
                    409,
                ),
            ):
                denied = await sdk.call_tool(name, arguments)
                assert denied.is_error and denied.structured_content["status_code"] == status
                assert "unavailable" in denied.structured_content["error"]

    with control_session_factory()() as session:
        for table in (Task, Run, McpOperation):
            assert session.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.asyncio
async def test_mcp_model_discovery_ignores_non_object_runtime_observations(managed, monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from app.models import Run, RuntimeInstance
    from app.runner_client import RunnerClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select

    model_id, launches = managed
    model_name = f"llamacpp:{model_id}"
    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    clear_settings_cache()

    def reject_probe(*args, **kwargs):
        pytest.fail("Catalog reads must use the stored model observations")

    monkeypatch.setattr(RunnerClient, "request", reject_probe)
    with control_session_factory()() as session:
        for metadata in ("legacy observation", ["legacy observation"]):
            session.add(
                RuntimeInstance(
                    runtime_key="llama.cpp",
                    name="Legacy fixture",
                    ownership="managed",
                    status="ready",
                    metadata_json=metadata,
                )
            )
        session.commit()

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()

        async def verify_discovery(available):
            readiness = await sdk.call_tool("get_capabilities", {})
            assert readiness.structured_content["readiness"]["conversation_model_configured"] is available
            listing = await sdk.call_tool("list_models", {"category": "llm"})
            detail = await sdk.call_tool("get_model_info", {"model_id": model_name})
            assert not listing.is_error, listing.structured_content
            assert not detail.is_error, detail.structured_content
            [entry] = listing.structured_content["models"]
            assert detail.structured_content["models"] == [entry]
            assert entry["id"] == model_name and entry["availability"] == (
                "ready" if available else "registered"
            )

        await verify_discovery(False)
        with control_session_factory()() as session:
            session.add(
                RuntimeInstance(
                    runtime_key="llama.cpp",
                    name="Matching fixture",
                    ownership="managed",
                    status="ready",
                    metadata_json={"model_file_id": model_id},
                )
            )
            session.commit()
        await verify_discovery(True)
    with control_session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(Run)) == 0
    assert not launches


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["complete", "stop-before-load", "shared-startup"])
async def test_mcp_chat_loads_an_unloaded_managed_model_through_the_scheduler(managed, react_model, mode):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory
    from app.models import Run, RunDependency
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_llama import tick_once

    model_id, launches = managed
    model_name = f"llamacpp:{model_id}"
    react_model["immediate"] = [{"kind": "text", "description": "Explain cabinet construction"}]
    react_model["actions"] = [react_action("chat_reply", instruction="Explain cabinet construction")]
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        details = await sdk.call_tool("get_model_info", {"model_id": model_name})
        [registered] = details.structured_content["models"]
        assert registered["availability"] == "registered" and not launches
        payload = {
            "message": "Explain cabinet construction.",
            "preferences": {"model": registered["id"]},
            "idempotency_key": "cold-model-fixture",
        }
        accepted = await sdk.call_tool("chat", payload)
        assert not accepted.is_error, accepted.structured_content
        status = accepted.structured_content
        operation = {"operation_id": status["operation_id"]}
        [root_id] = status["run_ids"]
        assert status["status"] == "queued" and not launches and not react_model["calls"]
        other = None
        if mode == "shared-startup":
            neighbor = await sdk.call_tool("chat", {**payload, "idempotency_key": "shared-model-fixture"})
            assert (
                not neighbor.is_error
                and neighbor.structured_content["conversation_id"] != status["conversation_id"]
            )
            other = neighbor.structured_content
        assert await asyncio.to_thread(tick_once) == root_id
        with control_session_factory()() as session:
            root = session.get(Run, root_id)
            child = session.get(Run, root.metadata_json["decision_run_id"])
            load = session.scalar(
                select(Run).where(Run.task_id == root.task_id, Run.executor_type == "llama_load")
            )
            assert load.status == "queued" and child.status == "queued"
            assert session.get(RunDependency, (child.id, load.id)).require_success
            assert child.parameters["model"] == model_name
            load_id = load.id
        again = await sdk.call_tool("chat", payload)
        assert again.structured_content["operation_id"] == operation["operation_id"]
        assert (
            again.structured_content["status"] == "queued" and load_id in again.structured_content["run_ids"]
        )
        assert not launches and not react_model["calls"]
        if other is not None:
            [other_root_id] = other["run_ids"]
            assert await asyncio.to_thread(tick_once) == other_root_id
            with control_session_factory()() as session:
                other_root = session.get(Run, other_root_id)
                other_child_id = other_root.metadata_json["decision_run_id"]
                assert session.get(RunDependency, (other_child_id, load_id)).require_success
                assert list(session.scalars(select(Run.id).where(Run.executor_type == "llama_load"))) == [
                    load_id
                ]
        if mode != "complete":
            stopped = await sdk.call_tool("cancel", operation)
            assert not stopped.is_error and stopped.structured_content["status"] == "canceled"
            if other is not None:
                with control_session_factory()() as session:
                    assert session.get(Run, load_id).status == "queued"
        await asyncio.to_thread(drain)
        finished = (await sdk.call_tool("get_status", operation)).structured_content
        assert finished["terminal"]
        if mode == "stop-before-load":
            assert finished["status"] == "canceled" and not launches and not react_model["calls"]
            return
        if other is not None:
            assert finished["status"] == "canceled" and finished["assistant_message"] is None
            completed = await sdk.call_tool("get_status", {"operation_id": other["operation_id"]})
            assert not completed.is_error
            finished = completed.structured_content
        assert finished["status"] == "succeeded", finished["error"]
        assert finished["assistant_message"] == "The cabinet has four shelves." and len(launches) == 1
        assert {call["endpoint"] for call in react_model["calls"]} == {f"llamacpp:{next(iter(launches))}"}


@pytest.mark.asyncio
async def test_mcp_wait_tracks_gpu_blocker_changes_on_the_same_managed_load(
    managed, react_model, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import datetime, timedelta

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import Run
    from app.resources import RESOURCE_WAIT_KEY
    from app.runner_client import RunnerClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_llama import tick_once

    model_id, launches = managed
    react_model["immediate"] = [{"kind": "text", "description": "Explain cabinet construction"}]
    react_model["actions"] = [react_action("chat_reply", instruction="Explain cabinet construction")]
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    blocked_index = 2

    def hardware(_):
        return {
            "gpus": [
                {
                    "index": index,
                    "memory_total_mib": 24000,
                    "memory_free_mib": 1200 if index == blocked_index else 24000,
                }
                for index in (2, 7)
            ],
            "memory": {"available_mib": 64000},
        }

    monkeypatch.setattr(RunnerClient, "hardware", hardware)

    def observe_gpu(index):
        nonlocal blocked_index
        blocked_index = index
        with control_session_factory()() as session:
            run = session.get(Run, load_id)
            deadline = datetime.fromisoformat(run.task.metadata_json[RESOURCE_WAIT_KEY])
        monkeypatch.setattr("app.runs.utcnow", lambda: deadline + timedelta(microseconds=1))
        assert tick_once() == load_id

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.discover()
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Explain cabinet construction.",
                "preferences": {"model": f"llamacpp:{model_id}"},
                "idempotency_key": "gpu-admission-fixture",
            },
        )
        assert not accepted.is_error
        [root_id] = accepted.structured_content["run_ids"]
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        assert await asyncio.to_thread(tick_once) == root_id
        with control_session_factory()() as session:
            loader = session.scalars(select(Run).where(Run.executor_type == "llama_load")).one()
            assert loader.task_id == accepted.structured_content["task_id"]
            load_id = loader.id
        assert await asyncio.to_thread(tick_once) == load_id
        before = (await sdk.call_tool("get_status", operation)).structured_content
        assert before["status"] == "waiting_for_resources"
        assert before["resource_wait"]["run_id"] == load_id
        assert before["resource_wait"]["gpu_memory"] == [{"index": 2, "free_mib": 1200, "total_mib": 24000}]
        assert not launches and not react_model["calls"]

        scoped_call = mcp_protocol.scoped_call

        def recheck_after_occupancy_changes(request, tool, args):
            if tool is TOOLS["get_status"] and blocked_index == 2:
                observe_gpu(7)
            return scoped_call(request, tool, args)

        progress = []

        async def receive_progress(_value, _maximum, message):
            progress.append(message)

        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "scoped_call", recheck_after_occupancy_changes)
            waited = await sdk.call_tool(
                "wait_for_result", {**operation, "wait_seconds": 2.1}, progress_callback=receive_progress
            )
        assert not waited.is_error and waited.structured_content["status"] == "waiting_for_resources"
        observed = waited.structured_content["resource_wait"]
        assert observed["run_id"] == load_id
        assert observed["gpu_memory"] == [{"index": 7, "free_mib": 1200, "total_mib": 24000}]
        assert len(progress) == 2 and "GPU 2" in progress[0] and "GPU 7" in progress[1]
        assert all(load_id in message for message in progress)
        assert not launches and not react_model["calls"]

        full = await sdk.call_tool("get_status", operation)
        size = len(full.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8"))
        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", size - 32)
            compact = await sdk.call_tool("get_status", operation)
        assert mcp_protocol.fits_event(compact)
        text = json.loads(compact.content[0].text)
        assert text["resource_wait"] == observed

        await asyncio.to_thread(observe_gpu, None)
        await asyncio.to_thread(drain)
        finished = (await sdk.call_tool("get_status", operation)).structured_content
        assert finished["status"] == "succeeded", finished["error"]
        assert finished["resource_wait"] is None and len(launches) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_startup", [False, True], ids=["pending", "resource-blocked"])
@pytest.mark.parametrize("same_account", [False, True], ids=["separate-accounts", "same-account"])
async def test_named_mcp_accounts_share_a_model_load_without_sharing_operations(
    accounts, managed, react_model, monkeypatch, blocked_startup, same_account
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from datetime import datetime, timedelta

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.models import Run, RunDependency
    from app.resources import RESOURCE_WAIT_KEY
    from app.runner_client import RunnerClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_llama import tick_once

    owner, alice, bob = accounts
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    alice_token = issue(alice, profile="custom", capabilities=["text"])["token"]
    bob_token = issue(alice if same_account else bob, profile="custom", capabilities=["text"])["token"]
    model_id, launches = managed
    model_name = f"llamacpp:{model_id}"
    react_model["immediate"] = [{"kind": "text", "description": "Explain cabinet construction"}]
    react_model["actions"] = [react_action("chat_reply", instruction="Explain cabinet construction")]
    occupied = blocked_startup

    def hardware(_runner):
        return {
            "gpus": [
                {
                    "index": index,
                    "memory_total_mib": 24000,
                    "memory_free_mib": 1400 if occupied and index == 2 else 24000,
                }
                for index in (2, 7)
            ],
            "memory": {"available_mib": 64000},
        }

    if blocked_startup:
        monkeypatch.setattr(RunnerClient, "hardware", hardware)

    @asynccontextmanager
    async def connected(token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with (
        app.router.lifespan_context(app),
        connected(alice_token) as first,
        connected(bob_token) as second,
    ):
        shared_args = {"preferences": {"model": model_name}, "idempotency_key": "shared-model"}
        alice_receipt = await first.call_tool("chat", {**shared_args, "message": "Explain the blue cabinet."})
        bob_receipt = await second.call_tool("chat", {**shared_args, "message": "Explain the oak cabinet."})
        assert not alice_receipt.is_error, alice_receipt.structured_content
        assert not bob_receipt.is_error, bob_receipt.structured_content
        alice_status, bob_status = alice_receipt.structured_content, bob_receipt.structured_content
        assert alice_status["operation_id"] != bob_status["operation_id"]
        alice_args = {"operation_id": alice_status["operation_id"]}
        bob_args = {"operation_id": bob_status["operation_id"]}
        [alice_root] = alice_status["run_ids"]
        [bob_root] = bob_status["run_ids"]
        for root in (alice_root, bob_root):
            assert await asyncio.to_thread(tick_once) == root
        with control_session_factory()() as session:
            first_root, second_root = session.get(Run, alice_root), session.get(Run, bob_root)
            assert (first_root.owner_id == second_root.owner_id) == same_account
            [loader] = list(session.scalars(select(Run).where(Run.executor_type == "llama_load")))
            waiters = list(session.scalars(select(Run).where(Run.executor_type == "llama_wait")))
            assert loader.owner_id == first_root.owner_id
            loader_id = loader.id
            consumer_id = second_root.metadata_json["decision_run_id"]
            if same_account:
                assert waiters == []
                assert session.get(RunDependency, (consumer_id, loader_id)).require_success
                waiting_run_id = consumer_id
            else:
                [waiter] = waiters
                assert waiter.owner_id == second_root.owner_id and waiter.task_id == second_root.task_id
                assert session.get(RunDependency, (consumer_id, waiter.id)).require_success
                assert session.get(RunDependency, (consumer_id, loader_id)) is None
                waiting_run_id = waiter.id
        observed = await second.call_tool("get_status", bob_args)
        assert not observed.is_error and waiting_run_id in observed.structured_content["run_ids"]
        assert observed.structured_content["status"] == "queued"
        assert observed.structured_content["resource_wait"] is None
        assert loader_id not in observed.model_dump_json() and alice_root not in observed.model_dump_json()
        for name, args in (
            ("get_status", alice_args),
            ("cancel", alice_args),
            ("get_conversation", {"conversation_id": alice_status["conversation_id"]}),
        ):
            denied = await second.call_tool(name, args)
            assert denied.is_error and denied.structured_content["status_code"] == 404
        if blocked_startup:
            assert await asyncio.to_thread(tick_once) == loader_id
            producer = await first.call_tool("get_status", alice_args)
            assert producer.structured_content["status"] == "waiting_for_resources"
            assert producer.structured_content["resource_wait"]["gpu_memory"] == [
                {"index": 2, "free_mib": 1400, "total_mib": 24000}
            ]
            if not same_account:
                assert await asyncio.to_thread(tick_once) == waiting_run_id
            progress = []

            async def receive_progress(_value, _total, message):
                progress.append(message)

            waited = await second.call_tool(
                "wait_for_result", {**bob_args, "wait_seconds": 0.1}, progress_callback=receive_progress
            )
            assert not waited.is_error and waited.structured_content["status"] == "waiting_for_resources"
            wait = waited.structured_content["resource_wait"]
            expected_wait = {"run_id": waiting_run_id, "reason": "model_startup"}
            if not same_account:
                assert datetime.fromisoformat(wait["checked_at"]).tzinfo is not None
                expected_wait["checked_at"] = wait["checked_at"]
            assert wait == expected_wait
            assert progress == [
                f"waiting_for_resources (shared model startup), Run {waiting_run_id} waiting for shared model startup"
            ]
            full = await second.call_tool("get_status", bob_args)
            full_size = len(full.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8"))
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                compact = await second.call_tool("get_status", bob_args)
            assert mcp_protocol.fits_event(compact)
            assert json.loads(compact.content[0].text)["resource_wait"] == wait
            for result in (waited, full, compact):
                serialized = result.model_dump_json()
                assert loader_id not in serialized and alice_root not in serialized
                assert "gpu_memory" not in serialized and "available_mib" not in serialized
            assert loader_id not in progress[0] and "GPU" not in progress[0]
            with control_session_factory()() as session:
                loader = session.get(Run, loader_id)
                retry_time = datetime.fromisoformat(loader.task.metadata_json[RESOURCE_WAIT_KEY])
                if not same_account:
                    waiter = session.get(Run, waiting_run_id)
                    retry_time = max(
                        retry_time, datetime.fromisoformat(waiter.metadata_json["runtime_wait_until"])
                    )
            occupied = False
            monkeypatch.setattr("app.runs.utcnow", lambda: retry_time + timedelta(microseconds=1))
        assert not launches and not react_model["calls"]
        stopped = await first.call_tool("cancel", alice_args)
        assert not stopped.is_error and stopped.structured_content["status"] == "canceled"
        if same_account and blocked_startup:
            assert await asyncio.to_thread(tick_once) == loader_id
            released = await second.call_tool("get_status", bob_args)
            assert not released.is_error and released.structured_content["status"] == "queued"
            assert released.structured_content["resource_wait"] is None
        for _ in range(20):
            if await asyncio.to_thread(tick_once) is None:
                break
        else:
            pytest.fail("Named-account runtime fixture did not drain")
        finished = await second.call_tool("get_status", bob_args)
        assert not finished.is_error and finished.structured_content["status"] == "succeeded", (
            finished.structured_content
        )
        assert finished.structured_content["assistant_message"] == "The cabinet has four shelves."
        assert finished.structured_content["resource_wait"] is None
        assert len(launches) == 1 and loader_id not in finished.model_dump_json()
        observed_prompts = json.dumps(react_model["calls"])
        assert "oak cabinet" in observed_prompts and "blue cabinet" not in observed_prompts


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True], ids=["separate-integrations", "separate-accounts"])
async def test_mcp_reports_shared_model_startup_failure_with_an_owned_setup_action(
    request, managed, react_model, monkeypatch, named
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.models import Run
    from app.runner_client import RunnerClient, RunnerError
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_llama import tick_once

    attempted = []
    private_detail = "/synthetic/private-loader-path"

    def reject_load(self, body):
        attempted.append(body["instance_id"])
        raise RunnerError(422, f"Fixture binding failed at {private_detail}")

    monkeypatch.setattr(RunnerClient, "load_llama", reject_load)
    if named:
        admin, owner, neighbor = request.getfixturevalue("accounts")
    else:
        admin = owner = neighbor = browser()
        admin.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    owner_token = issue(owner)["token"]
    neighbor_token = issue(neighbor)["token"]
    model_id, launches = managed
    payload = {
        "message": "Explain the cabinet.",
        "preferences": {"model": f"llamacpp:{model_id}"},
        "idempotency_key": "shared-startup-failure",
    }

    @asynccontextmanager
    async def connected(token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with (
        app.router.lifespan_context(app),
        connected(owner_token) as first,
        connected(neighbor_token) as second,
    ):
        receipts = []
        for sdk in (first, second):
            accepted = await sdk.call_tool("chat", payload)
            assert not accepted.is_error and accepted.structured_content["status"] == "queued"
            receipts.append(accepted.structured_content)
        for receipt in receipts:
            assert await asyncio.to_thread(tick_once) == receipt["run_ids"][0]

        for _ in range(20):
            if await asyncio.to_thread(tick_once) is None:
                break
        else:
            pytest.fail("Model startup fixture did not drain")
        assert len(attempted) == 1 and not launches and not react_model["calls"]
        with control_session_factory()() as session:
            load = session.scalar(select(Run).where(Run.executor_type == "llama_load"))
            assert load.error_type == "RuntimeRejected" and private_detail in load.error_message
            load_id = load.id
            other_root = session.get(Run, receipts[1]["run_ids"][0])
            related_id = other_root.metadata_json["decision_run_id"]
            expected_type = "PrerequisiteFailed"
            if named:
                waiter = session.scalar(select(Run).where(Run.executor_type == "llama_wait"))
                related_id = waiter.id
                expected_type = "RuntimeUnavailable"

        for sdk, receipt, failing_run_id, failure_type in (
            (second, receipts[1], related_id, expected_type),
            (first, receipts[0], load_id, "RuntimeRejected"),
        ):
            args = {"operation_id": receipt["operation_id"]}
            finished = await sdk.call_tool("get_status", args)
            assert not finished.is_error
            status = finished.structured_content
            assert status["status"] == "failed" and status["terminal"] and status["artifacts"] == []
            if sdk is second:
                assert load_id not in finished.model_dump_json()
            assert status["model"] == payload["preferences"]["model"]
            assert status["error"] == {
                "type": failure_type,
                "stage": "model_startup",
                "message": "The selected model did not start. Inspect its setup in AI Station.",
                "run_id": failing_run_id,
            }
            assert failing_run_id in status["run_ids"]
            assert status["next_action"] == {
                "action": "inspect_model_setup_in_ai_station",
                "run_id": failing_run_id,
            }
            assert private_detail not in finished.model_dump_json()
            full_size = len(finished.model_dump_json(by_alias=True, exclude_unset=True).encode())
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                compact = await sdk.call_tool("wait_for_result", args)
                assert mcp_protocol.fits_event(compact)
            assert not compact.is_error
            text = json.loads(compact.content[0].text)
            assert text["terminal"] and text["error"] == status["error"]
            assert text["next_action"] == status["next_action"]
            assert private_detail not in compact.model_dump_json()
            replayed = await sdk.call_tool("chat", payload)
            assert not replayed.is_error and replayed.structured_content == status
            if sdk is second:
                assert load_id not in compact.model_dump_json()
                denied = await sdk.call_tool("get_status", {"operation_id": receipts[0]["operation_id"]})
                assert denied.is_error and denied.structured_content["status_code"] == 404
        assert len(attempted) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["decision", "reply", "reply-excerpt"])
async def test_standards_client_resumes_saved_context_with_scoped_prerequisite_details(react_model, stage):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app.assistant_reply_context import final_answer_context
    from app.db import control_session_factory, reset_engine
    from app.models import Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_llama import tick_once

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    private_id = "00000000-0000-4000-8000-000000000001"
    quoted_id = "00000000-0000-4000-8000-000000000002"
    original = f"Explain this example. Required Runs did not succeed: {quoted_id}."
    detail = f"Required Runs did not succeed: {private_id}"
    observation = {
        "index": 1,
        "tool": "audio.effects",
        "arguments": {"instruction": "Prepare room ambience"},
        "status": "failed",
        "summaries": [],
        "responses": [detail],
        "errors": [{"capability": "audio.effects", "status": "failed", "error": detail}],
        "agent_ids": [],
        "produced_types": [],
        "tool_data_excerpt": "[]",
    }
    if stage == "reply-excerpt":
        observation["responses"].append("Synthetic reference. " * 1000)
    react_model["immediate"] = [{"kind": "text", "description": "Explain the quoted example"}]
    react_model["actions"] = [react_action("chat_reply", instruction="Explain the quoted example")]
    endpoint = "http://127.0.0.1:8765/mcp"
    payload = {
        "message": original,
        "preferences": {"model": "test-model"},
        "idempotency_key": "saved-context",
    }

    @asynccontextmanager
    async def connected():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with connected() as sdk:
        accepted = await sdk.call_tool("chat", payload)
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        receipt = accepted.structured_content

    executor = "assistant_decision" if stage == "decision" else "chat"

    def save_older_snapshot():
        for _ in range(12):
            with control_session_factory()() as session:
                run = session.scalar(
                    select(Run).where(
                        Run.conversation_id == receipt["conversation_id"],
                        Run.executor_type == executor,
                        Run.status == "queued",
                    )
                )
                if run is not None:
                    # Emulate a queued prompt saved before prerequisite details were scoped.
                    if stage == "decision":
                        context = dict(run.parameters["decision_context"])
                        context.update(
                            observations=[observation],
                            recent_context=[
                                {"role": "user", "content": "An earlier request"},
                                {"role": "assistant", "content": detail},
                            ],
                        )
                        run.parameters = {**run.parameters, "decision_context": context}
                    else:
                        assert run.parameters["controller_tool_context"]["tool"] == "chat.reply"
                        history = [
                            {"role": "user", "content": "An earlier request"},
                            {"role": "assistant", "content": detail},
                            *run.parameters["messages"],
                        ]
                        messages = final_answer_context(history, [observation])
                        run.parameters = {**run.parameters, "messages": messages}
                    session.commit()
                    assert private_id in str(run.parameters)
                    return run.id
            assert tick_once() is not None
        raise AssertionError("The provider Run did not reach the queue")

    queued_run = await asyncio.to_thread(save_older_snapshot)
    before_resume = len(react_model["calls"])
    reset_engine()
    async with connected() as sdk:
        operation = {"operation_id": receipt["operation_id"]}
        pending = await sdk.call_tool("get_status", operation)
        assert not pending.is_error and not pending.structured_content["terminal"]
        assert queued_run in pending.structured_content["run_ids"]
        await asyncio.to_thread(drain)
        resumed = await sdk.call_tool("get_status", operation)
        result = resumed.structured_content
        assert result["status"] == "succeeded" and result["terminal"], result["error"]
        assert queued_run in result["run_ids"]
        assert result["assistant_message"] == "The cabinet has four shelves."
        replay = await sdk.call_tool("chat", payload)
        assert replay.structured_content == result

    prompts = react_model["calls"][before_resume:]
    assert prompts and all(private_id not in str(call["messages"]) for call in prompts)
    assert any("A required Run did not succeed" in str(call["messages"]) for call in prompts)
    assert any(original in str(call["messages"]) for call in prompts)
    if stage != "decision":
        frame = json.loads(prompts[-1]["messages"][-1]["content"])
        assert frame["original_request"] == original
        assert isinstance(frame["station_observations"], str) == (stage == "reply-excerpt")
        with control_session_factory()() as session:
            assert private_id in str(session.get(Run, queued_run).parameters["messages"])


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
async def test_standards_client_can_save_research_as_a_downloadable_document(monkeypatch, tmp_path, modern):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.artifacts import register_file
    from app.config import clear_settings_cache, get_settings
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_transfer import MAX_INLINE_BYTES
    from app.models import Artifact
    from app.paths import safe_join
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    monkeypatch.setenv("AI_STATION_WEB_SEARCH_URL", "http://127.0.0.1:18778")
    clear_settings_cache()
    queries = []

    async def search(query):
        queries.append(query)
        return {
            "query": query,
            "provider": "fixture",
            "partial": False,
            "sources": [{"id": 1, "title": "Python", "url": "https://docs.python.org/3/", "snippet": "Docs"}],
        }

    monkeypatch.setattr("app.web_search.search", search)

    def run_worker():
        with control_session_factory()() as session:
            return tick(session, "sdk-research")

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["research", "artifacts", "documents"])
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        if modern:
            assert "2026-07-28" in (await sdk.discover()).supported_versions
        else:
            assert (await sdk.initialize()).server_info.name == "ai-station"
        search_args = {"query": "Python documentation", "idempotency_key": "sdk-search"}
        accepted = (await sdk.call_tool("web_research", search_args)).structured_content
        assert accepted["status"] == "queued"
        assert await asyncio.to_thread(run_worker) == accepted["run_ids"][0]
        finished = (
            await sdk.call_tool("get_status", {"operation_id": accepted["operation_id"]})
        ).structured_content
        assert finished["status"] == "succeeded", finished["error"]
        assert queries == [search_args["query"]]
        [source] = finished["web_research"]["sources"]
        report = (await sdk.call_tool("list_artifacts", {"kind": "json"})).structured_content["artifacts"]
        assert report == finished["artifacts"] and report[0]["id"] == finished["web_research"]["artifact_id"]
        off_page = {"operation_id": accepted["operation_id"], "artifact_offset": 1}
        empty_page = (await sdk.call_tool("get_status", off_page)).structured_content
        assert empty_page["artifacts"] == []
        assert empty_page["web_research"] == finished["web_research"]

        async def compact_report(status_args):
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8192)
                limits.setattr(mcp_results, "assistant_text", lambda *_: "Fixture reply. " + "Ł" * 20_000)
                reply = await sdk.call_tool("get_status", status_args)
            assert not reply.is_error and mcp_protocol.fits_event(reply)
            assert (
                reply.structured_content["details_truncated"] and reply.structured_content["artifacts"] == []
            )
            return reply

        compact = await compact_report(off_page)
        assert compact.structured_content["web_research"] == finished["web_research"]
        assert json.loads(compact.content[0].text)["web_research"] == {"artifact_id": report[0]["id"]}

        markdown = f"# Research notes\n\n[{source['title']}]({source['url']})\n"
        doc = await sdk.call_tool("create_document", {"filename": "notes.md", "content": markdown})
        assert doc.is_error is False
        original = await http.get(doc.structured_content["download_url"])
        assert original.raise_for_status().content == markdown.encode()
        assert hashlib.sha256(original.content).hexdigest() == doc.structured_content["sha256"]

        for entry, extension in [(doc.structured_content, ".md"), (report[0], ".json")]:
            embedded = await sdk.call_tool("get_artifact", {"artifact_id": entry["id"]})
            [block] = [part for part in embedded.content if isinstance(part, types.EmbeddedResource)]
            assert isinstance(block.resource, types.BlobResourceContents)
            assert block.resource.mime_type == entry["mime_type"]
            assert str(block.resource.uri) == f"ai-station://library/{entry['id']}{extension}"
            assert embedded.structured_content["embedded"] == "original"
            assert embedded.structured_content["delivery"] == ["authenticated_download", "embedded_resource"]
            received = base64.b64decode(block.resource.blob, validate=True)
            assert hashlib.sha256(received).hexdigest() == entry["sha256"]
            assert received == (await http.get(entry["download_url"])).raise_for_status().content
            assert block.resource.blob not in embedded.content[0].text
            assert block.resource.blob not in embedded.structured_content.values()
        report_path = f"/api/artifacts/{report[0]['id']}"
        trashed = (
            client.request("DELETE", report_path, json={"expected_updated_at": None})
            .raise_for_status()
            .json()
        )
        hidden = (await sdk.call_tool("get_status", off_page)).structured_content
        assert "artifact_id" not in hidden["web_research"] and hidden["artifacts"] == []
        compact_hidden = await compact_report(off_page)
        assert "artifact_id" not in compact_hidden.structured_content["web_research"]
        inline_sources = {"sources": [{"title": source["title"], "url": source["url"]}]}
        assert json.loads(compact_hidden.content[0].text)["web_research"] == inline_sources
        assert (await http.get(report[0]["download_url"])).status_code == 404
        client.post(
            report_path + "/restore",
            json={"expected_updated_at": trashed["library_updated_at"]},
        ).raise_for_status()
        restored = (await sdk.call_tool("get_status", off_page)).structured_content
        assert restored["web_research"] == finished["web_research"] and restored["artifacts"] == []

        metadata_only = await sdk.call_tool(
            "get_artifact", {"artifact_id": doc.structured_content["id"], "delivery": "download"}
        )
        assert [part.type for part in metadata_only.content] == ["text"]
        assert "embedded" not in metadata_only.structured_content
        document_id = doc.structured_content["id"]
        with control_session_factory()() as session:
            row = session.get(Artifact, document_id)
            file = safe_join(get_settings().data_dir, row.relative_path)
            file.write_bytes(b"!" + markdown.encode()[1:])
        changed = await sdk.call_tool("get_artifact", {"artifact_id": document_id})
        assert changed.is_error and changed.structured_content["status_code"] == 409

        for size in (MAX_INLINE_BYTES, MAX_INLINE_BYTES + 1):
            file = tmp_path / f"report-{size}.json"
            raw = b'{"data":"' + b"a" * (size - len(b'{"data":""}')) + b'"}'
            file.write_bytes(raw)
            with control_session_factory()() as session:
                artifact_id = register_file(
                    session,
                    source=file,
                    artifact_type="json",
                    mime_type="application/json",
                    original_filename=file.name,
                    run_id=None,
                ).id
                session.commit()
            response = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
            assert response.structured_content["size_bytes"] == size
            if size == MAX_INLINE_BYTES:
                [block] = [part for part in response.content if isinstance(part, types.EmbeddedResource)]
                assert base64.b64decode(block.resource.blob, validate=True) == raw
                with monkeypatch.context() as patch:
                    patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
                    download_only = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
                assert not download_only.is_error and [part.type for part in download_only.content] == [
                    "text"
                ]
                assert "embedded" not in download_only.structured_content
                fetched = await http.get(download_only.structured_content["download_url"])
                assert fetched.raise_for_status().content == raw
            else:
                assert [part.type for part in response.content] == ["text"]
                assert response.structured_content["delivery"] == ["authenticated_download"]
                fetched = await http.get(response.structured_content["download_url"])
                assert fetched.raise_for_status().content == raw

        research_only = issue(client, profile="custom", capabilities=["research"])
        http.headers["Authorization"] = f"Bearer {research_only['token']}"
        restricted = (await sdk.call_tool("web_research", search_args)).structured_content
        assert await asyncio.to_thread(run_worker) == restricted["run_ids"][0]
        restricted_status = {"operation_id": restricted["operation_id"], "artifact_offset": 1}
        restricted_result = (await sdk.call_tool("get_status", restricted_status)).structured_content
        assert restricted_result["status"] == "succeeded" and restricted_result["artifacts"] == []
        assert restricted_result["web_research"]["sources"] == [source]
        assert "artifact_id" not in restricted_result["web_research"]
        compact_restricted = await compact_report(restricted_status)
        assert compact_restricted.structured_content["web_research"] == restricted_result["web_research"]
        assert json.loads(compact_restricted.content[0].text)["web_research"] == inline_sources


@pytest.mark.asyncio
async def test_standards_client_keeps_chat_research_sources_in_compact_results(react_model, web, monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_protocol, mcp_results
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "research"])
    react_model["immediate"] = [{"kind": "text", "description": "Explain the researched subject"}]
    react_model["actions"] = [
        react_action("web_search", query="public reference"),
        react_action("web_read", sources=[RESEARCH_URL]),
        react_action("chat_reply", instruction="Answer with the verified reference"),
    ]
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Research and explain the subject",
                "preferences": {"model": "test-model", "web_search": True},
            },
        )
        assert not accepted.is_error, accepted.structured_content
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        await asyncio.to_thread(drain)
        saved = await sdk.call_tool("get_status", operation)
        assert not saved.is_error, saved.structured_content
        full = saved.structured_content
        assert full["status"] == "succeeded" and full["artifacts"] == []
        steps = full["research_steps"]
        assert [step["tool"] for step in steps] == ["web.search", "web.read"]
        assert [step["sources"][0]["url"] for step in steps] == [RESEARCH_URL, RESEARCH_URL]
        assert all(step["run_id"] in full["run_ids"] for step in steps)

        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8 * 1024)
            limits.setattr(mcp_results, "assistant_text", lambda *_: "Fixture reply. " + "Ł" * 20_000)
            compact = await sdk.call_tool("get_status", operation)
            assert mcp_protocol.fits_event(compact)
        assert not compact.is_error and compact.structured_content["details_truncated"]
        assert compact.structured_content["research_steps"] == steps
        assert json.loads(compact.content[0].text)["research_steps"] == steps
        assert web == ([RESEARCH_URL], ["public reference"])


def test_compact_research_bounds_sources_without_shortening_urls(monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    steps = [
        {
            "tool": "web.search",
            "run_id": str(UUID(int=index)),
            "sources": [
                {
                    "title": f"Reference {index}.{source}",
                    "url": f"https://docs.python.org/3/?reference={index}-{source}-" + "x" * 1_900,
                }
                for source in range(6)
            ],
        }
        for index in range(1, 13)
    ]
    source = {"operation_id": str(UUID(int=20)), "status": "succeeded", "research_steps": steps}
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 64 * 1024)
    result = mcp_protocol.tool_result(source)
    assert mcp_protocol.fits_event(result)
    assert result.structured_content["details_truncated"]
    expected = [{**step, "sources": step["sources"][:2]} for step in steps[:2]]
    assert json.loads(result.content[0].text)["research_steps"] == expected
    assert result.structured_content["research_steps"] == expected
    assert source["research_steps"] == steps


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "interruption", ["before-headers", "partial-with-weak-etag", "partial-with-strong-etag", "revoked"]
)
async def test_standards_client_stages_a_canonical_build_archive_for_its_owner(
    accounts, tmp_path, interruption
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import zipfile

    import httpx
    import httpx2
    from app.build_artifacts import register_build
    from app.mcp_operations import integration_session
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp_artifact_download import download_original
    from test_build_artifacts import fake_export
    from test_mcp_artifact_download import InterruptedStream, staged_entries

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grants = [issue(client, profile="custom", capabilities=["artifacts"]) for client in (alice, bob)]
    with integration_session(app, grants[0]["token"], write=True) as (session, _, _):
        run, report, archive = fake_export(session)
        register_build(session, run, report)
        artifact_id = run.metadata_json["build_artifact_id"]
        run_id = run.id
        original = archive.read_bytes()

    endpoint = "http://127.0.0.1:8765/mcp"
    async with app.router.lifespan_context(app):
        for grant, allowed in zip(grants, (True, False), strict=True):
            headers = {"Authorization": f"Bearer {grant['token']}"}
            async with (
                httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
                streamable_http_client(endpoint, http_client=http) as (read, write),
                ClientSession(read, write, read_timeout_seconds=5) as sdk,
            ):
                await sdk.initialize()
                listing = await sdk.call_tool("list_artifacts", {"kind": "archive"})
                result = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
                if not allowed:
                    assert listing.structured_content["artifacts"] == []
                    assert result.is_error and result.structured_content["status_code"] == 404
                    denied = await http.get(f"{endpoint}/artifacts/{artifact_id}")
                    assert denied.status_code == 404
                    continue
                assert not result.is_error
                assert [part.type for part in result.content] == ["text"]
                [listed] = listing.structured_content["artifacts"]
                assert result.structured_content == listed
                assert listed["id"] == artifact_id and listed["run_id"] == run_id
                assert listed["type"] == "archive" and listed["mime_type"] == "application/zip"
                assert listed["filename"] == "project-build.zip"
                assert listed["delivery"] == ["authenticated_download"]
                assert listed["operation_id"] is None and listed["conversation_id"] is None
                assert listed["size_bytes"] == len(original)
                assert listed["sha256"] == report["build_export"]["sha256"]

                staging = tmp_path / "attachments"
                staging.mkdir(mode=0o700)
                download_requests = []
                resumes = interruption in {"partial-with-strong-etag", "revoked"}
                etag = f'"{listed["sha256"]}"'
                prefix_length = 16

                async def fetch(request):
                    download_requests.append(request)
                    assert str(request.url) == listed["download_url"]
                    assert request.headers["authorization"] == headers["Authorization"]
                    attempt = len(download_requests)
                    if resumes and attempt > 1:
                        assert request.headers["Range"] == f"bytes={prefix_length}-"
                        assert request.headers["If-Range"] == etag
                    else:
                        assert "Range" not in request.headers and "If-Range" not in request.headers
                    if attempt == 1 and interruption == "before-headers":
                        raise httpx.ReadError(
                            "Fixture connection closed before the response", request=request
                        )
                    if attempt == 2:
                        if interruption == "revoked":
                            revoked = await asyncio.to_thread(
                                alice.delete, f"{CREDENTIALS}/{grant['credential']['id']}"
                            )
                            revoked.raise_for_status()
                        else:
                            return httpx.Response(502, content=b"Fixture gateway temporarily unavailable")
                    response = await http.get(
                        str(request.url), headers=dict(request.headers), follow_redirects=False
                    )
                    if interruption == "revoked" and attempt == 2:
                        assert response.status_code == 401
                        assert "Content-Range" not in response.headers and "ETag" not in response.headers
                        return httpx.Response(401, headers=response.headers, content=response.content)
                    assert response.headers["etag"] == etag
                    assert (
                        response.headers["content-disposition"] == 'attachment; filename="project-build.zip"'
                    )
                    if attempt == 1:
                        assert response.status_code == 200
                        downstream = dict(response.headers)
                        if interruption == "partial-with-weak-etag":
                            downstream["etag"] = f"W/{etag}"
                        return httpx.Response(
                            200,
                            headers=downstream,
                            stream=InterruptedStream(response.content[:prefix_length]),
                        )
                    if resumes:
                        assert response.status_code == 206
                        expected_range = f"bytes {prefix_length}-{len(original) - 1}/{len(original)}"
                        assert response.headers["content-range"] == expected_range
                        assert response.content == original[prefix_length:]
                    else:
                        assert response.status_code == 200
                    return httpx.Response(
                        response.status_code, headers=response.headers, content=response.content
                    )

                download = {
                    "endpoint": endpoint,
                    "token": grant["token"],
                    "directory": staging,
                    "artifact_id": listed["id"],
                    "size_bytes": listed["size_bytes"],
                    "sha256": listed["sha256"],
                }
                async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
                    if interruption == "revoked":
                        with pytest.raises(ValueError, match="HTTP 401"):
                            await download_original(client, **download)
                        assert len(download_requests) == 2 and not staged_entries(staging)
                        continue
                    staged = await download_original(client, **download)
                assert len(download_requests) == 3
                assert staged.suffix == ".zip" and staged.read_bytes() == original
                with zipfile.ZipFile(staged) as attachment:
                    assert attachment.read("index.html") == b"<h1>Built</h1>"


@pytest.mark.asyncio
async def test_standards_client_stages_generated_workbook_and_python_source(data_environment, tmp_path):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx
    import httpx2
    from app.db import control_session_factory
    from app.models import Artifact, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp_artifact_download import download_original
    from sqlalchemy import select
    from test_conversation_data import drain as drain_data
    from test_conversation_data import start
    from test_data_output_files import workbook

    raw_workbook = workbook()
    data_environment.update(data_exports=1, exports={"result.xlsx": raw_workbook})
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["artifacts"])["token"]
    _, parent = start(client, data_environment)
    await asyncio.to_thread(drain_data)
    with control_session_factory()() as session:
        final = session.scalar(
            select(Run).where(Run.task_id == parent["task_id"], Run.executor_type == "agent_data_result")
        )
        assert final.status == "succeeded", final.error_message
        result = final.metadata_json["data_result"]
        [export] = result["exports"]
        assert export["filename"] == "result.xlsx"
        workbook_id, source_id = export["artifact_id"], result["script_artifact_id"]
        source = session.get(Artifact, source_id)
        source_filename = source.original_filename
        assert source.mime_type == "text/x-python" and Path(source_filename).suffix == ".py"
        source_run_id = source.run_id
        internal_id = session.get(Artifact, workbook_id).parent_artifact_ids[0]
        assert session.get(Artifact, internal_id).metadata_json["internal_data_output"]
        workbook_run_id = final.id
    raw_source = client.get(f"/api/artifacts/{source_id}/file").raise_for_status().content

    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {"Authorization": f"Bearer {token}"}
    staging = tmp_path / "attachments"
    staging.mkdir(mode=0o700)

    async def fetch(request):
        assert request.headers["authorization"] == headers["Authorization"]
        response = await http.get(str(request.url), headers=dict(request.headers), follow_redirects=False)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        denied = await sdk.call_tool("get_artifact", {"artifact_id": internal_id})
        assert denied.is_error and denied.structured_content["status_code"] == 404
        assert (await http.get(f"{endpoint}/artifacts/{internal_id}")).status_code == 404
        staged_suffixes = []
        for artifact_id, run_id, mime, filename, original in (
            (
                workbook_id,
                workbook_run_id,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "result.xlsx",
                raw_workbook,
            ),
            (source_id, source_run_id, "text/x-python", source_filename, raw_source),
        ):
            fetched = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
            assert not fetched.is_error, fetched.structured_content
            assert [part.type for part in fetched.content] == ["text"]
            metadata = fetched.structured_content
            assert (metadata["id"], metadata["run_id"]) == (artifact_id, run_id)
            assert (metadata["mime_type"], metadata["filename"]) == (mime, filename)
            assert metadata["delivery"] == ["authenticated_download"]
            assert metadata["sha256"] == hashlib.sha256(original).hexdigest()
            async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as helper:
                path = await download_original(
                    helper,
                    endpoint=endpoint,
                    token=token,
                    directory=staging,
                    artifact_id=metadata["id"],
                    size_bytes=metadata["size_bytes"],
                    sha256=metadata["sha256"],
                )
            assert path.read_bytes() == original
            staged_suffixes.append(path.suffix)
        assert staged_suffixes == [".xlsx", ".py"]


@pytest.mark.asyncio
@pytest.mark.parametrize("large_pair", [False, True], ids=["one-recording", "two-long-transcripts"])
async def test_standards_client_can_transcribe_an_uploaded_recording_via_chat(model, monkeypatch, large_pair):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import Run
    from app.runner_client import RunnerClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_transcription import fake, wav

    fake(monkeypatch)
    transcript_text = "Hello"
    first_subtitle = "00:00:00,000 --> 00:00:01,000\nHello"
    recording_count = 2 if large_pair else 1
    if large_pair:
        segments = [{"start": index / 4, "end": (index + 1) / 4, "text": "Ł" * 6000} for index in range(4)]
        transcript_text = "\n".join(segment["text"] for segment in segments)
        first_subtitle = "00:00:00,000 --> 00:00:00,250\nŁ"
        original_request = RunnerClient.request

        def request(self, method, path, body=None):
            result = original_request(self, method, path, body)
            if path.endswith("/report"):
                return {**result, "segments": segments, "text": transcript_text}
            return result

        monkeypatch.setattr(RunnerClient, "request", request)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    model["outcomes"] = [{"kind": "text", "description": "Transcript of the attached recording"}]
    model["decisions"] = [
        tool("audio.transcribe", audio=f"input:audio:{index + 1}", instruction="Transcribe this recording")
        for index in range(recording_count)
    ] + [tool("chat.reply", instruction="Tell the user where to find the transcript")]
    model["reply"] = "Your transcript is ready."
    recording = wav()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=12) as sdk,
    ):
        await sdk.initialize()
        readiness = await sdk.call_tool("get_capabilities", {"check_runtime": "transcription"})
        assert not readiness.is_error, readiness.structured_content
        observation = readiness.structured_content["readiness"]["runtime_observation"]
        assert observation["runtime"] == "transcription" and observation["status"] == "available"
        sources = []
        for index in range(recording_count):
            uploaded = await sdk.call_tool(
                "upload_artifact",
                {
                    "kind": "audio",
                    "filename": f"recording-{index + 1}.wav",
                    "data_base64": base64.b64encode(recording).decode(),
                },
            )
            assert not uploaded.is_error
            assert uploaded.structured_content["mime_type"] in observation["input_mime_types"]
            sources.append(uploaded.structured_content["id"])
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Please transcribe each attached recording.",
                "input_artifact_ids": sources,
                "preferences": {"model": "test-model"},
            },
        )
        queued = accepted.structured_content
        assert not accepted.is_error and queued["status"] == "queued"
        operation = {"operation_id": queued["operation_id"]}
        pending = await sdk.call_tool("get_status", operation)
        assert not pending.structured_content.get("transcriptions")
        page = {**operation, "artifact_offset": 1, "artifact_limit": 1}
        calls = []
        original_call = mcp_protocol.scoped_call

        def complete_on_poll(request, tool, args):
            if tool is TOOLS["get_status"]:
                calls.append((args.artifact_offset, args.artifact_limit))
                drain()
            return original_call(request, tool, args)

        with monkeypatch.context() as running:
            running.setattr(mcp_protocol, "scoped_call", complete_on_poll)
            # This fake read also drives the entire scheduler before projecting status.
            running.setattr(mcp_protocol, "WAIT_READ_TIMEOUT", 8)
            waited = await sdk.call_tool("wait_for_result", {**page, "wait_seconds": 0.05})
        assert not waited.is_error, waited.structured_content
        assert calls == [(1, 1)] and waited.structured_content["terminal"]
        polled = await sdk.call_tool("get_status", page)
        immediate = await sdk.call_tool("wait_for_result", {**page, "wait_seconds": 0})
        assert not polled.is_error and not immediate.is_error
        assert waited.structured_content == polled.structured_content == immediate.structured_content
        finished = await sdk.call_tool("get_status", operation)
        result = finished.structured_content
        assert waited.structured_content["artifacts"] == result["artifacts"][1:2]
        assert waited.structured_content["next_artifact_offset"] == 2
        assert result["status"] == "succeeded", result["error"]
        assert result["assistant_message"] == "Your transcript is ready."
        transcripts = result["transcriptions"]
        expected = [transcript_text]
        if large_pair:
            expected.append(transcript_text[: 32_000 - len(transcript_text)])
            assert sum(len(item["text"]) for item in transcripts) == 32_000
        with control_session_factory()() as session:
            for transcript, text, source_id in zip(transcripts, expected, sources, strict=True):
                assert transcript["run_id"] in result["run_ids"]
                assert {
                    key: transcript[key] for key in ("text", "language", "duration_seconds", "truncated")
                } == {
                    "text": text,
                    "language": "pl",
                    "duration_seconds": 1,
                    "truncated": text != transcript_text,
                }
                worker = session.get(Run, transcript["run_id"])
                assert worker.executor_type == "whisper_transcribe"
                assert worker.parameters["source"]["sha256"] == hashlib.sha256(recording).hexdigest()
                assert worker.parameters["parent_artifact_ids"] == [source_id]
                assert {item["filename"] for item in result["artifacts"] if item["run_id"] == worker.id} == {
                    "transcript.txt",
                    "transcript.srt",
                    "transcript.json",
                }
        off_page = {**operation, "artifact_offset": recording_count * 3}
        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8192)
            limits.setattr(mcp_results, "assistant_text", lambda *_: "Fixture reply. " + "Ł" * 20_000)
            compact = await sdk.call_tool("get_status", off_page)
        assert not compact.is_error and mcp_protocol.fits_event(compact)
        summary = compact.structured_content
        assert summary["details_truncated"] and summary["artifacts"] == []
        excerpt = json.loads(compact.content[0].text)["transcriptions"]
        for full, kept, compact_text in zip(transcripts, summary["transcriptions"], excerpt, strict=True):
            expected_ids = {
                item["filename"].split(".")[-1]: item["id"]
                for item in result["artifacts"]
                if item["run_id"] == full["run_id"]
            }
            assert set(expected_ids) == {"txt", "srt", "json"}
            for row in (full, kept, compact_text):
                assert row["run_id"] == full["run_id"] and row["artifact_ids"] == expected_ids
            assert kept["truncated"] is large_pair
            assert full["text"].startswith(kept["text"])
        subtitle_id = excerpt[0]["artifact_ids"]["srt"]
        subtitles = await sdk.call_tool("get_artifact", {"artifact_id": subtitle_id})
        assert (
            not subtitles.is_error
            and subtitles.structured_content["operation_id"] == operation["operation_id"]
        )
        [_, resource] = subtitles.content
        assert resource.type == "resource"
        assert first_subtitle.encode() in base64.b64decode(resource.resource.blob)
        if not large_pair:
            path = f"/api/artifacts/{subtitle_id}"
            row = client.get(path).raise_for_status().json()
            client.request(
                "DELETE", path, json={"expected_updated_at": row["library_updated_at"]}
            ).raise_for_status()
            refreshed = (await sdk.call_tool("get_status", off_page)).structured_content
            [transcript] = refreshed["transcriptions"]
            assert refreshed["status"] == "succeeded" and "srt" not in transcript["artifact_ids"]
            assert transcript["text"] == transcript_text
            txt_id = transcript["artifact_ids"]["txt"]
            txt_path = f"/api/artifacts/{txt_id}"
            row = client.get(txt_path).raise_for_status().json()
            trashed = (
                client.request("DELETE", txt_path, json={"expected_updated_at": row["library_updated_at"]})
                .raise_for_status()
                .json()
            )
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8192)
                limits.setattr(mcp_results, "assistant_text", lambda *_: "Fixture reply. " + "Ł" * 20_000)
                hidden = await sdk.call_tool("get_status", off_page)
            assert not hidden.is_error and mcp_protocol.fits_event(hidden)
            assert hidden.structured_content["status"] == "succeeded"
            for receipt in (hidden.structured_content, json.loads(hidden.content[0].text)):
                [hidden_transcript] = receipt["transcriptions"]
                assert hidden_transcript["text"] == "" and hidden_transcript["source_unavailable"]
                assert hidden_transcript["artifact_ids"] == {"json": transcript["artifact_ids"]["json"]}
            client.post(
                txt_path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
            restored = (await sdk.call_tool("get_status", off_page)).structured_content
            assert restored["transcriptions"] == [transcript]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage",
    [
        "answer-dispatch",
        "planner-dispatch",
        "tool-reply",
        "clarification",
        "provider-uuid",
        "scoped-history",
        "allowed-history",
        "withdrawn-history",
        "legacy-answer",
        "completed-legacy-answer",
        "completed-missing-lineage",
        "completed-missing-receipt",
        "cached-legacy-answer",
    ],
)
async def test_mcp_audio_analysis_rechecks_the_transcript_before_model_dispatch(
    model, monkeypatch, stage, tmp_path
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from datetime import timedelta

    import httpx2
    from app.artifacts import register_file
    from app.chat_attachments import ChatAttachment, message_content
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Message, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_transcription import fake, wav

    fake(monkeypatch)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = (
        issue(client, profile="custom", capabilities=["text", "audio", "artifacts"])
        if stage in {"scoped-history", "legacy-answer"}
        else issue(client, profile="extended")
    )
    chat_preferences = {"model": "test-model"}
    if stage == "provider-uuid":
        configured = (
            client.post(
                "/api/chat/providers",
                json={
                    "key": "openai-compatible",
                    "name": "Fixture recording answer provider",
                    "location": "local",
                    "endpoint": "http://127.0.0.1:18821/v1",
                    "default_model": chat_preferences["model"],
                },
            )
            .raise_for_status()
            .json()
        )
        chat_preferences["provider"] = configured["reference"]
    quotation = "The recording said: Hello."
    model["reply"] = quotation
    final_decision = (
        {"kind": "clarify", "reason": "Ask for more detail", "response": quotation}
        if stage == "clarification"
        else tool("chat.reply", instruction="Deliver the answer from the completed recording analysis")
    )
    model["outcomes"] = [{"kind": "text", "description": "Answer using the attached recording"}]
    model["decisions"] = [
        tool("audio.analyze", audio="input:audio:1", instruction="Answer from the attached recording"),
        final_decision,
    ]

    def work(name):
        with control_session_factory()() as session:
            return tick(session, name)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        upload = await sdk.call_tool(
            "upload_artifact",
            {
                "kind": "audio",
                "filename": "fixture-recording.wav",
                "data_base64": base64.b64encode(wav()).decode(),
            },
        )
        assert not upload.is_error
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": "Answer using what was said in this recording.",
                "input_artifact_ids": [upload.structured_content["id"]],
                "preferences": chat_preferences,
            },
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        previous_text = "Earlier fixture document: BLUE-ORCHARD-COUNTER."
        inline_text = "Synthetic inline attachment: GREEN-PAPER-CLOCK."
        previous_question = "Earlier plain fixture question."
        previous_artifact_id = None
        if stage in {"scoped-history", "allowed-history", "withdrawn-history", "legacy-answer"}:
            file = tmp_path / "prior-fixture-document.txt"
            file.write_text(previous_text)
            with control_session_factory()() as session:
                history = accepted.structured_content["conversation_id"]
                original = session.scalar(select(Message).where(Message.conversation_id == history))
                prior = register_file(
                    session,
                    source=file,
                    artifact_type="text",
                    mime_type="text/plain",
                    original_filename=file.name,
                    run_id=None,
                )
                session.add_all(
                    [
                        Message(
                            conversation_id=history,
                            role="user",
                            content=message_content(
                                previous_question, [ChatAttachment(name="inline.txt", content=inline_text)]
                            ),
                            metadata_json={"user_text": previous_question},
                            created_at=original.created_at - timedelta(seconds=2),
                        ),
                        Message(
                            conversation_id=history,
                            role="assistant",
                            content=previous_text,
                            created_at=original.created_at - timedelta(seconds=1),
                            metadata_json={
                                "document_read_sources": [
                                    {
                                        "artifacts": [{"id": prior.id, "sha256": prior.sha256}],
                                        "available": True,
                                    }
                                ]
                            },
                        ),
                    ]
                )
                previous_artifact_id = prior.id
                session.commit()
        for _ in range(12):
            with control_session_factory()() as session:
                worker = session.scalar(select(Run).where(Run.executor_type == "whisper_transcribe"))
                if worker is not None and (answer_id := worker.metadata_json.get("answer_run_id")):
                    txt = worker.metadata_json["transcription"]["artifacts"]["txt"]
                    answer = session.get(Run, answer_id)
                    assert answer.status == "queued", answer.error_message
                    assert answer.parameters["transcript_sources"][-1]["artifact_id"] == txt
                    root_id = answer.parameters["controller_tool_context"]["root_id"]
                    if stage == "provider-uuid":
                        assert answer.parameters["provider_id"] == configured["id"]
                    break
            assert await asyncio.to_thread(work, "mcp-recording-analysis") is not None
        else:
            pytest.fail("Canonical recording analysis did not enqueue its answer")
        path = f"/api/artifacts/{txt}"

        def trash_transcript():
            record = client.get(path).raise_for_status().json()
            return (
                client.request("DELETE", path, json={"expected_updated_at": record["library_updated_at"]})
                .raise_for_status()
                .json()
            )

        if stage == "answer-dispatch":
            trash_transcript()
        if stage == "withdrawn-history":
            prior_path = f"/api/artifacts/{previous_artifact_id}"
            prior = client.get(prior_path).raise_for_status().json()
            client.request(
                "DELETE", prior_path, json={"expected_updated_at": prior["library_updated_at"]}
            ).raise_for_status()
        if stage == "legacy-answer":
            with control_session_factory()() as session:
                answer = session.get(Run, answer_id)
                answer.parameters = {
                    key: value
                    for key, value in answer.parameters.items()
                    if key not in {"mcp_scoped_history", "mcp_plain_history"}
                }
                session.commit()
        before = len(model["calls"])
        for _ in range(4):
            if await asyncio.to_thread(work, "mcp-recording-analysis-answer") == answer_id:
                break
        else:
            pytest.fail("The scheduler did not reach the queued recording answer")
        with control_session_factory()() as session:
            answer = session.get(Run, answer_id)
            if stage not in {"answer-dispatch", "withdrawn-history", "legacy-answer"}:
                assert answer.status == "succeeded"
                assert len(model["calls"]) == before + 1
                prompt = str(model["calls"][-1]["messages"])
                assert "Hello" in prompt
                if stage in {"scoped-history", "allowed-history"}:
                    assert previous_question in prompt and inline_text not in prompt
                    assert (previous_text in prompt) == (stage == "allowed-history")
            else:
                assert answer.status == "failed"
                assert "previous result is no longer available" in answer.error_message
                assert len(model["calls"]) == before
        if stage == "planner-dispatch" or stage.startswith(("completed-", "cached-")):
            if stage == "planner-dispatch":
                trash_transcript()
            else:
                with control_session_factory()() as session:
                    answer = session.get(Run, answer_id)
                    answer.summary = quotation
                    session.commit()
                if stage == "cached-legacy-answer":
                    # Let the controller freeze the observation before removing the scoped-history proof.
                    assert await asyncio.to_thread(work, "mcp-recording-analysis-observe") == root_id
                with control_session_factory()() as session:
                    answer = session.get(Run, answer_id)
                    missing = {
                        "completed-missing-receipt": {"transcript_sources"},
                        "completed-missing-lineage": {"controller_tool_context"},
                    }.get(stage, {"mcp_scoped_history", "mcp_plain_history"})
                    answer.parameters = {
                        key: value for key, value in answer.parameters.items() if key not in missing
                    }
                    session.commit()
            slot = len(model["calls"])
            model["reply"] = "The transcript is unavailable."
            await asyncio.to_thread(drain)
            assert model["calls"][slot:]
            assert all(quotation not in str(call["messages"]) for call in model["calls"][slot:])
            with control_session_factory()() as session:
                answer = session.get(Run, answer_id)
                assert answer.status == "succeeded"
                message = session.scalar(select(Message).where(Message.run_id == answer.id))
                assert message.content == quotation
                query = {"conversation_id": answer.conversation_id}
            history = await sdk.call_tool("get_conversation", query)
            assert not history.is_error
            assert quotation not in history.model_dump_json()
            if stage == "cached-legacy-answer":
                model["decisions"] = [tool("chat.reply", instruction="Write a short reply")]
                slot = len(model["calls"])
                followup = await sdk.call_tool(
                    "chat",
                    {
                        "conversation_id": query["conversation_id"],
                        "message": "Continue with what is available.",
                    },
                )
                assert not followup.is_error
                await asyncio.to_thread(drain)
                assert model["calls"][slot:]
                assert all(quotation not in str(call["messages"]) for call in model["calls"][slot:])
        elif stage in {"tool-reply", "clarification", "provider-uuid"}:
            slot = len(model["calls"])
            await asyncio.to_thread(drain)
            assert quotation in str(model["calls"][slot]["messages"])
            operation = {"operation_id": accepted.structured_content["operation_id"]}
            conversation = {"conversation_id": accepted.structured_content["conversation_id"]}
            finished = await sdk.call_tool("get_status", operation)
            assert not finished.is_error
            status = "waiting_for_clarification" if stage == "clarification" else "succeeded"
            assert finished.structured_content["status"] == status
            assert finished.structured_content["assistant_message"] == quotation
            if stage in {"tool-reply", "clarification"}:
                # The final reply also depends on the proof attached to the observed audio answer.
                with control_session_factory()() as session:
                    answer = session.get(Run, answer_id)
                    original = answer.parameters
                    answer.parameters = {
                        key: value for key, value in original.items() if key != "mcp_plain_history"
                    }
                    session.commit()
                unavailable = await sdk.call_tool("get_status", operation)
                assert unavailable.structured_content["assistant_message_source_unavailable"]
                assert quotation not in unavailable.model_dump_json()
                with control_session_factory()() as session:
                    session.get(Run, answer_id).parameters = original
                    session.commit()
            if stage == "provider-uuid":
                calls = model["calls"] + model["intent_calls"]
                assert {call["endpoint"] for call in calls} == {configured["endpoint"]}
            visible = (await sdk.call_tool("get_conversation", conversation)).structured_content["messages"]
            expected = {row["id"] for row in visible if row["message"] == quotation}
            assert expected
            trashed = trash_transcript()
            hidden = await sdk.call_tool("get_status", operation)
            history = await sdk.call_tool("get_conversation", conversation)
            assert hidden.structured_content["status"] == status
            assert hidden.structured_content["assistant_message"] is None
            assert quotation not in hidden.model_dump_json() and quotation not in history.model_dump_json()
            for row in history.structured_content["messages"]:
                if row["id"] in expected:
                    assert row["source_unavailable"] and row["message"] == ""
            client.post(
                path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
            restored = await sdk.call_tool("get_status", operation)
            assert restored.structured_content["assistant_message"] == quotation


@pytest.mark.asyncio
@pytest.mark.parametrize("named_account", [False, True], ids=["operator", "named-account"])
async def test_reconnected_history_preserves_chat_attachment_order_for_replay(request, named_account):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from contextlib import asynccontextmanager

    import httpx2
    from app.db import control_session_factory, reset_engine
    from app.models import McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    if named_account:
        owner, client, _ = request.getfixturevalue("accounts")
    else:
        owner = client = browser()
        owner.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "artifacts"])

    @asynccontextmanager
    async def connect():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    args = {
        "message": "Use the reference notes and the fixture image in the supplied order.",
        "preferences": {"model": "fixture"},
        "idempotency_key": "ordered-attachment-history",
    }
    async with connect() as sdk:
        attachments = []
        for kind, filename, data in (
            ("document", "before.txt", b"Read this note first."),
            ("image", "reference.png", png()),
            ("document", "after.txt", b"Read this note last."),
        ):
            uploaded = await sdk.call_tool(
                "upload_artifact",
                {"kind": kind, "filename": filename, "data_base64": base64.b64encode(data).decode()},
            )
            assert not uploaded.is_error
            attachments.append(uploaded.structured_content["id"])
        accepted = await sdk.call_tool("chat", {**args, "input_artifact_ids": [*attachments, attachments[0]]})
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation_id = accepted.structured_content["operation_id"]
        [run_id] = accepted.structured_content["run_ids"]
        query = {"conversation_id": accepted.structured_content["conversation_id"]}

    reset_engine()
    async with connect() as sdk:
        history = await sdk.call_tool("get_conversation", query)
        assert not history.is_error
        [entry] = history.structured_content["messages"]
        assert entry["message"] == args["message"] and entry["operation_id"] == operation_id
        assert entry["input_artifact_ids"] == attachments
        replay = await sdk.call_tool("chat", {**args, "input_artifact_ids": entry["input_artifact_ids"]})
        assert not replay.is_error and replay.structured_content["operation_id"] == operation_id

        conflict = await sdk.call_tool("chat", {**args, "input_artifact_ids": list(reversed(attachments))})
        assert conflict.is_error and conflict.structured_content["status_code"] == 409

        path = f"/api/artifacts/{attachments[-1]}"
        artifact = client.get(path).raise_for_status().json()
        client.request(
            "DELETE", path, json={"expected_updated_at": artifact["library_updated_at"]}
        ).raise_for_status()
        history = await sdk.call_tool("get_conversation", query)
        assert not history.is_error
        assert history.structured_content["messages"] == [{**entry, "input_artifact_ids": attachments[:2]}]

    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation_id]
        assert list(session.scalars(select(Run.id).where(Run.executor_type == "assistant_controller"))) == [
            run_id
        ]


@pytest.mark.asyncio
async def test_standards_client_uploads_and_reuses_a_document_in_chat(model):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app.db import control_session_factory
    from app.models import Artifact, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "documents", "artifacts"])
    document = "The fixture lists Warsaw and Łódź."
    digest = hashlib.sha256(document.encode()).hexdigest()
    model["outcomes"] = [{"kind": "text", "description": "Explain the attached document"}]
    model["reply"] = "The fixture lists Warsaw and Łódź."
    first_message = "What cities does the attached document list?"
    follow_up = "Check the same document again."

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        upload = {
            "kind": "document",
            "filename": "brief.txt",
            "data_base64": base64.b64encode(document.encode()).decode(),
            "idempotency_key": "fixture-document",
        }
        saved = await sdk.call_tool("upload_artifact", upload)
        repeated = await sdk.call_tool("upload_artifact", upload)
        assert not saved.is_error and not repeated.is_error
        uploaded = saved.structured_content
        assert repeated.structured_content["id"] == uploaded["id"] and uploaded["sha256"] == digest

        model["decisions"] = [
            tool("artifact.read", artifacts=["input:text:1"]),
            tool("chat.reply", instruction="Answer using the observed document"),
        ]
        first = await sdk.call_tool(
            "chat",
            {
                "message": first_message,
                "input_artifact_ids": [uploaded["id"]],
                "preferences": {"model": "test-model"},
            },
        )
        assert not first.is_error and first.structured_content["status"] == "queued"
        conversation_id = first.structured_content["conversation_id"]
        await asyncio.to_thread(drain)
        finished = await sdk.call_tool(
            "get_status", {"operation_id": first.structured_content["operation_id"]}
        )
        assert finished.structured_content["status"] == "succeeded", finished.structured_content["error"]
        assert finished.structured_content["assistant_message"] == document

        model["decisions"] = [
            tool("artifact.read", artifacts=["previous:text:1"]),
            tool("chat.reply", instruction="Check the documented cities again"),
        ]
        second = await sdk.call_tool("chat", {"message": follow_up, "conversation_id": conversation_id})
        assert not second.is_error and second.structured_content["conversation_id"] == conversation_id
        await asyncio.to_thread(drain)
        finished = await sdk.call_tool(
            "get_status", {"operation_id": second.structured_content["operation_id"]}
        )
        assert finished.structured_content["status"] == "succeeded", finished.structured_content["error"]
        assert finished.structured_content["assistant_message"] == document

        async def history():
            result = await sdk.call_tool("get_conversation", {"conversation_id": conversation_id})
            assert not result.is_error
            return result.structured_content["messages"]

        earlier, earlier_reply, recent, recent_reply = await history()
        assert (earlier["message"], recent["message"]) == (first_message, follow_up)
        assert [row["operation_id"] for row in (earlier, earlier_reply)] == [
            first.structured_content["operation_id"]
        ] * 2
        assert [row["operation_id"] for row in (recent, recent_reply)] == [
            second.structured_content["operation_id"]
        ] * 2
        recovered = await sdk.call_tool("get_status", {"operation_id": earlier_reply["operation_id"]})
        assert recovered.structured_content["assistant_message"] == document
        assert earlier["input_artifact_ids"] == [uploaded["id"]]
        assert "input_artifact_ids" not in recent
        reference = await sdk.call_tool("get_artifact", {"artifact_id": earlier["input_artifact_ids"][0]})
        assert reference.structured_content["sha256"] == digest

        file_path = f"/api/artifacts/{uploaded['id']}"
        artifact_record = client.get(file_path).raise_for_status().json()
        trashed = (
            client.request(
                "DELETE", file_path, json={"expected_updated_at": artifact_record["library_updated_at"]}
            )
            .raise_for_status()
            .json()
        )
        without_file = await history()
        assert without_file[0] == {
            key: value for key, value in earlier.items() if key != "input_artifact_ids"
        }
        for saved_reply, hidden_reply in zip((earlier_reply, recent_reply), without_file[1::2], strict=True):
            assert hidden_reply["id"] == saved_reply["id"]
            assert hidden_reply["message"] == "" and hidden_reply["source_unavailable"]
            receipt = await sdk.call_tool("get_status", {"operation_id": saved_reply["operation_id"]})
            assert not receipt.is_error and receipt.structured_content["status"] == "succeeded"
            assert receipt.structured_content["assistant_message"] is None
            assert document not in receipt.model_dump_json()
        before = len(model["calls"])
        model["decisions"] = [tool("chat.reply", instruction="Answer without relying on the withdrawn file")]
        model["reply"] = "Please attach the document again."
        third = await sdk.call_tool(
            "chat", {"message": "Can you answer my question again?", "conversation_id": conversation_id}
        )
        assert not third.is_error
        await asyncio.to_thread(drain)
        assert model["calls"][before:]
        assert all(document not in str(call["messages"]) for call in model["calls"][before:])
        client.post(
            file_path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        assert (await history())[:4] == [earlier, earlier_reply, recent, recent_reply]
        with control_session_factory()() as session:
            # Keep the artifact visible in Library while changing the saved read fingerprint.
            artifact = session.get(Artifact, uploaded["id"])
            artifact.size_bytes += 1
            session.commit()
        assert client.get(file_path).raise_for_status().json()["trashed_at"] is None
        changed = await sdk.call_tool("get_status", {"operation_id": earlier_reply["operation_id"]})
        assert changed.structured_content["status"] == "succeeded"
        assert changed.structured_content["assistant_message"] is None

    with control_session_factory()() as session:
        reads = list(
            session.scalars(
                select(Run).where(Run.executor_type == "assistant_artifact").order_by(Run.created_at, Run.id)
            )
        )
        assert len(reads) == 2
        for run, alias in zip(reads, ["input:text:1", "previous:text:1"], strict=True):
            [item] = run.metadata_json["controller_tool_result"]["artifacts"]
            assert (item["alias"], item["sha256"], item["text"]) == (alias, digest, document)
        artifact = session.get(Artifact, uploaded["id"])
        assert artifact.run_id is None

    browser_threads = client.get(f"/api/chat/conversations/{conversation_id}").raise_for_status().json()
    all_metadata = {
        row["content"]: row["metadata"] for row in browser_threads["messages"] if row["role"] == "user"
    }
    [receipt] = all_metadata[first_message]["attachments"]
    assert (receipt["id"], receipt["name"], receipt["sha256"], receipt["size_bytes"]) == (
        uploaded["id"],
        "brief.txt",
        digest,
        len(document.encode()),
    )
    assert not all_metadata[follow_up].get("attachments")
    assert client.get(f"/api/artifacts/{receipt['id']}/file").raise_for_status().content == document.encode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_at",
    [
        "clarify-before-sound",
        "clarify-after-setup-error",
        "clarify-after-prerequisite-error",
        "mix-failed",
        "music-stem-only",
    ],
)
async def test_standards_client_reports_unfinished_soundtrack_with_completed_files(
    sports_car_turn, stop_at, monkeypatch, request
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    question = "The image and silent film are ready. Should I continue with sound later?"
    message = SPORTS_CAR_REQUEST
    soundtrack = "effects"
    shared_prerequisite = stop_at == "clarify-after-prerequisite-error"
    if stop_at == "clarify-before-sound":
        sports_car_turn["actions"][2:] = [react_action("ask_user", question=question)]
    elif stop_at == "clarify-after-setup-error":
        monkeypatch.setattr("app.effects.capabilities", lambda: {"available": False})
        sports_car_turn["actions"][-1] = react_action("ask_user", question=question)
    elif shared_prerequisite:
        request.getfixturevalue("sound_bridge")
    elif stop_at == "music-stem-only":
        request.getfixturevalue("music_bridge")
        message = "Create an image of a futuristic sports car, animate it and mix an orchestral score into the film."
        soundtrack = "music"
        sports_car_turn["immediate"][-1].update(
            description="An orchestral score mixed into the film", soundtrack=soundtrack
        )
        sports_car_turn["actions"][2] = react_action(
            "audio_music", instruction="Write an orchestral score of ten seconds"
        )
        sports_car_turn["actions"].append(sports_car_turn["actions"][-1])
    else:
        from app.executors import EXECUTORS
        from app.runs import mark_failed, transition
        from app.state import RunStatus

        request.getfixturevalue("mix_bridge")

        class FailedMix:
            def execute(self, session, run):
                transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
                transition(session, run, RunStatus.RUNNING, event_type="executor.started")
                mark_failed(
                    session,
                    run,
                    "SyntheticMixerError",
                    "Fixture mixer stopped before publishing MP4. "
                    + "The soundtrack remains available in the Library. " * 3,
                )
                return "done"

        monkeypatch.setitem(EXECUTORS, "timeline_render", FailedMix())
        sports_car_turn["actions"].append(sports_car_turn["actions"][-1])

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended") if shared_prerequisite else issue(client)
    other = issue(client)
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool("chat", {"message": message, "preferences": {"model": "test-model"}})
        assert not accepted.is_error
        receipt = accepted.structured_content
        operation = {"operation_id": receipt["operation_id"]}
        if shared_prerequisite:
            from app.dependencies import depend_on
            from app.runs import mark_failed, transition
            from app.state import RunStatus
            from sqlalchemy import select

            def wait_for_queued_sound():
                for _ in range(40):
                    with control_session_factory()() as session:
                        run_id = session.scalar(
                            select(Run.id).where(
                                Run.conversation_id == receipt["conversation_id"],
                                Run.executor_type == "mmaudio_effects",
                                Run.status == "queued",
                            )
                        )
                        if run_id:
                            return run_id
                        assert tick(session, "sdk prerequisite fixture") is not None
                raise AssertionError("The fixture sound Run was never queued")

            sound_run_id = await asyncio.to_thread(wait_for_queued_sound)
            http.headers["Authorization"] = f"Bearer {other['token']}"
            separate = await sdk.call_tool(
                "chat", {"message": "A separate fixture operation.", "preferences": {"model": "test-model"}}
            )
            assert not separate.is_error and separate.structured_content["status"] == "queued"
            [other_run_id] = separate.structured_content["run_ids"]
            http.headers["Authorization"] = f"Bearer {grant['token']}"
            with control_session_factory()() as session:
                prerequisite = session.get(Run, other_run_id)
                depend_on(session, session.get(Run, sound_run_id), prerequisite)
                transition(session, prerequisite, RunStatus.CLAIMED, event_type="run.claimed")
                mark_failed(session, prerequisite, "FixtureFailure", "A separate prerequisite failed")
                session.commit()
            # A saved clarification can contain the scheduler's historical wording.
            saved_question = f"{question} Required Runs did not succeed: {other_run_id}."
            sports_car_turn["actions"][-1] = react_action("ask_user", question=saved_question)
            question += " A required Run did not succeed."
        if stop_at == "clarify-before-sound":
            root_id = accepted.structured_content["run_ids"][0]

            def observe_film():
                for _ in range(30):
                    with control_session_factory()() as session:
                        steps = session.get(Run, root_id).metadata_json["controller_steps"]
                        if len(steps) == 2 and steps[1].get("observation", {}).get("status") == "succeeded":
                            return
                        assert tick(session, "sdk unfinished soundtrack fixture") is not None
                raise AssertionError("The fixture film was never observed")

            await asyncio.to_thread(observe_film)
            active = await sdk.call_tool("get_status", operation)
            assert not active.is_error and not active.structured_content["terminal"]
            assert active.structured_content["remaining_outcomes"] == [
                {"kind": "audio", "remaining": 1, "soundtrack": "effects"}
            ]
            assert {item["type"] for item in active.structured_content["artifacts"]} == {"image", "video"}
        await asyncio.to_thread(drain)
        response = await sdk.call_tool("get_status", operation)
        assert not response.is_error
        result = response.structured_content
        if shared_prerequisite:
            with control_session_factory()() as session:
                current = session.get(Run, receipt["run_ids"][0])
                saved_observation = current.metadata_json["controller_steps"][-1]["observation"]["errors"]
                assert other_run_id in str(saved_observation)
                decision = session.get(Run, current.metadata_json["decision_run_id"])
                planner_errors = decision.parameters["decision_context"]["observations"][-1]["errors"]
            assert (other_run_id in response.model_dump_json(), other_run_id in str(planner_errors)) == (
                False,
                False,
            )
            history = await sdk.call_tool("get_conversation", {"conversation_id": result["conversation_id"]})
            assert not history.is_error and other_run_id not in history.model_dump_json()
        assert result["terminal"] and "soundtrack_mixes" not in result
        if stop_at in {"mix-failed", "music-stem-only"}:
            assert result["status"] == "partially_completed" and result["error"]
            assert {item["type"] for item in result["artifacts"]} == {"image", "video", "audio"}
        else:
            assert result["status"] == "waiting_for_clarification"
            assert result["assistant_message"] == question and result["error"] is None
            assert result["next_action"] == {"tool": "chat", "conversation_id": result["conversation_id"]}
            assert {item["type"] for item in result["artifacts"]} == {"image", "video"}
        if stop_at in {"clarify-before-sound", "music-stem-only"}:
            assert "failed_steps" not in result
        else:
            [failure] = result["failed_steps"]
            assert failure["tool"] == "audio.effects" and failure["run_id"] in result["run_ids"]
            expected = {
                "mix-failed": "Fixture mixer stopped",
                "clarify-after-setup-error": "Local film sound needs setup",
                "clarify-after-prerequisite-error": "A required Run did not succeed",
            }[stop_at]
            assert any(expected in error["message"] for error in failure["errors"])
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
                limits.setattr(mcp_results, "assistant_text", lambda *_: question + "\x1b" * 31_000)
                compact = await sdk.call_tool("get_status", operation)
                assert not compact.is_error and mcp_protocol.fits_event(compact)
            assert compact.structured_content["details_truncated"]
            assert compact.structured_content["failed_steps"] == [failure]
            summary = json.loads(compact.content[0].text)
            [failed_step] = summary["failed_steps"]
            assert failed_step["tool"] == failure["tool"] and failed_step["run_id"] == failure["run_id"]
            assert any(expected in error["message"] for error in failed_step["errors"])
            if shared_prerequisite:
                assert other_run_id not in compact.model_dump_json()
            if stop_at == "mix-failed":
                assert summary["failed_steps_truncated"] is True
                assert compact.structured_content["failed_steps_truncated"] is False
        if stop_at == "music-stem-only":
            assert "music still needs to be mixed into the film" in result["error"]["message"]
        assert result["remaining_outcomes"] == [{"kind": "audio", "remaining": 1, "soundtrack": soundtrack}]
        for file in result["artifacts"]:
            downloaded = (await http.get(file["download_url"])).raise_for_status().content
            assert hashlib.sha256(downloaded).hexdigest() == file["sha256"]
        final = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        assert final.structured_content == result
        if shared_prerequisite:
            sports_car_turn["immediate"] = [{"kind": "text", "description": "Acknowledge the pause"}]
            sports_car_turn["actions"] = [react_action("chat_reply", instruction="Acknowledge the pause")]
            follow_up = await sdk.call_tool(
                "chat", {"conversation_id": result["conversation_id"], "message": "Continue later."}
            )
            assert not follow_up.is_error and follow_up.structured_content["status"] == "queued"
            [follow_up_id] = follow_up.structured_content["run_ids"]

            def follow_up_context():
                with control_session_factory()() as session:
                    assert tick(session, "sdk prerequisite follow-up fixture") == follow_up_id
                    root = session.get(Run, follow_up_id)
                    decision = session.get(Run, root.metadata_json["decision_run_id"])
                    return decision.parameters["decision_context"]["recent_context"]

            context = await asyncio.to_thread(follow_up_context)
            assert {"role": "assistant", "content": question} in context
            assert other_run_id not in str(context)
            await asyncio.to_thread(drain)
            completed = await sdk.call_tool(
                "get_status", {"operation_id": follow_up.structured_content["operation_id"]}
            )
            assert completed.structured_content["status"] == "succeeded", completed.structured_content
            provider_context = sports_car_turn["calls"][-1]["messages"]
            assert question in str(provider_context)
            assert other_run_id not in str(provider_context)
        http.headers["Authorization"] = f"Bearer {other['token']}"
        denied = await sdk.call_tool("get_status", operation)
        assert denied.is_error and denied.structured_content["status_code"] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["render", "stop", "hidden-score", "wrong-film", "existing-film"])
async def test_standards_client_delivers_a_film_with_its_generated_score(
    sports_car_turn, cpu_film_bridge, music_bridge, monkeypatch, mode
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    av = pytest.importorskip("av", reason="Requires the station's CPU media dependencies")
    import sys
    from io import BytesIO

    import httpx2
    from ai_station_runner import app as native_app
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Artifact, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    # The music fixture owns the current process manager. Run the CPU
    # timeline fixture's script on that same manager for render requests.
    manager = native_app.manager()
    launch = manager.start
    renders = []

    def start(**kwargs):
        if kwargs["executor"] == "timeline_render":
            assert kwargs["argv"][:2] == ["/fixed-timeline-scope", "4096"]
            renders.append(kwargs["run_id"])
            kwargs["argv"] = [sys.executable, str(cpu_film_bridge["timeline_script"]), kwargs["argv"][-1]]
            kwargs["env"] = {**kwargs["env"], **cpu_film_bridge["timeline_test_environment"]}
        return launch(**kwargs)

    monkeypatch.setattr(manager, "start", start)
    message = (
        "Create an image of a futuristic sports car, animate it and mix an orchestral score into the film."
    )
    sports_car_turn["immediate"][-1].update(
        description="An orchestral score in the film", soundtrack="music", reference_mode="sequential"
    )
    sports_car_turn["actions"][2:] = [
        react_action("audio_music", instruction="Write an orchestral score of ten seconds"),
        react_action(
            "audio_mix_score",
            instruction="Mix the score into the new film",
            video="input:video:1" if mode == "wrong-film" else "step:2:video:1",
            score="step:3:audio:1",
        ),
        "Thought: The mixed film was observed.\nAnswer: Your image and scored film are ready.",
    ]
    if mode == "hidden-score":
        sports_car_turn["actions"].append(sports_car_turn["actions"][-1])
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    payload = {"message": message, "preferences": {"model": "test-model"}, "idempotency_key": "scored-film"}
    if mode == "wrong-film":
        from test_effects import source_video

        payload["input_artifact_ids"] = [source_video(client)]
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as sdk,
    ):
        await sdk.initialize()
        prior_film = None
        if mode == "existing-film":
            sports_car_turn["immediate"] = sports_car_turn["immediate"][:2]
            sports_car_turn["actions"] = [
                *sports_car_turn["actions"][:2],
                "Thought: The source film is ready.\nAnswer: Your silent film is ready.",
            ]
            first = await sdk.call_tool(
                "chat",
                {
                    "message": "Create and animate an image of a futuristic sports car.",
                    "preferences": payload["preferences"],
                },
            )
            assert not first.is_error
            await asyncio.to_thread(drain)
            first_receipt = (
                await sdk.call_tool("get_status", {"operation_id": first.structured_content["operation_id"]})
            ).structured_content
            assert first_receipt["status"] == "succeeded", first_receipt["error"]
            [prior_film] = [item for item in first_receipt["artifacts"] if item["type"] == "video"]
            payload.update(
                message="Mix an orchestral score into the attached film.",
                conversation_id=first_receipt["conversation_id"],
                input_artifact_ids=[prior_film["id"]],
            )
            sports_car_turn["immediate"] = [
                {
                    "kind": "audio",
                    "description": "An orchestral score in the supplied film",
                    "soundtrack": "music",
                    "reference_mode": "provided",
                    "source_inputs": ["input:video:1"],
                }
            ]
            sports_car_turn["actions"] = [
                react_action("audio_music", instruction="Write an orchestral score of ten seconds"),
                react_action(
                    "audio_mix_score",
                    instruction="Mix the score into the film",
                    video="input:video:1",
                    score="step:1:audio:1",
                ),
                "Thought: The scored film is ready.\nAnswer: Your film with music is ready.",
            ]
        submitted = await sdk.call_tool("chat", payload)
        assert not submitted.is_error
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        render_id = None
        if mode in {"stop", "hidden-score"}:
            task_id = submitted.structured_content["task_id"]

            def queue_mix():
                for _ in range(50):
                    with control_session_factory()() as session:
                        render = session.scalar(
                            select(Run).where(Run.task_id == task_id, Run.executor_type == "timeline_render")
                        )
                        if render is not None:
                            assert render.status == "queued"
                            if mode == "hidden-score":
                                score = session.get(
                                    Artifact, render.parameters["manifest"]["tracks"][0]["artifact_id"]
                                )
                                score.metadata_json = {**score.metadata_json, "internal_media": True}
                                session.commit()
                            return render.id
                        assert tick(session, "queued score mix fixture") is not None
                raise AssertionError("Chat did not enqueue the score mix")

            render_id = await asyncio.to_thread(queue_mix)
            if mode == "stop":
                stopped = await sdk.call_tool("cancel", operation)
                assert not stopped.is_error
        await asyncio.to_thread(drain)
        response = await sdk.call_tool("get_status", operation)
        assert not response.is_error
        status = response.structured_content
        if mode == "wrong-film":
            assert status["terminal"] and status["status"] == "partially_completed" and renders == []
            assert status["remaining_outcomes"] == [{"kind": "audio", "remaining": 1, "soundtrack": "music"}]
            with control_session_factory()() as session:
                root = session.get(Run, submitted.structured_content["run_ids"][0])
                assert [step["tool"] for step in root.metadata_json["controller_steps"]] == [
                    "image.generate",
                    "video.generate",
                    "audio.music",
                ]
                decision = session.get(Run, root.metadata_json["decision_run_id"])
                assert "Use the film generated for this request" in json.dumps(
                    decision.parameters["decision_attempts"]
                )
            return
        if mode not in {"render", "existing-film"}:
            assert renders == [] and "soundtrack_mixes" not in status
            assert status["terminal"] and status["remaining_outcomes"] == [
                {"kind": "audio", "remaining": 1, "soundtrack": "music"}
            ]
            assert status["status"] == ("canceled" if mode == "stop" else "partially_completed")
            if mode == "hidden-score":
                assert {item["type"] for item in status["artifacts"]} == {"image", "video"}
                [failure] = status["failed_steps"]
                assert failure["tool"] == "audio.mix_score"
                assert "available video and score files" in failure["errors"][0]["message"]
                [job] = status["media_jobs"]
                film = next(item for item in status["artifacts"] if item["type"] == "video")
                assert job["final_artifact_id"] == film["id"]
                with monkeypatch.context() as limits:
                    limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
                    limits.setattr(
                        mcp_results, "assistant_text", lambda *_: "The film is ready. " + "\x1b" * 31_000
                    )
                    page = {**operation, "artifact_limit": 1}
                    compact = await sdk.call_tool("get_status", page)
                    assert mcp_protocol.fits_event(compact)
                    output = {key: job[key] for key in ("task_id", "kind", "final_artifact_id")}
                    receipt = json.loads(compact.content[0].text)
                    for view in (receipt, compact.structured_content):
                        assert view["details_truncated"] and view["status"] == "partially_completed"
                        assert view["media_outputs"] == [output]
                        assert view.get("media_outputs_truncated") is not True
                        assert film["id"] not in view["artifact_ids"]
                    fetched = await sdk.call_tool(
                        "get_artifact", {"artifact_id": receipt["media_outputs"][0]["final_artifact_id"]}
                    )
                    assert not fetched.is_error and fetched.structured_content["sha256"] == film["sha256"]
                    original = (await http.get(fetched.structured_content["download_url"])).raise_for_status()
                    assert hashlib.sha256(original.content).hexdigest() == film["sha256"]

                    path = f"/api/artifacts/{film['id']}"
                    row = client.get(path).raise_for_status().json()
                    trashed = (
                        client.request(
                            "DELETE", path, json={"expected_updated_at": row["library_updated_at"]}
                        )
                        .raise_for_status()
                        .json()
                    )
                    hidden = await sdk.call_tool("get_status", page)
                    assert hidden.structured_content["status"] == "partially_completed"
                    for view in (json.loads(hidden.content[0].text), hidden.structured_content):
                        assert "media_outputs" not in view
                    assert (await http.get(film["download_url"])).status_code == 404
                    client.post(
                        path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
                    ).raise_for_status()
                    restored = await sdk.call_tool("get_status", page)
                    assert json.loads(restored.content[0].text)["media_outputs"] == [output]
            with control_session_factory()() as session:
                render = session.get(Run, render_id)
                assert render.status == ("canceled" if mode == "stop" else "failed")
            return
        assert status["status"] == "succeeded" and status["terminal"], status["error"]
        assert "remaining_outcomes" not in status and "failed_steps" not in status
        [mix] = status["soundtrack_mixes"]
        assert mix["kind"] == "music" and renders == [mix["run_id"]]
        files = {item["id"]: item for item in status["artifacts"]}
        film, score = files[mix["video_artifact_id"]], files[mix["soundtrack_artifact_id"]]
        if prior_film:
            source = prior_film
            assert mix["source_video_artifact_id"] == source["id"]
            assert source["id"] not in files and source["run_id"] not in status["run_ids"]
            fetched = await sdk.call_tool("get_artifact", {"artifact_id": source["id"]})
            assert not fetched.is_error
            assert fetched.structured_content["operation_id"] == source["operation_id"]
            assert fetched.structured_content["sha256"] == source["sha256"]
        else:
            source = files[mix["source_video_artifact_id"]]
        assert film["duration_seconds"] == source["duration_seconds"]
        assert score["type"] == "audio"
        with control_session_factory()() as session:
            render = session.get(Run, mix["run_id"])
            assert render.executor_type == "timeline_render" and render.requested_gpu == "none"
            assert session.get(Run, score["run_id"]).executor_type == "ace_step_music"
            assert set(session.get(Artifact, film["id"]).parent_artifact_ids) == {source["id"], score["id"]}
        replay = await sdk.call_tool("chat", payload)
        assert replay.structured_content["soundtrack_mixes"] == [mix]
        offset = list(files).index(film["id"])
        page = await sdk.call_tool(
            "get_status", {**operation, "artifact_offset": offset, "artifact_limit": 1}
        )
        assert page.structured_content["artifacts"] == [film]
        assert page.structured_content["soundtrack_mixes"] == [mix]
        separate = score if prior_film else source
        separate_page = {
            **operation,
            "artifact_offset": list(files).index(separate["id"]),
            "artifact_limit": 1,
        }
        off_page = await sdk.call_tool("get_status", separate_page)
        assert off_page.structured_content["artifacts"] == [separate]
        [off_page_mix] = off_page.structured_content["soundtrack_mixes"]
        assert off_page_mix == mix
        linked = await sdk.call_tool("get_artifact", {"artifact_id": off_page_mix["video_artifact_id"]})
        assert not linked.is_error
        assert linked.structured_content["download_url"] == film["download_url"]
        original = (await http.get(linked.structured_content["download_url"])).raise_for_status().content
        assert hashlib.sha256(original).hexdigest() == film["sha256"]
        with av.open(BytesIO(original)) as media:
            assert len(media.streams.video) == len(media.streams.audio) == 1
            assert sum(frame.samples for frame in media.decode(audio=0)) >= int(
                film["duration_seconds"] * 48000
            )
        if prior_film:
            path = f"/api/artifacts/{source['id']}"
            row = client.get(path).raise_for_status().json()
            trashed = (
                client.request("DELETE", path, json={"expected_updated_at": row["library_updated_at"]})
                .raise_for_status()
                .json()
            )
            restricted = await sdk.call_tool("get_status", operation)
            assert restricted.structured_content["status"] == "succeeded"
            assert restricted.structured_content["soundtrack_mixes"] == [
                {**mix, "source_video_artifact_id": None}
            ]
            denied = await sdk.call_tool("get_artifact", {"artifact_id": source["id"]})
            assert denied.is_error and denied.structured_content["status_code"] == 404
            client.post(
                path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
            restored = await sdk.call_tool("get_status", operation)
            assert restored.structured_content["soundtrack_mixes"] == [mix]
            assert renders == [mix["run_id"]]
            return
        [job] = page.structured_content["media_jobs"]
        assert job["final_artifact_id"] == source["id"]

        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
            limits.setattr(mcp_results, "assistant_text", lambda *_: "The film is ready. " + "\x1b" * 31_000)
            compacted = await sdk.call_tool("get_status", separate_page)
            assert mcp_protocol.fits_event(compacted)
        compact = compacted.structured_content
        assert compact["details_truncated"]
        assert compact["artifacts"] == [source]
        assert compact["soundtrack_mixes"] == [mix] and compact["media_jobs"] == [job]
        assert json.loads(compacted.content[0].text)["soundtrack_mixes"] == [mix]

        with control_session_factory()() as session:
            withdrawn_score = session.get(Artifact, score["id"])
            withdrawn_score.metadata_json = {**withdrawn_score.metadata_json, "internal_media": True}
            session.commit()
        restricted = await sdk.call_tool("get_status", operation)
        assert score["id"] not in {item["id"] for item in restricted.structured_content["artifacts"]}
        assert restricted.structured_content["soundtrack_mixes"] == [{**mix, "soundtrack_artifact_id": None}]

        path = f"/api/artifacts/{film['id']}"
        revision = client.get(path).raise_for_status().json()["library_updated_at"]
        trashed = (
            client.request("DELETE", path, json={"expected_updated_at": revision}).raise_for_status().json()
        )
        hidden = await sdk.call_tool("get_status", separate_page)
        assert hidden.structured_content["status"] == "succeeded"
        assert "soundtrack_mixes" not in hidden.structured_content
        assert (await http.get(film["download_url"])).status_code == 404
        client.post(
            path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        restored = await sdk.call_tool("get_status", separate_page)
        assert restored.structured_content["soundtrack_mixes"] == [{**mix, "soundtrack_artifact_id": None}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "client_kind",
    [
        "sdk",
        pytest.param(
            "installed_hermes",
            marks=pytest.mark.skipif(
                os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1",
                reason="Requires the opt-in installed Hermes client",
            ),
        ),
    ],
)
async def test_standards_client_pages_chat_artifacts_beyond_the_browser_history_limit(
    model, bridge, monkeypatch, tmp_path, client_kind
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol
    from app.artifacts import register_file
    from app.executors import EXECUTORS
    from app.runs import transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    original = png()
    source = tmp_path / "synthetic-output.png"
    source.write_bytes(original)
    eligible = []

    class FixtureImageBatch:
        def execute(self, session, run):
            transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
            transition(session, run, RunStatus.RUNNING, event_type="executor.started")
            for index in range(50):
                artifact = register_file(
                    session,
                    source=source,
                    artifact_type="image",
                    mime_type="image/png",
                    original_filename=f"synthetic-output-{index:02}.png",
                    run_id=run.id,
                    metadata={"internal_media": index == 0},
                )
                if index:
                    eligible.append(artifact.id)
            transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed")
            session.commit()
            return "done"

    model["decisions"] = [tool("image.generate", instruction="Create image variations"), finish(1)]
    monkeypatch.setitem(EXECUTORS, "photo_pipe", FixtureImageBatch())
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    endpoint = "http://127.0.0.1:8765/mcp"

    @asynccontextmanager
    async def connected_client(http):
        if client_kind == "sdk":
            async with (
                streamable_http_client(endpoint, http_client=http) as (read, write),
                ClientSession(read, write, read_timeout_seconds=8) as sdk,
            ):
                await sdk.initialize()
                yield sdk, None
            return

        task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, token)
        server = task("ai_station")
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            yield server.session, profile
        finally:
            await server.shutdown()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        connected_client(http) as (sdk, profile),
    ):
        if profile is not None:
            from tools.mcp_tool_handlers import _render_call_tool_result

        submitted = await sdk.call_tool(
            "chat", {"message": "Create some images", "preferences": {"model": "test-model"}}
        )
        assert not submitted.is_error, submitted.structured_content
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        await asyncio.to_thread(drain)
        assert len(eligible) == 49
        decision = json.loads(model["calls"][-1]["messages"][1]["content"])
        observed = [
            (item["alias"], item["name"])
            for item in decision["inputs_and_results"]
            if item.get("origin") == "current_result"
        ]
        assert observed == [
            (f"step:1:image:{index}", f"synthetic-output-{index:02}.png") for index in range(1, 50)
        ]
        found, cursor = [], {}
        saw_compact_page = False
        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 4096)
            for _ in range(8):
                response = await sdk.call_tool(
                    "get_status", {**operation, "artifact_cursor": cursor, "artifact_limit": 7}
                )
                assert not response.is_error, response.structured_content
                assert response.structured_content["status"] == "succeeded"
                raw = response.content[0].text
                if profile is not None:
                    rendered = _render_call_tool_result(response, "ai_station", [], for_model=True)
                    raw = json.loads(rendered)["result"]
                compact = json.loads(raw)
                saw_compact_page |= "artifact_ids" in compact
                found.extend(
                    compact["artifact_ids"]
                    if "artifact_ids" in compact
                    else [item["id"] for item in compact["artifacts"]]
                )
                cursor = compact["next_artifact_cursor"]
                assert cursor == response.structured_content["next_artifact_cursor"]
                if cursor is None:
                    break
        assert saw_compact_page and cursor is None and found == eligible
        artifact = await sdk.call_tool("get_artifact", {"artifact_id": found[0], "delivery": "download"})
        assert not artifact.is_error
        assert artifact.structured_content["operation_id"] == operation["operation_id"]
        retrieved = await http.get(artifact.structured_content["download_url"])
        assert retrieved.raise_for_status().content == original
        if profile is not None:
            inline = await sdk.call_tool("get_artifact", {"artifact_id": found[0]})
            assert not inline.is_error and [block.type for block in inline.content] == ["text", "image"]
            paths = []
            rendered = _render_call_tool_result(inline, "ai_station", paths, for_model=True)
            [cached] = [Path(path) for path in paths]
            assert cached.resolve().is_relative_to(profile.resolve())
            assert cached.read_bytes() == original
            assert f"MEDIA:{cached}" in json.loads(rendered)["result"]


@pytest.mark.asyncio
@pytest.mark.parametrize("long_names", [False, True], ids=["item-limit", "byte-budget"])
async def test_standards_client_pages_all_eligible_operation_artifacts(monkeypatch, tmp_path, long_names):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.artifacts import register_file
    from app.executors import EXECUTORS
    from app.runs import mark_failed, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    source = tmp_path / "fixture.png"
    source.write_bytes(png())
    visible = []
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["images", "artifacts"])
    other = issue(client, profile="custom", capabilities=["images", "artifacts"])

    class FixtureImageBatch:
        def execute(self, session, run):
            transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
            transition(session, run, RunStatus.RUNNING, event_type="executor.started")
            for index in range(211):
                internal = index < 105
                flag = "true" if index == 104 else internal
                artifact = register_file(
                    session,
                    source=source,
                    artifact_type="image",
                    mime_type="image/png",
                    original_filename=f"frame-{index:03}" + ("🌆" * 275 if long_names else "") + ".png",
                    run_id=run.id,
                    metadata={"internal_media": flag},
                )
                if long_names:
                    artifact.created_at = run.created_at
                if not internal:
                    visible.append(artifact.id)
            mark_failed(session, run, "FixtureError", "A final fixture step failed")
            return "done"

    monkeypatch.setitem(EXECUTORS, "photo_pipe", FixtureImageBatch())
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        submitted = await sdk.call_tool(
            "generate_image", {"prompt": "A synthetic image batch", "model": "qwen"}
        )
        assert not submitted.is_error and submitted.structured_content["status"] == "queued"
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        await asyncio.to_thread(drain)
        if long_names:
            visible.sort()
        default = (await sdk.call_tool("get_status", operation)).structured_content
        assert default["status"] == "partially_completed" and default["terminal"]
        default_size = len(default["artifacts"])
        assert 0 < default_size < 100 if long_names else default_size == 100
        assert [item["id"] for item in default["artifacts"]] == visible[:default_size]
        assert default["next_artifact_offset"] == default_size

        first = (await sdk.call_tool("get_status", {**operation, "artifact_limit": 35})).structured_content
        page, found = first, []
        while True:
            found.extend(item["id"] for item in page["artifacts"])
            if (offset := page["next_artifact_offset"]) is None:
                break
            assert offset == len(found) and offset < len(visible)
            response = await sdk.call_tool(
                "get_status", {**operation, "artifact_offset": offset, "artifact_limit": 35}
            )
            assert not response.is_error
            page = response.structured_content
            assert page["status"] == default["status"]
        assert found == visible and len(found) == 106
        past_end = (
            await sdk.call_tool("get_status", {**operation, "artifact_offset": 106})
        ).structured_content
        assert past_end["status"] == "partially_completed" and not past_end["artifacts"]
        denied = await sdk.call_tool("get_status", {**operation, "artifact_offset": -1})
        assert denied.is_error and denied.structured_content["status_code"] == 422

        cursor_start = await sdk.call_tool("get_status", {**operation, "artifact_cursor": {}})
        assert not cursor_start.is_error, cursor_start.structured_content
        page = cursor_start.structured_content
        assert page["artifacts"] == default["artifacts"]
        last = page["artifacts"][-1]
        cursor = page["next_artifact_cursor"]
        assert cursor == {"after": last["created_at"], "after_id": last["id"]}
        assert "next_artifact_offset" not in page
        path = f"/api/artifacts/{last['id']}"
        saved = client.get(path).raise_for_status().json()
        trashed = (
            client.request("DELETE", path, json={"expected_updated_at": saved["library_updated_at"]})
            .raise_for_status()
            .json()
        )
        shifted = await sdk.call_tool("get_status", {**operation, "artifact_offset": default_size})
        assert [item["id"] for item in shifted.structured_content["artifacts"]] == visible[default_size + 1 :]
        resumed = await sdk.call_tool(
            "wait_for_result", {**operation, "artifact_cursor": cursor, "wait_seconds": 0}
        )
        assert not resumed.is_error, resumed.structured_content
        page = resumed.structured_content
        assert [item["id"] for item in page["artifacts"]] == visible[default_size:]
        assert page["next_artifact_cursor"] is None and page["status"] == "partially_completed"
        client.post(
            path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        for invalid in ({"after": cursor["after"]}, {**cursor, "after": "2026-11-29T00:00:00"}):
            rejected = await sdk.call_tool("get_status", {**operation, "artifact_cursor": invalid})
            assert rejected.is_error and rejected.structured_content["status_code"] == 422
        rejected = await sdk.call_tool(
            "get_status", {**operation, "artifact_cursor": cursor, "artifact_offset": 1}
        )
        assert rejected.is_error and rejected.structured_content["status_code"] == 422

        http.headers["Authorization"] = f"Bearer {other['token']}"
        denied = await sdk.call_tool("get_status", {**operation, "artifact_offset": 100})
        assert denied.is_error and denied.structured_content["status_code"] == 404
        denied = await sdk.call_tool("get_status", {**operation, "artifact_cursor": cursor})
        assert denied.is_error and denied.structured_content["status_code"] == 404


@pytest.mark.asyncio
async def test_standards_client_can_page_artifacts_from_older_runs(accounts, tmp_path):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta

    import httpx2
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.mcp_operations import integration_session
    from app.models import Artifact, Conversation, Run
    from app.runs import mark_failed, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grants = [
        issue(client, profile="custom", capabilities=["images", "artifacts"]) for client in (alice, bob)
    ]
    token = grants[0]["token"]
    source = tmp_path / "earlier-output.txt"
    source.write_bytes(b"An original file from an earlier Run.")
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        submitted = await sdk.call_tool(
            "generate_image", {"prompt": "A synthetic archived task", "model": "qwen"}
        )
        assert not submitted.is_error, submitted.structured_content
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        [root_id] = submitted.structured_content["run_ids"]
        with control_session_factory()() as session:
            root = session.get(Run, root_id)
            transition(session, root, RunStatus.CLAIMED, event_type="run.claimed")
            mark_failed(session, root, "FixtureError", "The final synthetic Run failed")
            other_conversation = Conversation(owner_id=root.owner_id)
            session.add(other_conversation)
            session.flush()
            fields = {
                "task_id": root.task_id,
                "owner_id": root.owner_id,
                "conversation_id": root.conversation_id,
                "status": "succeeded",
            }
            older = Run(**fields, created_at=root.created_at - timedelta(seconds=1))
            recent = Run(**fields, created_at=root.created_at + timedelta(seconds=2))
            other = Run(**{**fields, "conversation_id": other_conversation.id})
            session.add_all((older, recent, other))
            session.flush()
            session.execute(
                Run.__table__.insert(),
                [{**fields, "created_at": root.created_at + timedelta(seconds=1)} for _ in range(1024)],
            )
            run_ids = (older.id, recent.id, other.id)
            session.commit()

        with integration_session(app, token, write=True) as (session, _, _):
            artifacts = [
                register_file(
                    session,
                    source=source,
                    run_id=run_id,
                    artifact_type="text",
                    mime_type="text/plain",
                    original_filename=f"output-{index}.txt",
                )
                for index, run_id in enumerate(run_ids)
            ]
            older_id, recent_id, _ = (artifact.id for artifact in artifacts)

        initial = await sdk.call_tool("get_status", {**operation, "artifact_cursor": {}, "artifact_limit": 1})
        assert not initial.is_error, initial.structured_content
        first = initial.structured_content
        assert run_ids[0] not in first["run_ids"] and run_ids[1] in first["run_ids"]
        assert first["terminal"] and first["status"] == "partially_completed"
        [older_file] = first["artifacts"]
        assert older_file["id"] == older_id and older_file["run_id"] == run_ids[0]
        assert older_file["operation_id"] == operation["operation_id"]
        assert (await http.get(older_file["download_url"])).raise_for_status().content == source.read_bytes()

        continued = await sdk.call_tool(
            "wait_for_result",
            {
                **operation,
                "artifact_cursor": first["next_artifact_cursor"],
                "artifact_limit": 1,
                "wait_seconds": 0,
            },
        )
        assert not continued.is_error, continued.structured_content
        assert [artifact["id"] for artifact in continued.structured_content["artifacts"]] == [recent_id]
        assert continued.structured_content["next_artifact_cursor"] is None
        full = await sdk.call_tool("get_status", operation)
        assert [artifact["id"] for artifact in full.structured_content["artifacts"]] == [older_id, recent_id]
        with integration_session(app, token, write=True) as (session, _, _):
            recent_output = session.get(Artifact, recent_id)
            recent_output.metadata_json = {**recent_output.metadata_json, "internal_media": True}
        past_end = await sdk.call_tool("get_status", {**operation, "artifact_offset": 1})
        assert not past_end.is_error, past_end.structured_content
        assert past_end.structured_content["status"] == "partially_completed"
        assert past_end.structured_content["artifacts"] == []

        http.headers["Authorization"] = f"Bearer {grants[1]['token']}"
        denied = await sdk.call_tool("get_status", operation)
        assert denied.is_error and denied.structured_content["status_code"] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "full-structured-result",
        "bounded-receipt",
        "bounded-short-reply",
        "bounded-long-error",
        "bounded-clarification",
        "long-saved-reply",
        "bounded-long-saved-reply",
    ],
)
async def test_standards_client_receives_large_operation_results(monkeypatch, tmp_path, mode):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.artifacts import register_file
    from app.mcp_operations import integration_session
    from app.models import Message, Run
    from app.runs import create_run, mark_failed, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    source = tmp_path / "fixture.png"
    source.write_bytes(png())
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    source_truncated = mode in {"long-saved-reply", "bounded-long-saved-reply"}
    grant = (
        issue(client)
        if source_truncated
        else issue(client, profile="custom", capabilities=["text", "images", "artifacts"])
    )
    other = issue(client) if source_truncated else None
    reduced_budget = mode not in {"full-structured-result", "long-saved-reply"}
    clarification = mode == "bounded-clarification"
    question = "Which image should I use for the film?" + " Describe the reference in your own words." * 16
    short_reply = mode == "bounded-short-reply"
    reply = "The image is ready." if short_reply else "The image is ready. " + "\x1b" * 31_000
    dummy_token = "ais_mcp_" + "x" * 43
    saved_reply = reply
    inline_limit = 32_000
    if source_truncated:
        reply = "The image is ready. " + "Opis zapisanej sceny Ł. " * (100 if reduced_budget else 1_500)
        if reduced_budget:
            inline_limit = 2_048
            monkeypatch.setattr(mcp_results, "MAX_INLINE_TEXT_CHARS", inline_limit)
        boundary = (256 if reduced_budget else inline_limit) - 2
        saved_reply = f"{reply[:boundary]}{dummy_token}{reply[boundary:]}"
        reply = saved_reply.replace(dummy_token, "[redacted]")
    long_error = mode == "bounded-long-error"
    error_message = "A final fixture step failed"
    if long_error:
        error_message += f" {dummy_token} " + "\x1b" * 1_900
    if reduced_budget:
        monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as sdk,
    ):
        await sdk.initialize()
        queued = await sdk.call_tool(
            "chat", {"message": "Review the result", "preferences": {"model": "fixture"}}
        )
        assert not queued.is_error, queued.structured_content
        receipt = queued.structured_content
        assert json.loads(queued.content[0].text) == receipt
        operation = {"operation_id": receipt["operation_id"]}
        # Prepare a saved result with the maximum number of error entries and text lengths.
        with integration_session(app, grant["token"], write=True) as (session, _control, _identity):
            root = session.get(Run, receipt["run_ids"][0])
            expected_run_ids = [root.id]
            message = session.scalar(
                select(Message).where(Message.run_id == root.id, Message.role == "assistant")
            )
            message.content = question if clarification else saved_reply
            message.metadata_json = {}
            steps = []
            for index in range(16):
                anchor = create_run(
                    session,
                    root.task,
                    run_type="image",
                    capability="image.generate",
                    executor_type="photo_pipe",
                    parent_run_id=root.id,
                )
                expected_run_ids.append(anchor.id)
                transition(session, anchor, RunStatus.CLAIMED, event_type="run.claimed")
                mark_failed(session, anchor, "FixtureError", "A fixture image step failed")
                steps.append(
                    {
                        "index": index,
                        "tool": "web.image_import" if index == 0 else "image.generate",
                        "reason": "Fixture output",
                        "run_id": anchor.id,
                        "observation": {
                            "status": "failed",
                            "errors": [
                                {
                                    "capability": "image.generate",
                                    "status": "failed",
                                    "error": f"Fixture step {index + 1} {dummy_token} " + "\x1b" * 950,
                                }
                            ]
                            * 4,
                        },
                    }
                )
                if index == 0:
                    artifact_ids = [
                        register_file(
                            session,
                            source=source,
                            artifact_type="image",
                            mime_type="image/png",
                            original_filename=name,
                            run_id=anchor.id,
                        ).id
                        for name in ("first.png", "second.png")
                    ]
            root.metadata_json = {**root.metadata_json, "controller_steps": steps}
            transition(session, root, RunStatus.CLAIMED, event_type="run.claimed")
            if clarification:
                # The controller updates its original response after the steps finish.
                # Later internal messages must never displace that saved response.
                session.add_all(
                    Message(
                        conversation_id=root.conversation_id,
                        run_id=steps[index % len(steps)]["run_id"],
                        role="assistant",
                        content=f"Internal fixture note {index}",
                        metadata_json={"controller_internal": True},
                        created_at=message.created_at + timedelta(seconds=index + 1),
                    )
                    for index in range(32)
                )
                root.metadata_json = {**root.metadata_json, "controller_outcome": "clarify"}
                transition(session, root, RunStatus.PREPARING, event_type="fixture.preparing")
                transition(session, root, RunStatus.RUNNING, event_type="fixture.running")
                transition(session, root, RunStatus.SUCCEEDED, event_type="fixture.clarify")
            else:
                mark_failed(session, root, "FixtureError", error_message)

        response = await sdk.call_tool("get_status", {**operation, "artifact_limit": 1})
        assert not response.is_error, response.structured_content
        status = response.structured_content
        assert status["terminal"]
        assert status["run_ids"] == expected_run_ids and not status.get("run_ids_truncated")
        if clarification:
            assert status["status"] == "waiting_for_clarification" and status["error"] is None
            assert status["assistant_message"] == question
            assert status["next_action"] == {"tool": "chat", "conversation_id": status["conversation_id"]}
            assert json.loads(response.content[0].text)["assistant_message"] == question
        else:
            assert status["status"] == "partially_completed" and status["error"]["type"] == "FixtureError"
        if reduced_budget:
            assert status["details_truncated"] and status["failed_steps_truncated"]
            if short_reply:
                assert status["assistant_message"] == reply
                assert not status.get("assistant_message_truncated")
            elif not clarification:
                assert status["assistant_message"].startswith("The image is ready.")
                assert status["assistant_message_truncated"] is True
        else:
            assert "details_truncated" not in status
            assert status["assistant_message"] == reply[:inline_limit]
            assert len(status["failed_steps"]) == 16
            assert all(len(step["errors"]) == 4 for step in status["failed_steps"])
        if mode == "bounded-receipt":
            cursor_page = await sdk.call_tool(
                "get_status", {**operation, "artifact_cursor": {}, "artifact_limit": 1}
            )
            assert not cursor_page.is_error, cursor_page.structured_content
            cursor = cursor_page.structured_content["next_artifact_cursor"]
            assert json.loads(cursor_page.content[0].text)["next_artifact_cursor"] == cursor
            assert cursor["after_id"] == artifact_ids[0]
            continued = await sdk.call_tool(
                "get_status", {**operation, "artifact_cursor": cursor, "artifact_limit": 1}
            )
            assert not continued.is_error
            assert continued.structured_content["next_artifact_cursor"] is None
            assert [item["id"] for item in continued.structured_content["artifacts"]] == artifact_ids[1:]
        if source_truncated:
            assert status["assistant_message"] == reply[:inline_limit]
            assert status["assistant_message_truncated"] is True
            conversation = await asyncio.to_thread(
                client.get, f"/api/chat/conversations/{status['conversation_id']}"
            )
            saved = next(
                item
                for item in conversation.raise_for_status().json()["messages"]
                if item["run_id"] == expected_run_ids[0] and item["role"] == "assistant"
            )
            assert saved["content"] == saved_reply
        assert status["next_artifact_offset"] == 1
        assert [item["id"] for item in status["artifacts"]] == artifact_ids[:1]
        summary = json.loads(response.content[0].text)
        assert summary["operation_id"] == operation["operation_id"]
        assert summary["status"] == status["status"] and summary["terminal"]
        assert summary["run_status"] == ("succeeded" if clarification else "failed")
        if source_truncated and not reduced_budget:
            assert summary == status
        else:
            assert len(response.content[0].text.encode("utf-8")) < (6_144 if long_error else 4_096)
            assert summary["run_ids"] == expected_run_ids[:8] and summary["run_ids_truncated"] is True
            assert summary["failed_steps_truncated"] is True
            failures = summary["failed_steps"]
            assert [step["tool"] for step in failures] == ["web.image_import", "image.generate"]
            assert [step["run_id"] for step in failures] == expected_run_ids[1:3]
            for index, step in enumerate(failures, start=1):
                [step_error] = step["errors"]
                assert step_error["capability"] == "image.generate" and step_error["status"] == "failed"
                assert step_error["message"] == f"Fixture step {index} [redacted]"
            assert dummy_token not in response.model_dump_json()
            if reduced_budget:
                assert status["failed_steps"] == failures
            assert summary["next_artifact_offset"] == 1 and summary["artifact_ids"] == artifact_ids[:1]
            if clarification or short_reply:
                assert summary["assistant_message"] == (question if clarification else reply)
                assert not summary.get("assistant_message_truncated")
            else:
                preview = summary["assistant_message"]
                assert preview.startswith("The image is ready.") and reply.startswith(preview)
                assert len(preview) < len(reply) and summary["assistant_message_truncated"] is True
        if clarification:
            assert "error" not in summary
        else:
            failure = summary["error"]
            assert failure["type"] == "FixtureError" and failure["run_id"] == receipt["run_ids"][0]
            if long_error:
                assert failure["message"].startswith("A final fixture step failed [redacted]")
                assert len(failure["message"]) < len(error_message) and failure["message_truncated"] is True
                assert dummy_token not in response.content[0].text
            else:
                assert failure["message"] == error_message and not failure.get("message_truncated")
            assert status["error"] == failure
        assert mcp_protocol.fits_event(response)
        following = await sdk.call_tool("get_status", {**operation, "artifact_offset": 1})
        assert not following.is_error and following.structured_content["next_artifact_offset"] is None
        assert [item["id"] for item in following.structured_content["artifacts"]] == artifact_ids[1:]
        assert json.loads(following.content[0].text)["assistant_message"] == summary["assistant_message"]
        assert json.loads(following.content[0].text).get("error") == summary.get("error")
        assert json.loads(following.content[0].text)["failed_steps"] == summary["failed_steps"]
        fetched = await sdk.call_tool("get_artifact", {"artifact_id": artifact_ids[1]})
        assert (
            not fetched.is_error and fetched.structured_content["sha256"] == hashlib.sha256(png()).hexdigest()
        )
        if source_truncated:
            assert "get_conversation" not in {tool.name for tool in (await sdk.list_tools()).tools}
            assert status["next_assistant_message_offset"] == inline_limit
            complete = summary["assistant_message"]
            assert summary["next_assistant_message_offset"] == len(complete)
            offset = summary["next_assistant_message_offset"]
            for index in range(16):
                tool = "wait_for_result" if index == 0 else "get_status"
                page = await sdk.call_tool(
                    tool,
                    {
                        **operation,
                        "assistant_message_offset": offset,
                        "artifact_limit": 1,
                        "artifact_offset": 1,
                    },
                )
                assert not page.is_error, page.structured_content
                assert mcp_protocol.fits_event(page)
                assert dummy_token not in page.model_dump_json()
                structured = page.structured_content
                text = json.loads(page.content[0].text)
                for result in (structured, text):
                    assert result["assistant_message_offset"] == offset
                    end = offset + len(result["assistant_message"])
                    assert end > offset and result["assistant_message"] == reply[offset:end]
                    assert result.get("next_assistant_message_offset") == (end if end < len(reply) else None)
                assert [artifact["id"] for artifact in structured["artifacts"]] == artifact_ids[1:]
                complete += text["assistant_message"]
                offset = text.get("next_assistant_message_offset")
                if offset is None:
                    break
            assert complete == reply and offset is None
            at_end = await sdk.call_tool("get_status", {**operation, "assistant_message_offset": len(reply)})
            assert at_end.structured_content["assistant_message"] == ""
            assert at_end.structured_content.get("next_assistant_message_offset") is None
            for invalid_offset in (-1, len(reply) + 1):
                invalid = await sdk.call_tool(
                    "get_status", {**operation, "assistant_message_offset": invalid_offset}
                )
                assert invalid.is_error and invalid.structured_content["status_code"] == 422
            http.headers["Authorization"] = f"Bearer {other['token']}"
            denied = await sdk.call_tool("get_status", {**operation, "assistant_message_offset": 1})
            assert denied.is_error and denied.structured_content["status_code"] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_kind", ["built-in", "registered", "unicode-exact", "unicode-folded"])
async def test_standards_client_selects_an_image_by_its_discovered_name(catalog_kind):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    import httpx2
    from app.db import control_session_factory
    from app.models import McpOperation, ModelDefinition, Run, Task
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select
    from test_image_models import registered

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator, profile="custom", capabilities=["images"])
    model_id, backend, removed_id = "juggernaut", "juggernaut", None
    multilingual = catalog_kind.startswith("unicode-")
    if catalog_kind != "built-in":
        with control_session_factory()() as session:
            model, _ = registered(session)
            if multilingual:
                model.name = "Émeraude Straße v10"
            removed = ModelDefinition(
                category="image", name=model.name.upper(), status="removed", metadata_json=model.metadata_json
            )
            session.add(removed)
            session.flush()
            model_id, backend, removed_id = model.id, "krea2", removed.id
            session.commit()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        catalog = (await sdk.call_tool("list_models", {"category": "image"})).structured_content["models"]
        entry = next(model for model in catalog if model["id"] == model_id)
        detail = await sdk.call_tool("get_model_info", {"model_id": model_id})
        assert not detail.is_error
        [selected] = detail.structured_content["models"]
        limits = selected["render_limits"]
        dimensions = {"minimum": 256, "maximum": 2048, "multipleOf": 32}
        expected = {
            "width": dimensions,
            "height": dimensions,
            "steps": {"minimum": 1, "maximum": 100 if removed_id else 150},
            "cfg": {"minimum": 1 if removed_id else 0, "maximum": 10 if removed_id else 30},
        }
        assert selected["backend"] == backend and selected["maximum_references"] == (2 if removed_id else 0)
        if removed_id:
            expected["maximum_pixels"] = 2_097_152
            assert limits == {
                "t2i": expected,
                "recompose": expected,
                "img2img": {
                    "max_side": {**dimensions, "maximum": 4096},
                    "steps": expected["steps"],
                },
            }
        else:
            assert limits == {"t2i": expected}
        assert "/configured/models/" not in detail.content[0].text
        if removed_id:
            assert removed_id not in {model["id"] for model in catalog}
            hidden = await sdk.call_tool("get_model_info", {"model_id": removed_id})
            assert hidden.is_error and hidden.structured_content["status_code"] == 404
        args = {
            "prompt": "A fixture landscape",
            "model": entry["name"].casefold() if catalog_kind == "unicode-folded" else entry["name"],
            "width": 768,
            "height": 1024,
            "steps": 8,
            "idempotency_key": "catalog-image-name",
        }
        if removed_id:
            retired = await sdk.call_tool(
                "generate_image", {**args, "model": removed_id, "idempotency_key": "removed-image-id"}
            )
            assert retired.is_error and retired.structured_content["status_code"] == 409
            for settings, guidance in (
                ({"steps": limits["t2i"]["steps"]["maximum"] + 1}, "Krea supports at most 100 steps"),
                ({"width": 2048, "height": 1152}, "Krea output must be at most two megapixels"),
                ({"cfg": 0.5}, "Krea requires CFG 1–10"),
            ):
                invalid = await sdk.call_tool("generate_image", {**args, **settings})
                assert invalid.is_error and invalid.structured_content["status_code"] == 422
                assert guidance in invalid.structured_content["error"]
                assert args["prompt"] not in invalid.content[0].text
        for field, value, error_type, limit in (
            ("width", 769, "multiple_of", {"multipleOf": 32}),
            ("height", 2080, "less_than_equal", {"maximum": 2048}),
            ("steps", 0, "greater_than_equal", {"minimum": 1}),
        ):
            invalid = await sdk.call_tool("generate_image", {**args, field: value})
            assert invalid.is_error and invalid.structured_content == {
                "error": "Invalid tool arguments",
                "fields": [{"path": [field], "type": error_type, "constraint": limit}],
                "status_code": 422,
            }
            assert json.loads(invalid.content[0].text) == invalid.structured_content
        with control_session_factory()() as session:
            for table in (McpOperation, Task, Run):
                assert session.scalar(select(func.count()).select_from(table)) == 0
        accepted = await sdk.call_tool("generate_image", args)
        assert not accepted.is_error, accepted.structured_content
        operation = accepted.structured_content
        assert operation["status"] == "queued"
        with control_session_factory()() as session:
            [run_id] = operation["run_ids"]
            run = session.get(Run, run_id)
            assert run.parameters["backend"] == backend
            assert [run.parameters[key] for key in ("width", "height", "steps")] == [768, 1024, 8]
            if removed_id:
                assert run.parameters["image_model"]["definition_id"] == model_id
            duplicate = "ÉMERAUDE STRASSE V10" if multilingual else entry["name"]
            session.add(ModelDefinition(category="image", name=duplicate, status="unverified"))
            session.commit()

        assert operation["model"] == entry["name"]
        assert operation["media_models"] == [
            {
                "run_id": run_id,
                "capability": "image.generate",
                "model_id": model_id,
                "model": entry["name"],
                "settings": {"width": 768, "height": 1024, "steps": 8},
            }
        ]
        polled = await sdk.call_tool("get_status", {"operation_id": operation["operation_id"]})
        assert polled.structured_content == operation
        replay = await sdk.call_tool("generate_image", args)
        assert not replay.is_error and replay.structured_content == operation
        ambiguous = await sdk.call_tool("generate_image", {**args, "idempotency_key": "new-model-request"})
        assert ambiguous.is_error and ambiguous.structured_content["status_code"] == 422
        assert "unique name" in ambiguous.structured_content["error"]
        with control_session_factory()() as session:
            assert session.scalar(select(func.count()).select_from(Run)) == 1
        exact_args = {**args, "model": model_id, "idempotency_key": "catalog-image-id"}
        exact = await sdk.call_tool("generate_image", exact_args)
        assert not exact.is_error and exact.structured_content["status"] == "queued"
        assert exact.structured_content["model"] == entry["name"]
        assert exact.structured_content["media_models"][0]["model_id"] == model_id
        with control_session_factory()() as session:
            [run_id] = exact.structured_content["run_ids"]
            run = session.get(Run, run_id)
            assert run.parameters["backend"] == backend
            if removed_id:
                assert run.parameters["image_model"]["definition_id"] == model_id
        if removed_id:
            for spelling in (model_id.upper(), UUID(model_id).hex, UUID(model_id).urn):
                equivalent = await sdk.call_tool("generate_image", {**exact_args, "model": spelling})
                assert not equivalent.is_error and equivalent.structured_content == exact.structured_content
            changed = await sdk.call_tool("generate_image", {**exact_args, "model": removed_id})
            assert changed.is_error and changed.structured_content == {
                "error": "This idempotency key was used for a different request",
                "status_code": 409,
            }
            with control_session_factory()() as session:
                assert session.scalar(select(func.count()).select_from(Run)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("use_cursor", [False, True], ids=["offset", "cursor"])
async def test_standards_client_pages_agents_with_long_goals(accounts, use_cursor):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory, utcnow
    from app.models import Agent
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    owner, alice, bob = accounts
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    alice_grant = issue(alice, profile="custom", capabilities=["agents"])
    bob_grant = issue(bob, profile="custom", capabilities=["agents"])
    alice_id = alice_grant["credential"]["owner_id"]
    bob_id = bob_grant["credential"]["owner_id"]
    goal = "🔎" * 16_000
    with control_session_factory()() as session:
        visible = [Agent(owner_id=alice_id, name="Review local notes", goal=goal) for _ in range(20)]
        last = Agent(owner_id=alice_id, name="Summarize local notes", goal=goal)
        session.add_all(
            [
                *visible,
                last,
                Agent(owner_id=alice_id, name="Archived fixture", goal=goal, deleted_at=utcnow()),
                Agent(owner_id=bob_id, name="Other account fixture", goal=goal),
            ]
        )
        session.flush()
        expected = sorted(item.id for item in visible) + [last.id]
        session.commit()

    url = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {alice_grant['token']}"},
        ) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        paging = {"limit": 25 if use_cursor else 12}
        collected = []
        first_cursor = None
        for _ in expected:
            reply = await sdk.call_tool("list_agents", paging)
            assert not reply.is_error
            page = reply.structured_content
            text_page = json.loads(reply.content[0].text)
            assert "agents" in page, "An oversize result lost the agent definitions"
            assert "agents" in text_page, "A compact response lost the agent definitions from its text"
            assert text_page == page
            assert page["agents"]
            assert all(entry["goal"] == goal for entry in page["agents"])
            collected.extend(entry["id"] for entry in page["agents"])
            cursor, offset = page.get("next_after"), page["next_offset"]
            if len(collected) == len(expected):
                assert cursor is None and offset is None
                break
            assert cursor is not None
            if first_cursor is None:
                first_cursor = cursor
                assert cursor == {"after_name": "Review local notes", "after_id": collected[-1]}
            if use_cursor:
                paging.update(cursor)
            else:
                assert offset == len(collected)
                paging["offset"] = offset
        assert collected == expected
        for invalid in ({"after_name": first_cursor["after_name"]}, {**first_cursor, "offset": 1}):
            denied = await sdk.call_tool("list_agents", invalid)
            assert denied.is_error and denied.structured_content["status_code"] == 422
        agent = await sdk.call_tool("get_agent_status", {"agent_id": expected[0]})
        assert agent.structured_content["agent"]["goal"] == goal


@pytest.mark.asyncio
async def test_standards_client_keeps_saved_agent_credentials_out_of_views_and_cursors(accounts):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["agents"])
    synthetic_token = "ais_mcp_" + "a" * 43

    def create(browser, name, goal="Summarize fixture notes"):
        return browser.post("/api/agents", json={"name": name, "goal": goal}).raise_for_status().json()["id"]

    first_id = create(alice, f"A fixture {synthetic_token}", f"Summarize fixture {synthetic_token}")
    next_id = create(alice, "Z fixture")
    other_id = create(bob, "Other account fixture")
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        first = await sdk.call_tool("list_agents", {"limit": 1})
        status = await sdk.call_tool("get_agent_status", {"agent_id": first_id})
        for result in (first, status):
            assert not result.is_error
            assert not any(synthetic_token in block.text for block in result.content), (
                "View exposed fixture text"
            )
            assert not any(
                synthetic_token in piece for piece in json.JSONEncoder().iterencode(result.structured_content)
            ), "Structured view exposed fixture text"
        [agent] = first.structured_content["agents"]
        assert (agent["name"], agent["goal"]) == ("A fixture [redacted]", "Summarize fixture [redacted]")
        assert status.structured_content["agent"] == agent
        cursor = first.structured_content["next_after"]
        assert cursor == {"after_id": first_id}

        tail = await sdk.call_tool("list_agents", {"limit": 1, **cursor})
        assert not tail.is_error
        assert [row["id"] for row in tail.structured_content["agents"]] == [next_id]
        assert tail.structured_content["next_after"] is None
        denied = await sdk.call_tool("list_agents", {"after_id": other_id})
        assert denied.is_error and denied.structured_content["status_code"] == 409


@pytest.mark.asyncio
async def test_model_catalog_redacts_saved_labels_and_continues_from_their_cursor(monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from app.models import ChatProvider, ModelDefinition, ModelFile
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    marker = "password=synthetic-model-label"
    provider_marker = "sk-" + "0" * 20
    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    clear_settings_cache()
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "video"])
    with control_session_factory()() as session:
        configured = ChatProvider(
            key="fixture",
            name="Synthetic provider",
            kind="openai-compatible",
            location="local",
            default_model=marker,
        )
        other_provider = ChatProvider(
            key=provider_marker,
            name="Synthetic second provider",
            kind="openai-compatible",
            location="local",
            default_model="fixture-private-provider-model",
        )
        file = ModelFile(
            filename="fixture.gguf",
            host_path="/synthetic/fixture.gguf",
            format="gguf",
            category="llm",
            availability="present",
            size_bytes=1024,
        )
        session.add_all([configured, other_provider, file])
        session.flush()
        language = ModelDefinition(
            name=f"Local model {marker}", category="llm", status="registered", file_id=file.id
        )
        first = ModelDefinition(name=f"A {marker}", category="video", status="registered")
        second = ModelDefinition(name="B fixture", category="video", status="registered")
        third = ModelDefinition(name="C fixture", category="video", status="registered")
        hidden = ModelDefinition(
            name="AA scoped avatar", category="video", status="registered", metadata_json={"avatar": {}}
        )
        session.add_all([language, first, second, third, hidden])
        session.flush()
        first_id, second_id, third_id, hidden_id = first.id, second.id, third.id, hidden.id
        language_id = f"llamacpp:{file.id}"
        session.commit()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        query = {"category": "video", "limit": 1}
        head = await sdk.call_tool("list_models", query)
        assert not head.is_error
        page = head.structured_content
        assert page["models"][0]["id"] == first_id and page["models"][0]["name"] == "A [redacted]"
        assert page["next_cursor"] == {"id": first_id, "name": None}
        tail = await sdk.call_tool("list_models", {**query, "cursor": page["next_cursor"]})
        assert not tail.is_error and tail.structured_content["models"][0]["id"] == second_id
        legacy_cursor = tail.structured_content["next_cursor"]
        assert legacy_cursor == {"id": second_id, "name": "B fixture"}
        last = await sdk.call_tool("list_models", {**query, "cursor": legacy_cursor})
        assert not last.is_error and last.structured_content["models"][0]["id"] == third_id
        assert last.structured_content["next_cursor"] is None
        hidden_cursor = await sdk.call_tool(
            "list_models", {**query, "cursor": {"id": hidden_id, "name": None}}
        )
        assert hidden_cursor.is_error and hidden_cursor.structured_content["status_code"] == 409
        details = await sdk.call_tool("get_model_info", {"model_id": first_id})
        assert not details.is_error and details.structured_content["models"] == page["models"]
        language_page = await sdk.call_tool("list_models", {"category": "llm"})
        assert not language_page.is_error
        [model] = language_page.structured_content["models"]
        assert model["id"] == language_id and model["name"] == "Local model [redacted]"
        language_details = await sdk.call_tool("get_model_info", {"model_id": language_id})
        assert not language_details.is_error and language_details.structured_content["models"] == [model]
        for configured_id in (marker, "fixture-private-provider-model"):
            configured_detail = await sdk.call_tool("get_model_info", {"model_id": configured_id})
            assert configured_detail.is_error and configured_detail.structured_content["status_code"] == 404
        for result in (head, tail, last, hidden_cursor, details, language_page, language_details):
            for label in (marker, provider_marker):
                assert label not in json.dumps(result.structured_content)
                assert all(label not in block.text for block in result.content)


@pytest.mark.asyncio
async def test_conversation_catalog_redacts_saved_provider_and_model_labels():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.db import control_session_factory
    from app.models import Conversation
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    provider, model = "token=synthetic-provider-label", "password=synthetic-model-label"
    with control_session_factory()() as session:
        conversation = Conversation(
            title="A saved conversation",
            provider=provider,
            model=model,
            mcp_integration_id=grant["credential"]["id"],
        )
        session.add(conversation)
        session.flush()
        conversation_id = conversation.id
        session.commit()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        listed = await sdk.call_tool("list_conversations", {})
        detail = await sdk.call_tool("get_conversation", {"conversation_id": conversation_id})
        assert not listed.is_error and not detail.is_error
        [thread] = listed.structured_content["conversations"]
        assert thread == detail.structured_content["conversation"]
        assert thread["id"] == conversation_id and thread["title"] == "A saved conversation"
        assert (thread["provider"], thread["model"]) == ("[redacted]", "[redacted]")
        for result in (listed, detail):
            for label in (provider, model):
                assert label not in json.dumps(result.structured_content)
                assert all(label not in block.text for block in result.content)
    with control_session_factory()() as session:
        saved = session.get(Conversation, conversation_id)
        assert (saved.provider, saved.model) == (provider, model)


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["video", "llm"])
async def test_standards_client_pages_large_model_registries(monkeypatch, category):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    import httpx2
    from app.config import clear_settings_cache
    from app.db import control_session_factory
    from app.models import ChatProvider, ModelDefinition, ModelFile, Run, RuntimeInstance
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    clear_settings_cache()
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(
        client, profile="custom", capabilities=["text", "video"] if category == "llm" else ["video"]
    )
    with control_session_factory()() as session:
        if category == "video":
            hidden = [
                ModelDefinition(
                    name=f"A scoped avatar {index:03}",
                    category="video",
                    status="registered",
                    metadata_json={"avatar": {"binding": {}}},
                )
                for index in range(20)
            ]
            visible = [
                ModelDefinition(name=f"B visible video {index:03}", category="video", status="registered")
                for index in range(503)
            ]
            session.add_all(hidden + visible)
            session.flush()
            expected = [item.id for item in visible]
            denied_id = hidden[0].id
        else:
            local = [
                ChatProvider(
                    key=f"fixture-local-{index:03}",
                    name=f"Fixture provider {index:03}",
                    kind="openai-compatible",
                    location="local",
                    endpoint="http://127.0.0.1:18778/v1",
                    default_model=f"fixture-model-{index:03}",
                    enabled=True,
                )
                for index in range(103)
            ]
            local[1].default_model = local[0].default_model
            local[-1].default_model = "9D1305DA-CFA0-4C54-AA34-12B14BBD2730"
            external = ChatProvider(
                key="fixture-external",
                name="Fixture external",
                kind="openai-compatible",
                location="external",
                endpoint="https://fixture.invalid/v1",
                default_model="fixture-private",
                enabled=True,
            )
            files = [
                ModelFile(
                    filename=f"model-{index:03}.gguf",
                    host_path=f"/synthetic/model-{index:03}.gguf",
                    format="gguf",
                    category="llm",
                    availability="present",
                    size_bytes=1024,
                )
                for index in range(203)
            ]
            session.add_all([*local, external, *files])
            session.flush()
            expected = [item.default_model for item in local] + [f"llamacpp:{item.id}" for item in files]
            denied_id = external.default_model
            boundary = ModelDefinition(name="Fixture media entry", category="video", status="registered")
            session.add_all(
                [
                    boundary,
                    ModelDefinition(
                        name="Fixture running model",
                        category="llm",
                        status="registered",
                        file_id=files[-1].id,
                    ),
                    RuntimeInstance(
                        runtime_key="llama.cpp",
                        name="Fixture running model",
                        ownership="managed",
                        status="ready",
                        metadata_json={"model_file_id": files[-1].id, "model_definition_id": None},
                    ),
                ]
            )
            session.flush()
            boundary_id = boundary.id
        session.commit()

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as sdk,
    ):
        await sdk.initialize()
        found, offset = [], 0
        while offset is not None:
            response = await sdk.call_tool(
                "list_models", {"category": category, "limit": 100, "offset": offset}
            )
            assert not response.is_error
            page = response.structured_content
            found.extend(item["id"] for item in page["models"])
            next_offset = page["next_offset"]
            assert next_offset is None or next_offset == offset + 100
            offset = next_offset
        targets = [expected[102], *expected[-4:]] if category == "llm" else expected[-4:]
        probes = [await sdk.call_tool("get_model_info", {"model_id": value}) for value in targets]
        denied = await sdk.call_tool("get_model_info", {"model_id": denied_id})
        assert denied.is_error and denied.structured_content["status_code"] == 404
        assert len(found) == len(expected)
        assert found == expected
        assert all(not response.is_error for response in probes)
        assert [response.structured_content["models"][0]["id"] for response in probes] == targets
        assert all("/synthetic/" not in str(response.structured_content) for response in probes)
        prefix = "llamacpp:" if category == "llm" else ""
        discovered_uuid = UUID(expected[-1].removeprefix(prefix))
        for spelling in (str(discovered_uuid).upper(), discovered_uuid.hex, discovered_uuid.urn):
            equivalent = await sdk.call_tool("get_model_info", {"model_id": prefix + spelling})
            assert not equivalent.is_error and equivalent.structured_content == probes[-1].structured_content
        if category == "video":
            hidden = await sdk.call_tool("get_model_info", {"model_id": UUID(denied_id).urn})
            assert hidden.is_error and hidden.structured_content == denied.structured_content
        if category == "llm":
            assert probes[-1].structured_content["models"][0]["availability"] == "ready"
            boundary_page = await sdk.call_tool("list_models", {"offset": len(expected) - 1, "limit": 2})
            assert not boundary_page.is_error
            assert [item["id"] for item in boundary_page.structured_content["models"]] == [
                expected[-1],
                boundary_id,
            ]
            assert boundary_page.structured_content["next_offset"] is None
            first = (await sdk.call_tool("list_models", {"category": "llm", "limit": 1})).structured_content
            second = (
                await sdk.call_tool(
                    "list_models", {"category": "llm", "limit": 1, "cursor": first["next_cursor"]}
                )
            ).structured_content
            third = (
                await sdk.call_tool(
                    "list_models", {"category": "llm", "limit": 1, "cursor": second["next_cursor"]}
                )
            ).structured_content
            assert first["models"][0]["id"] == second["models"][0]["id"]
            assert [page["models"][0]["provider"] for page in (first, second, third)] == [
                f"fixture-local-{index:03}" for index in range(3)
            ]
            assert second["next_offset"] is None

            last_text = (
                await sdk.call_tool("list_models", {"offset": len(expected) - 1, "limit": 1})
            ).structured_content
            first_media = await sdk.call_tool("list_models", {"cursor": last_text["next_cursor"]})
            assert [item["id"] for item in first_media.structured_content["models"]] == [boundary_id]
            assert first_media.structured_content["next_cursor"] is None
            for arguments, status in (
                ({"cursor": first["next_cursor"], "offset": 1}, 422),
                ({"cursor": {"id": "fixture-private", "provider": "fixture-external"}}, 409),
                ({"cursor": {"id": "invalid", "name": "Invalid model UUID"}}, 422),
            ):
                rejected = await sdk.call_tool("list_models", arguments)
                assert rejected.is_error and rejected.structured_content["status_code"] == status
            ambiguous = await sdk.call_tool(
                "chat", {"message": "Hello", "preferences": {"model": first["models"][0]["id"]}}
            )
            assert ambiguous.is_error and ambiguous.structured_content["status_code"] == 409
            selected = probes[0].structured_content["models"][0]
            accepted = await sdk.call_tool(
                "chat", {"message": "Use the discovered provider", "preferences": {"model": selected["id"]}}
            )
            assert not accepted.is_error and accepted.structured_content["status"] == "queued"
            [run_id] = accepted.structured_content["run_ids"]
            with control_session_factory()() as session:
                run = session.get(Run, run_id)
                assert run.parameters["controller_provider"]["provider"] == selected["provider"]
                assert run.parameters["controller_request"]["model"] == selected["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_cursor", [False, True], ids=["offset", "cursor-with-new-message"])
async def test_standards_client_pages_large_multilingual_conversation_history(use_cursor):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta
    from uuid import UUID

    import httpx2
    from app.db import utcnow
    from app.mcp_operations import integration_session
    from app.models import Conversation, Message
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    fixture_text = "Łódź 🌐 日本語\n" * 350
    expected = [f"{index:02d} {fixture_text}" for index in range(100)]
    now = utcnow() - timedelta(minutes=5)
    with integration_session(app, grant["token"], write=True) as (session, _, identity):
        conversation = Conversation(title="Fixture history", model="fixture", mcp_integration_id=identity.id)
        session.add(conversation)
        session.flush()
        conversation_id = conversation.id
        session.add_all(
            Message(
                id=str(UUID(int=index + 1)),
                conversation_id=conversation_id,
                content=content,
                role="user" if index % 2 == 0 else "assistant",
                created_at=now + timedelta(seconds=index // 2),
            )
            for index, content in enumerate(expected)
        )

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        paging = {"limit": 17} if use_cursor else {"limit": 100, "offset": 0}
        found = []
        for index in range(len(expected)):
            response = await sdk.call_tool("get_conversation", {"conversation_id": conversation_id, **paging})
            assert response.is_error is False
            page = response.structured_content
            assert page["conversation"]["id"] == conversation_id and page["messages"]
            found = [row["message"] for row in page["messages"]] + found
            if use_cursor:
                if index == 0:
                    appended = await sdk.call_tool(
                        "chat", {"conversation_id": conversation_id, "message": "A newly added turn"}
                    )
                    assert not appended.is_error and appended.structured_content["status"] == "queued"
                    shifted = await sdk.call_tool(
                        "get_conversation",
                        {
                            "conversation_id": conversation_id,
                            "limit": 17,
                            "offset": len(page["messages"]),
                        },
                    )
                    assert shifted.structured_content["messages"][-1] == page["messages"][0]
                    # The page boundary splits a pair of messages with the same timestamp.
                    assert page["next_before"]["before_id"] == str(UUID(int=84))
                cursor = page["next_before"]
                if cursor is None:
                    break
                paging.update(cursor)
            else:
                if page["next_offset"] is None:
                    break
                assert page["next_offset"] == paging["offset"] + len(page["messages"])
                paging["offset"] = page["next_offset"]
        assert index > 0
        assert found == expected
        if use_cursor:
            for invalid_cursor in ({"before": paging["before"]}, {**paging, "offset": 1}):
                response = await sdk.call_tool(
                    "get_conversation", {"conversation_id": conversation_id, **invalid_cursor}
                )
                assert response.is_error and response.structured_content["status_code"] == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "items_key"),
    [
        ("list_conversations", "conversations"),
        ("get_conversation", "messages"),
        ("list_artifacts", "artifacts"),
        ("list_agents", "agents"),
        ("list_models", "models"),
    ],
)
async def test_mcp_switches_to_a_cursor_at_the_offset_limit(tool_name, items_key):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from uuid import UUID

    import httpx2
    from app.db import control_session_factory, reset_engine, utcnow
    from app.models import Agent, Artifact, Conversation, Message, ModelDefinition
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import insert

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "artifacts", "agents", "video"])
    integration_id = grant["credential"]["id"]
    last_offset = 50_000
    total = last_offset + 3
    stamp = utcnow()
    query = {"limit": 2}

    def identifier(index):
        return str(UUID(int=index))

    with control_session_factory()() as session:
        if items_key == "messages":
            conversation = Conversation(title="Long fixture history", mcp_integration_id=integration_id)
            session.add(conversation)
            session.flush()
            query["conversation_id"] = conversation.id
            table = Message
            fields = {"conversation_id": conversation.id, "role": "user", "content": "Fixture turn"}
        elif items_key == "conversations":
            table = Conversation
            fields = {
                "title": "Fixture conversation",
                "updated_at": stamp,
                "mcp_integration_id": integration_id,
            }
        elif items_key == "agents":
            table = Agent
            fields = {"name": "Fixture agent", "goal": "Review local notes"}
        elif items_key == "models":
            table = ModelDefinition
            fields = {"name": "Fixture model", "category": "video", "status": "registered"}
            query["category"] = "video"
        else:
            table = Artifact
            fields = {
                "artifact_type": "text",
                "mime_type": "text/plain",
                "relative_path": "artifacts/fixture",
            }

        for start in range(1, total + 1, 1000):
            session.execute(
                insert(table),
                [
                    {**fields, "id": identifier(index), "created_at": stamp}
                    for index in range(start, min(total + 1, start + 1000))
                ],
            )
        session.commit()

    @asynccontextmanager
    async def connect():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {grant['token']}"},
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=8) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with connect() as sdk:
        previous = await sdk.call_tool(tool_name, {**query, "offset": last_offset - 2})
        assert not previous.is_error and previous.structured_content["next_offset"] == last_offset
        boundary = await sdk.call_tool(
            tool_name, {**query, "offset": previous.structured_content["next_offset"]}
        )
        assert not boundary.is_error
        page = boundary.structured_content
        visible = [row["id"] for row in page[items_key]]
        assert visible == [
            identifier(index) for index in ((2, 3) if items_key == "messages" else (50_001, 50_002))
        ]
        assert page["next_offset"] is None
        cursor_key, id_key = {
            "agents": ("next_after", "after_id"),
            "models": ("next_cursor", "id"),
        }.get(items_key, ("next_before", "before_id"))
        cursor = page[cursor_key]
        assert cursor[id_key] == visible[0 if items_key == "messages" else -1]

    if items_key == "models":
        with control_session_factory()() as session:
            session.get(ModelDefinition, cursor["id"]).status = "removed"
            session.commit()
    reset_engine()
    async with connect() as sdk:
        continuation = {"cursor": cursor} if items_key == "models" else cursor
        tail = await sdk.call_tool(tool_name, {**query, **continuation})
        assert not tail.is_error
        page = tail.structured_content
        [last] = page[items_key]
        assert last["id"] == identifier(1 if items_key == "messages" else total)
        assert page[cursor_key] is None and page["next_offset"] is None
        if items_key == "models":
            detail = await sdk.call_tool("get_model_info", {"model_id": last["id"]})
            assert not detail.is_error
            assert detail.structured_content["models"] == [last]


@pytest.mark.asyncio
async def test_standards_client_browses_and_recovers_archived_conversations():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta

    import httpx2
    from app.db import control_session_factory, utcnow
    from app.mcp_operations import integration_session
    from app.models import Conversation, McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    older_time = utcnow() - timedelta(minutes=5)
    with integration_session(app, grant["token"], write=True) as (session, _, identity):
        older_threads = [
            Conversation(
                title=f"Older thread {index}",
                model="fixture",
                updated_at=older_time,
                mcp_integration_id=identity.id,
            )
            for index in range(3)
        ]
        session.add_all(older_threads)
        session.flush()
        older_ids = sorted(row.id for row in older_threads)

    def archive(conversation_id, archived=True):
        url = f"/api/chat/conversations/{conversation_id}"
        current = client.get(url).raise_for_status().json()
        return (
            client.put(
                f"{url}/archive",
                json={"archived": archived, "expected_settings_version": current["settings_version"]},
            )
            .raise_for_status()
            .json()
        )

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        original = {
            "message": "A saved question",
            "preferences": {"model": "fixture"},
            "idempotency_key": "original-turn",
        }
        accepted = (await sdk.call_tool("chat", original)).structured_content
        conversation_id, operation_id = accepted["conversation_id"], accepted["operation_id"]
        canceled = (await sdk.call_tool("cancel", {"operation_id": operation_id})).structured_content
        assert canceled["terminal"] and canceled["status"] == "canceled"

        query = {"archived": False, "limit": 2}
        first = await sdk.call_tool("list_conversations", query)
        assert not first.is_error, first.structured_content
        first_page = first.structured_content
        assert [row["id"] for row in first_page["conversations"]] == [conversation_id, older_ids[0]]
        cursor = first_page["next_before"]
        assert cursor == {"before": older_time.isoformat(), "before_id": older_ids[0]}
        assert first_page["next_offset"] == 2
        for archived_id in (conversation_id, older_ids[0]):
            assert archive(archived_id)["archived_at"]

        shifted = await sdk.call_tool("list_conversations", {**query, "offset": first_page["next_offset"]})
        assert shifted.structured_content["conversations"] == []
        continued = await sdk.call_tool("list_conversations", {**query, **cursor})
        assert not continued.is_error, continued.structured_content
        page = continued.structured_content
        assert [row["id"] for row in page["conversations"]] == older_ids[1:]
        assert page["next_offset"] is None and page["next_before"] is None
        for invalid in ({"before": cursor["before"]}, {**cursor, "offset": 1}):
            rejected_page = await sdk.call_tool("list_conversations", {**query, **invalid})
            assert rejected_page.is_error and rejected_page.structured_content["status_code"] == 422
        archived = (await sdk.call_tool("list_conversations", {"archived": True})).structured_content
        assert {row["id"] for row in archived["conversations"]} == {conversation_id, older_ids[0]}
        all_threads = (await sdk.call_tool("list_conversations", {})).structured_content
        assert {row["id"] for row in all_threads["conversations"]} == {conversation_id, *older_ids}

        history = (
            await sdk.call_tool("get_conversation", {"conversation_id": conversation_id})
        ).structured_content
        assert history["conversation"]["archived_at"]
        [saved] = history["messages"]
        assert saved["message"] == original["message"] and saved["operation_id"] == operation_id
        replay = await sdk.call_tool("chat", original)
        assert replay.structured_content == canceled
        follow_up = {
            **original,
            "conversation_id": conversation_id,
            "message": "Continue the saved thread",
            "idempotency_key": "follow-up-turn",
        }
        rejected = await sdk.call_tool("chat", follow_up)
        assert rejected.is_error and rejected.structured_content["status_code"] == 409
        assert "Restore" in rejected.structured_content["error"]
        assert archive(conversation_id, archived=False)["archived_at"] is None
        accepted_follow_up = await sdk.call_tool("chat", follow_up)
        assert not accepted_follow_up.is_error
        assert accepted_follow_up.structured_content["conversation_id"] == conversation_id
        assert accepted_follow_up.structured_content["operation_id"] != operation_id
    with control_session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(McpOperation)) == 2
        assert session.scalar(select(func.count()).select_from(Run)) == 2


@pytest.mark.asyncio
async def test_standards_client_reads_long_conversation_messages_after_reconnecting():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app.db import reset_engine
    from app.mcp_operations import integration_session
    from app.models import Conversation, Message
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text"])
    original = "Ł" * 3996 + "token=synthetic-fixture-value " + "日本語 🌐 " * 1000
    expected = {
        "user": original.replace("token=synthetic-fixture-value", "[redacted]"),
        "assistant": "A saved reply 日本語 🌐 " * 230,
    }
    with integration_session(app, grant["token"], write=True) as (session, _, identity):
        owned, other = [
            Conversation(title=title, model="fixture", mcp_integration_id=identity.id)
            for title in ("Fixture history", "Other conversation")
        ]
        session.add_all([owned, other])
        session.flush()
        history = [
            Message(
                conversation_id=owned.id,
                role="user",
                content="Expanded attachment text",
                metadata_json={"user_text": original},
            ),
            Message(conversation_id=owned.id, role="assistant", content=expected["assistant"]),
        ]
        hidden = Message(
            conversation_id=owned.id,
            role="assistant",
            content="Hidden reply",
            metadata_json={"superseded": True},
        )
        foreign = Message(conversation_id=other.id, role="user", content="Other conversation message")
        session.add_all([*history, hidden, foreign])
        session.flush()
        conversation_id = owned.id
        ids = {item.role: item.id for item in history}
        unavailable_ids = [hidden.id, foreign.id]

    @asynccontextmanager
    async def connect(token):
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    query = {"conversation_id": conversation_id}
    async with connect(grant["token"]) as sdk:
        response = await sdk.call_tool("get_conversation", query)
        assert not response.is_error
        messages = {item["role"]: item for item in response.structured_content["messages"]}
        assert set(messages) == set(expected)
        for role, content in expected.items():
            assert messages[role]["id"] == ids[role]
            assert messages[role]["message"] == content[:4000]
            assert messages[role]["next_character_offset"] == 4000

    reset_engine()
    async with connect(grant["token"]) as sdk:
        for role, content in expected.items():
            text = messages[role]["message"]
            offset = messages[role]["next_character_offset"]
            for start in range(4000, len(content), 4000):
                assert offset == start
                response = await sdk.call_tool(
                    "get_conversation", {**query, "message_id": ids[role], "character_offset": offset}
                )
                assert not response.is_error, response.structured_content
                result = response.structured_content
                assert result["next_before"] is None and result["next_offset"] is None
                [chunk] = result["messages"]
                assert chunk["id"] == ids[role] and chunk["character_offset"] == start
                assert len(chunk["message"]) <= 4000
                text += chunk["message"]
                offset = chunk.get("next_character_offset")
            assert text == content and offset is None
        for message_id in unavailable_ids:
            response = await sdk.call_tool("get_conversation", {**query, "message_id": message_id})
            assert response.is_error and response.structured_content["status_code"] == 404
        for invalid in (
            {"character_offset": 1},
            {"message_id": ids["user"], "offset": 1},
            {"message_id": ids["user"], "character_offset": len(expected["user"]) + 1},
        ):
            response = await sdk.call_tool("get_conversation", {**query, **invalid})
            assert response.is_error and response.structured_content["status_code"] == 422

    other_grant = issue(client, profile="custom", capabilities=["text"])
    async with connect(other_grant["token"]) as sdk:
        response = await sdk.call_tool(
            "get_conversation", {**query, "message_id": ids["user"], "character_offset": 4000}
        )
        assert response.is_error and response.structured_content["status_code"] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["status", "history", "continue"])
async def test_mcp_conversation_recovers_with_missing_saved_message_metadata(model, surface):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app.db import control_session_factory
    from app.models import McpOperation, Message, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "artifacts"])
    endpoint = "http://127.0.0.1:8765/mcp"
    original_user = "A fixture question in saved history."
    original_reply = "A fixture answer with saved provenance."
    backed_text = "A separate fixture note with intact metadata."
    followup = "The new turn completed with the available history."
    model["outcomes"] = [{"kind": "text", "count": 1, "description": "A short answer"}]
    model["decisions"] = [tool("chat.reply", instruction="Reply to the fixture question")]
    model["reply"] = original_reply

    @asynccontextmanager
    async def connected():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=8) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with connected() as sdk:
        accepted = await sdk.call_tool(
            "chat",
            {
                "message": original_user,
                "preferences": {"model": "test-model"},
                "idempotency_key": "history-old",
            },
        )
        assert not accepted.is_error, accepted.structured_content
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        conversation = {"conversation_id": accepted.structured_content["conversation_id"]}
        await asyncio.to_thread(drain)
        finished = await sdk.call_tool("get_status", operation)
        assert finished.structured_content["assistant_message"] == original_reply
        history = await sdk.call_tool("get_conversation", conversation)
        old_ids = {
            entry["role"]: entry["id"]
            for entry in history.structured_content["messages"]
            if entry["message"] in {original_user, original_reply}
        }
        assert set(old_ids) == {"user", "assistant"}

    with control_session_factory()() as session:
        session.get(Message, old_ids["user"]).metadata_json = ["older record"]
        session.get(Message, old_ids["assistant"]).metadata_json = None
        healthy = Message(role="user", content=backed_text, **conversation)
        session.add(healthy)
        session.flush()
        healthy_id = healthy.id
        session.commit()

    async with connected() as sdk:
        if surface == "status":
            for name in ("get_status", "wait_for_result"):
                result = await sdk.call_tool(name, operation)
                assert not result.is_error, result.structured_content
                status = result.structured_content
                assert status["terminal"] and status["status"] == "succeeded"
                assert status["assistant_message"] is None and status["assistant_message_source_unavailable"]
                assert original_reply not in result.model_dump_json()
        elif surface == "history":
            result = await sdk.call_tool("get_conversation", conversation)
            assert not result.is_error, result.structured_content
            history = {entry["id"]: entry for entry in result.structured_content["messages"]}
            assert history[healthy_id]["message"] == backed_text
            for message_id in old_ids.values():
                entry = history[message_id]
                assert entry["message"] == "" and entry["source_unavailable"]
                single = await sdk.call_tool(
                    "get_conversation", {**conversation, "message_id": message_id, "character_offset": 4}
                )
                assert not single.is_error, single.structured_content
                [page] = single.structured_content["messages"]
                assert page["id"] == message_id and page["character_offset"] == 4
                assert page["source_unavailable"] and page["message"] == ""
                assert "next_character_offset" not in page
        else:
            model["decisions"] = [tool("chat.reply", instruction="Answer the continuing fixture question")]
            model["reply"] = followup
            model["calls"].clear()
            model["intent_calls"].clear()
            request = {
                **conversation,
                "message": "Continue with the available history.",
                "idempotency_key": "history-new",
            }
            next_turn = await sdk.call_tool("chat", request)
            assert not next_turn.is_error, next_turn.structured_content
            accepted = next_turn.structured_content
            assert (
                accepted["conversation_id"] == conversation["conversation_id"]
                and accepted["status"] == "queued"
            )
            [run_id] = accepted["run_ids"]
            with control_session_factory()() as session:
                context = json.dumps(
                    session.get(Run, run_id).parameters["planner_context"], ensure_ascii=False
                )
                assert (
                    backed_text in context and original_user not in context and original_reply not in context
                )
            await asyncio.to_thread(drain)
            for call in (*model["calls"], *model["intent_calls"]):
                supplied = json.dumps(call["messages"], ensure_ascii=False)
                assert original_user not in supplied and original_reply not in supplied
            repeated = await sdk.call_tool("chat", request)
            assert not repeated.is_error, repeated.structured_content
            assert repeated.structured_content["operation_id"] == accepted["operation_id"]
            assert repeated.structured_content["assistant_message"] == followup
            with control_session_factory()() as session:
                assert set(session.scalars(select(McpOperation.id))) == {
                    operation["operation_id"],
                    accepted["operation_id"],
                }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provenance", "scope"), [("transcript_sources", "audio"), ("agent_result_sources", "agents")]
)
@pytest.mark.parametrize("granted", [True, False], ids=["withdrawn-after-reading", "missing-grant"])
async def test_saved_mcp_replies_respect_recorded_source_access(
    accounts, tmp_path, provenance, scope, granted, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol, mcp_results
    from app.artifacts import register_file
    from app.db import reset_engine
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.models import Message, Run
    from app.runs import create_run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    owner, member, _ = accounts
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    scopes = ["text", "artifacts", "research", "images", *([scope] if granted else [])]
    grant = issue(member, profile="custom", capabilities=scopes)
    phrase = "A synthetic saved quotation from the earlier fixture. "
    quotation = phrase * 100
    monkeypatch.setattr(mcp_results, "MAX_INLINE_TEXT_CHARS", 4_000)
    original = tmp_path / "prior-result.txt"
    original.write_text(quotation)
    delivered = tmp_path / "delivered.png"
    delivered.write_bytes(png())
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        source = register_file(
            session,
            source=original,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=original.name,
            run_id=None,
        )
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Read this fixture history", preferences={"model": "fixture"}),
        )
        source_id, operation_id, conversation_id = source.id, operation.id, operation.conversation_id
        reference = {"id": source_id, "sha256": source.sha256}
        snapshot = {"available": True, "artifact_id": source_id, "sha256": source.sha256}
        if provenance == "agent_result_sources":
            snapshot["artifacts"] = [reference]
        metadata = {provenance: [snapshot], "partial": False}
        root = session.get(Run, operation.run_id)
        root.status = "succeeded"
        step = create_run(
            session,
            root.task,
            run_type="tool",
            capability="assistant.tool",
            executor_type="assistant_web",
            parent_run_id=root.id,
        )
        step.status = "succeeded"
        root.metadata_json = {
            **root.metadata_json,
            "controller_steps": [
                {"index": 0, "tool": "web.image_import", "reason": "Fixture", "run_id": step.id}
            ],
        }
        artifact_id = register_file(
            session,
            source=delivered,
            artifact_type="image",
            mime_type="image/png",
            original_filename=delivered.name,
            run_id=step.id,
        ).id
        response = session.scalar(
            select(Message).where(Message.run_id == operation.run_id, Message.role == "assistant")
        )
        response.content = quotation
        response.metadata_json = {**response.metadata_json, **metadata}
        browser_reply = Message(
            conversation_id=conversation_id, role="assistant", content=quotation, metadata_json=metadata
        )
        session.add(browser_reply)
        session.flush()
        reply_ids = {browser_reply.id, response.id}

    endpoint = "http://127.0.0.1:8765/mcp"

    @asynccontextmanager
    async def connect():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            yield sdk, http

    async def check_replies(sdk, available):
        history = await sdk.call_tool("get_conversation", {"conversation_id": conversation_id})
        assert not history.is_error
        rows = history.structured_content["messages"]
        assert any(row["message"] == "Read this fixture history" for row in rows)
        assert {row["id"] for row in rows if row["role"] == "assistant"} == reply_ids
        for row in rows:
            if row["id"] not in reply_ids:
                continue
            single = await sdk.call_tool(
                "get_conversation", {"conversation_id": conversation_id, "message_id": row["id"]}
            )
            assert not single.is_error
            [chunk] = single.structured_content["messages"]
            if available:
                assert row["message"] == chunk["message"] == quotation[:4_000]
            else:
                assert row["source_unavailable"] and chunk["source_unavailable"]
                assert not row["message"] and not chunk["message"]
        result = await sdk.call_tool("get_status", {"operation_id": operation_id})
        assert not result.is_error and result.structured_content["status"] == "succeeded"
        assert result.structured_content["assistant_message"] == (quotation[:4_000] if available else None)
        assert (phrase in history.model_dump_json()) is available
        assert (phrase in result.model_dump_json()) is available
        return rows, result.structured_content

    async with connect() as (sdk, _):
        rows, initial = await check_replies(sdk, granted)
        if not granted:
            assert initial["assistant_message_source_unavailable"] is True
    if granted:
        path = f"/api/artifacts/{source_id}"
        record = member.get(path).raise_for_status().json()
        trashed = (
            member.request("DELETE", path, json={"expected_updated_at": record["library_updated_at"]})
            .raise_for_status()
            .json()
        )
        reset_engine()
        async with connect() as (sdk, http):
            query = {
                "operation_id": operation_id,
                "assistant_message_offset": initial["next_assistant_message_offset"],
            }
            for tool in ("get_status", "wait_for_result"):
                continued = await sdk.call_tool(
                    tool, {**query, **({"wait_seconds": 0} if tool == "wait_for_result" else {})}
                )
                assert not continued.is_error, continued.structured_content
                status = continued.structured_content
                assert status["status"] == "succeeded" and status["terminal"]
                assert status["assistant_message_source_unavailable"] is True
                assert status["assistant_message"] is None and "next_assistant_message_offset" not in status
                assert status["assistant_message_offset"] == query["assistant_message_offset"]
                [file] = status["artifacts"]
                assert file["id"] == artifact_id
                assert (
                    await http.get(file["download_url"])
                ).raise_for_status().content == delivered.read_bytes()
            full_size = len(continued.model_dump_json(by_alias=True, exclude_unset=True).encode())
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                compact = await sdk.call_tool("get_status", query)
                assert mcp_protocol.fits_event(compact)
                text = json.loads(compact.content[0].text)
                assert text["assistant_message_source_unavailable"] is True
                assert text["artifact_ids"] == [artifact_id]
            for row in rows:
                if row["id"] not in reply_ids:
                    continue
                continued = await sdk.call_tool(
                    "get_conversation",
                    {
                        "conversation_id": conversation_id,
                        "message_id": row["id"],
                        "character_offset": row["next_character_offset"],
                    },
                )
                assert not continued.is_error, continued.structured_content
                [chunk] = continued.structured_content["messages"]
                assert chunk["id"] == row["id"] and chunk["character_offset"] == row["next_character_offset"]
                assert (
                    chunk["message"] == ""
                    and chunk["source_unavailable"]
                    and "next_character_offset" not in chunk
                )
            await check_replies(sdk, False)
            member.post(
                path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
            restored = await sdk.call_tool("get_status", query)
            assert (
                not restored.is_error
                and restored.structured_content["assistant_message"] == quotation[4_000:]
            )
            assert "assistant_message_source_unavailable" not in restored.structured_content
    browser_history = member.get(f"/api/chat/conversations/{conversation_id}").raise_for_status().json()
    assert [row["content"] for row in browser_history["messages"] if row["id"] in reply_ids] == [
        quotation
    ] * 2


def test_compact_approval_receipt_bounds_the_run_list(monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import UUID

    from app import mcp_protocol

    run_ids = [str(UUID(int=index)) for index in range(1, 41)]
    denied_ids = [str(UUID(int=index)) for index in range(41, 81)]
    pending_approvals = [
        {"run_id": run_id, "action": "agent.execute", "capability": "agent.execute"} for run_id in run_ids
    ]
    source = {
        "operation_id": str(UUID(int=99)),
        "status": "waiting_for_approval",
        "terminal": False,
        "next_action": {"action": "review_approval_in_ai_station", "run_ids": run_ids},
        "approval_run_ids": run_ids,
        "pending_approvals": pending_approvals,
        "denied_approval_run_ids": denied_ids,
        "assistant_message": "More details about the fixture. " * 500,
    }
    monkeypatch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8 * 1024)
    result = mcp_protocol.tool_result(source)
    assert mcp_protocol.fits_event(result)
    assert result.structured_content["details_truncated"]
    receipt = json.loads(result.content[0].text)
    next_action = receipt["next_action"]
    assert next_action["run_ids"] == run_ids[:8] and next_action["run_ids_truncated"] is True
    assert result.structured_content["next_action"] == next_action
    assert result.structured_content["approval_run_ids"] == run_ids
    assert receipt["pending_approvals"] == pending_approvals[:4]
    assert receipt["pending_approvals_truncated"] is True
    pending = result.structured_content["pending_approvals"]
    assert pending == (
        pending_approvals[:4]
        if result.structured_content["pending_approvals_truncated"]
        else pending_approvals
    )
    assert receipt["denied_approval_run_ids"] == denied_ids[:8]
    assert receipt["denied_approval_run_ids_truncated"] is True
    assert result.structured_content["denied_approval_run_ids"] == denied_ids[:8]
    assert result.structured_content["denied_approval_run_ids_truncated"] is True
    assert source["next_action"] == {"action": "review_approval_in_ai_station", "run_ids": run_ids}
    assert source["denied_approval_run_ids"] == denied_ids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "named_account", "gated_report"),
    [
        ("granted", False, False),
        ("denied", False, False),
        ("stopped", False, False),
        ("denied", True, False),
        ("granted", False, True),
    ],
    ids=["granted", "denied", "stopped", "named-account-denial", "gated-report"],
)
async def test_standards_client_resumes_from_a_compact_approval_receipt(
    monkeypatch, caplog, request, resolution, named_account, gated_report
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app import mcp_protocol
    from app.db import reset_engine
    from app.local_provider import LocalChatProvider
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def complete(self, **kwargs):
        yield "The approved fixture report."

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    monkeypatch.setattr(LocalChatProvider, "stream", complete)
    if named_account:
        administrator, operator, other_account = request.getfixturevalue("accounts")
    else:
        administrator = operator = browser()
        operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
        other_account = None
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator, profile="extended")
    agent = (
        operator.post(
            "/api/agents",
            json={
                "name": "Review fixture",
                "goal": "Write a report",
                "model": "fixture-local",
                "enabled": True,
                **({"workflow_mode": "gated"} if gated_report else {}),
            },
        )
        .raise_for_status()
        .json()
    )
    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {"Authorization": f"Bearer {grant['token']}"}

    @asynccontextmanager
    async def connected():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with connected() as sdk:
        accepted = await sdk.call_tool(
            "run_agent", {"agent_id": agent["id"], "expected_updated_at": agent["updated_at"]}
        )
        assert not accepted.is_error, accepted.structured_content
        full = accepted.structured_content
        assert full["status"] == "waiting_for_approval" and not full["terminal"]
        assert "denied_approval_run_ids" not in full
        operation = {"operation_id": full["operation_id"]}
        full_size = len(accepted.model_dump_json(by_alias=True, exclude_unset=True).encode())
        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
            waited = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 10})
            assert mcp_protocol.fits_event(waited)
        text = json.loads(waited.content[0].text)
        assert text["status"] == "waiting_for_approval" and text["operation_id"] == operation["operation_id"]
        assert text["next_action"] == full["next_action"]
        assert text["next_action"]["action"] == "review_approval_in_ai_station"
        [run_id] = text["next_action"]["run_ids"]
        approvals = [{"run_id": run_id, "action": "agent.execute", "capability": "agent.workflow"}]
        assert full["pending_approvals"] == approvals
        assert text["pending_approvals"] == approvals
        assert waited.structured_content["pending_approvals"] == approvals
        unavailable = await sdk.call_tool("approve", {"run_id": run_id})
        assert unavailable.is_error and unavailable.structured_content["status_code"] == 403

        if resolution == "stopped":
            stopped = await sdk.call_tool("cancel", operation)
            assert stopped.structured_content["status"] == "canceled"

    if resolution != "stopped":
        approval_path = f"/api/runs/{run_id}/approval"
        decision = {"resolution": resolution}
        assert browser().post(approval_path, json=decision, headers=headers).status_code == 401
        if other_account is not None:
            assert other_account.post(approval_path, json=decision).status_code == 404
        operator.post(approval_path, json=decision).raise_for_status()
    reset_engine()
    async with connected() as sdk:
        poll = await sdk.call_tool("get_status", operation)
        refreshed = poll.structured_content
        assert refreshed["operation_id"] == operation["operation_id"] and run_id in refreshed["run_ids"]
        assert refreshed["approval_run_ids"] == []
        assert "pending_approvals" not in refreshed
        if resolution in {"denied", "stopped"}:
            assert refreshed["terminal"] and refreshed["status"] == "canceled"
            assert refreshed["run_ids"] == [run_id] and refreshed["artifacts"] == []
            assert refreshed["error"] is None
            if resolution == "denied":
                assert refreshed["denied_approval_run_ids"] == [run_id]
                full_size = len(poll.model_dump_json(by_alias=True, exclude_unset=True).encode())
                with monkeypatch.context() as patch:
                    patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                    compact = await sdk.call_tool("get_status", operation)
                    assert mcp_protocol.fits_event(compact)
                receipt = json.loads(compact.content[0].text)
                assert receipt["status"] == "canceled" and receipt["denied_approval_run_ids"] == [run_id]
            else:
                assert "denied_approval_run_ids" not in refreshed
        else:
            assert "denied_approval_run_ids" not in refreshed
            assert not refreshed["terminal"] and refreshed["status"] == "queued"
            await asyncio.to_thread(drain)
            if gated_report:
                waiting = (
                    await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 1})
                ).structured_content
                assert waiting["status"] == "waiting_for_approval" and waiting["run_status"] == "succeeded"
                assert not waiting["terminal"] and waiting["artifacts"] == []
                [child_id] = waiting["next_action"]["run_ids"]
                assert child_id != run_id and waiting["approval_run_ids"] == [child_id]
                assert waiting["pending_approvals"] == [
                    {"run_id": child_id, "action": "agent.execute", "capability": "agent.execute"}
                ]
                detail = operator.get(f"/api/runs/{child_id}").raise_for_status().json()
                assert detail["approval"]["payload"]["parent_run_id"] == run_id
                operator.post(
                    f"/api/runs/{child_id}/approval", json={"resolution": "granted"}
                ).raise_for_status()
                await asyncio.to_thread(drain)
            finished = (await sdk.call_tool("get_status", operation)).structured_content
            assert finished["terminal"] and finished["status"] == "succeeded", finished["error"]
            assert "pending_approvals" not in finished
            [report] = finished["artifacts"]
            assert report["type"] == "markdown"
    status_events = [
        json.loads(message.removeprefix("mcp_tool_completed "))
        for message in caplog.messages
        if message.startswith("mcp_tool_completed ")
    ]
    polls = [event for event in status_events if event["tool_name"] == "get_status"]
    assert polls
    for event in polls:
        if resolution == "denied":
            assert event["denied_approval_run_ids"] == [run_id]
        else:
            assert "denied_approval_run_ids" not in event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_outcome", "try_stale_grant", "withdraw_after_approval"),
    [
        pytest.param("failed", False, False, id="failed-source"),
        pytest.param("canceled", False, False, id="canceled-source"),
        pytest.param("failed", True, False, id="stale-browser-grant"),
        pytest.param("succeeded", False, False, id="succeeded-source"),
        pytest.param("succeeded", False, True, id="withdrawn-after-approval"),
    ],
)
async def test_gated_report_follows_its_required_document_step(
    accounts,  # noqa: F811
    monkeypatch,
    source_outcome,
    try_stale_grant,
    withdraw_after_approval,
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app.db import control_session_factory, reset_engine
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.models import Approval, McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    inferences = []

    async def report(self, **kwargs):
        inferences.append(kwargs["messages"])
        yield "A synthetic report on the reviewed observations."

    monkeypatch.setattr(LocalChatProvider, "stream", report)
    administrator, member, _ = accounts
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    credential = issue(member, profile="extended")
    document = (
        member.post(
            "/api/documents/uploads",
            files={"file": ("input.txt", b"Ordinary synthetic observations.", "text/plain")},
        )
        .raise_for_status()
        .json()
    )
    agent = (
        member.post(
            "/api/agents",
            json={
                "name": "Reviewed document fixture",
                "goal": "Summarize the observations",
                "model": "fixture-local",
                "enabled": True,
                "workflow_mode": "gated",
                "tools": ["read_documents"],
                "documents": {"artifact_ids": [document["id"]]},
            },
        )
        .raise_for_status()
        .json()
    )
    arguments = {
        "agent_id": agent["id"],
        "expected_updated_at": agent["updated_at"],
        "idempotency_key": "reviewed-document-report",
    }

    @asynccontextmanager
    async def connect(*, modern=False):
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {credential['token']}"},
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            if modern:
                await sdk.discover()
            else:
                await sdk.initialize()
            yield sdk

    def advance_worker():
        with control_session_factory()() as session:
            return tick(session, "mcp-required-document-fixture")

    def trash_document():
        path = f"/api/artifacts/{document['id']}"
        saved = member.get(path).raise_for_status().json()
        member.request(
            "DELETE", path, json={"expected_updated_at": saved["library_updated_at"]}
        ).raise_for_status()

    async with connect() as sdk:
        accepted = await sdk.call_tool("run_agent", arguments)
        assert not accepted.is_error
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        [root_id] = accepted.structured_content["approval_run_ids"]
        member.post(f"/api/runs/{root_id}/approval", json={"resolution": "granted"}).raise_for_status()
        assert await asyncio.to_thread(advance_worker) == root_id
        waiting = (await sdk.call_tool("get_status", operation)).structured_content
        assert waiting["status"] == "waiting_for_approval"
        [report_id] = waiting["approval_run_ids"]
        [source_id] = set(waiting["run_ids"]) - {root_id, report_id}
        assert (
            member.get(f"/api/runs/{report_id}").raise_for_status().json()["approval"]["resolution"]
            == "pending"
        )

    if source_outcome == "canceled":
        member.post(f"/api/runs/{source_id}/cancel").raise_for_status()
    else:
        if source_outcome == "failed":
            trash_document()
        assert await asyncio.to_thread(advance_worker) == source_id
    assert member.get(f"/api/runs/{source_id}").raise_for_status().json()["status"] == source_outcome

    approval_path = f"/api/runs/{report_id}/approval"
    if try_stale_grant:
        rejected = member.post(approval_path, json={"resolution": "granted"})
        assert rejected.status_code == 409
        assert "required Run" in rejected.json()["detail"]
    if source_outcome == "succeeded":
        assert await asyncio.to_thread(advance_worker) is None
        member.post(approval_path, json={"resolution": "granted"}).raise_for_status()
        if withdraw_after_approval:
            trash_document()
    assert await asyncio.to_thread(advance_worker) == report_id
    assert await asyncio.to_thread(advance_worker) is None

    expected_status = "failed" if withdraw_after_approval else source_outcome
    completed = expected_status == "succeeded"
    reset_engine()
    async with connect(modern=True) as sdk:
        result = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0.1})
        assert not result.is_error
        receipt = result.structured_content
        assert receipt["terminal"] and receipt["status"] == expected_status
        assert receipt["approval_run_ids"] == [] and "pending_approvals" not in receipt
        assert receipt["next_action"] is None
        assert (await sdk.call_tool("run_agent", arguments)).structured_content == receipt
        summary = await sdk.call_tool("get_agent_status", {"agent_id": agent["id"]})
        assert not summary.is_error
        assert summary.structured_content["agent"]["last_status"] == receipt["status"]
        if source_outcome == "failed":
            assert receipt["error"]["run_id"] == source_id
        if withdraw_after_approval:
            assert receipt["error"]["run_id"] == report_id
            paged = await sdk.call_tool(
                "get_status", {**operation, "artifact_limit": 1, "artifact_cursor": {}}
            )
            assert paged.structured_content["status"] == "failed"
            assert paged.structured_content["artifacts"] == []
        if completed:
            assert len(inferences) == 1
            assert "Ordinary synthetic observations." in json.dumps(inferences)
            assert [(row["filename"], row["run_id"]) for row in receipt["artifacts"]] == [
                ("agent-report.md", report_id)
            ]
        else:
            assert inferences == [] and receipt["artifacts"] == []
        if source_outcome == "succeeded":
            listing = await sdk.call_tool("list_artifacts", {})
            assert not listing.is_error
            captures = {
                (row["filename"], row["mime_type"])
                for row in listing.structured_content["artifacts"]
                if row["run_id"] == source_id
            }
            assert captures == {
                ("document-capture.json", "application/json"),
                ("input.txt.txt", "text/plain"),
            }
    browser_report = member.get(f"/api/runs/{report_id}").raise_for_status().json()
    assert browser_report["status"] == expected_status
    resolution = "granted" if source_outcome == "succeeded" else "canceled"
    assert browser_report["approval"]["resolution"] == resolution
    with control_session_factory()() as session:
        assert list(session.scalars(select(McpOperation.id))) == [operation["operation_id"]]
        assert session.scalar(select(Approval.resolution).where(Approval.run_id == report_id)) == resolution
        assert (session.get(Run, report_id).started_at is not None) is completed


@pytest.mark.asyncio
async def test_report_approval_denial_survives_sdk_reconnect_and_replay(accounts, monkeypatch):  # noqa: F811
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager

    import httpx2
    from app.db import control_session_factory, reset_engine
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.models import Approval, Artifact, McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    executions = []

    async def report(self, **kwargs):
        executions.append(True)
        yield "A synthetic report."

    monkeypatch.setattr(LocalChatProvider, "stream", report)
    administrator, member, other = accounts
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    credential = issue(member, profile="extended")
    agent = (
        member.post(
            "/api/agents",
            json={
                "name": "Report approval fixture",
                "goal": "Write a report",
                "model": "fixture-local",
                "enabled": True,
                "workflow_mode": "gated",
            },
        )
        .raise_for_status()
        .json()
    )
    arguments = {
        "agent_id": agent["id"],
        "expected_updated_at": agent["updated_at"],
        "idempotency_key": "report-approval",
    }

    @asynccontextmanager
    async def connect():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {credential['token']}"},
            ) as http,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    def advance_worker():
        with control_session_factory()() as session:
            return tick(session, "mcp-report-approval-fixture")

    async with connect() as sdk:
        accepted = await sdk.call_tool("run_agent", arguments)
        assert not accepted.is_error and accepted.structured_content["status"] == "waiting_for_approval"
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        [root_id] = accepted.structured_content["approval_run_ids"]

    member.post(f"/api/runs/{root_id}/approval", json={"resolution": "granted"}).raise_for_status()
    assert await asyncio.to_thread(advance_worker) == root_id
    reset_engine()
    async with connect() as sdk:
        replay = await sdk.call_tool("run_agent", arguments)
        waiting = replay.structured_content
        assert not replay.is_error and waiting["operation_id"] == operation["operation_id"]
        assert waiting["status"] == "waiting_for_approval" and waiting["run_status"] == "succeeded"
        assert not waiting["terminal"] and waiting["artifacts"] == []
        [report_id] = waiting["approval_run_ids"]
        assert report_id != root_id and waiting["next_action"]["run_ids"] == [report_id]
        assert waiting["pending_approvals"] == [
            {"run_id": report_id, "action": "agent.execute", "capability": "agent.execute"}
        ]

    approval_path = f"/api/runs/{report_id}/approval"
    decision = {"resolution": "denied"}
    assert other.post(approval_path, json=decision).status_code == 404
    member.post(approval_path, json=decision).raise_for_status()
    reset_engine()
    async with connect() as sdk:
        polled = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 2})
        denied = polled.structured_content
        assert not polled.is_error and denied["status"] == "canceled" and denied["terminal"]
        assert denied["run_status"] == "succeeded" and denied["run_ids"] == [root_id, report_id]
        assert denied["denied_approval_run_ids"] == [report_id]
        assert denied["approval_run_ids"] == denied["artifacts"] == []
        assert "pending_approvals" not in denied and denied["next_action"] is None
        replay = await sdk.call_tool("run_agent", arguments)
        assert not replay.is_error and replay.structured_content == denied

    assert await asyncio.to_thread(advance_worker) is None
    assert executions == []
    with control_session_factory()() as session:
        [stored] = list(session.scalars(select(McpOperation)))
        assert stored.id == operation["operation_id"] and stored.run_id == root_id
        statuses = dict(
            session.execute(select(Run.id, Run.status).where(Run.task_id == stored.task_id)).all()
        )
        assert statuses == {root_id: "succeeded", report_id: "canceled"}
        resolutions = dict(session.execute(select(Approval.run_id, Approval.resolution)).all())
        assert resolutions == {root_id: "granted", report_id: "denied"}
        assert session.get(Run, report_id).started_at is None
        [plan] = session.scalars(select(Artifact).where(Artifact.run_id.in_(statuses)))
        assert plan.run_id == root_id and plan.metadata_json["workflow"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("repeated_first", [True, False], ids=["repeat-on-submit", "repeat-on-retry"])
@pytest.mark.parametrize("configured_provider", [False, True], ids=["builtin", "configured"])
async def test_standards_client_recovers_a_chat_receipt_lost_after_commit(
    repeated_first, configured_provider
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.chat_providers import BUILTIN_KEY
    from app.db import control_session_factory, reset_engine
    from app.models import AccountEvent, ChatProvider, Conversation, McpOperation, Message, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    first, second = [
        operator.post("/api/images/uploads", files={"file": (name, png(), "image/png")})
        .raise_for_status()
        .json()["id"]
        for name in ("first.png", "second.png")
    ]

    request_ids = []

    class LoseReceipt(httpx2.ASGITransport):
        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            try:
                body = await response.aread()
                assert response.status_code == 200 and b'"operation_id":' in body
                request_ids.append(response.headers["X-Request-ID"])
            finally:
                await response.aclose()
            raise httpx2.ReadError("Fixture dropped the committed response")

    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {"Authorization": f"Bearer {grant['token']}"}
    initial_provider, retry_provider = ("openai-compatible", BUILTIN_KEY)
    if configured_provider:
        provider_key = "fixture-local-selected"
        provider_fields = {
            "name": "Fixture local model",
            "kind": "openai-compatible",
            "location": "local",
            "endpoint": "http://127.0.0.1:18817/v1",
            "default_model": "fixture",
        }
        with control_session_factory()() as session:
            provider = ChatProvider(key=provider_key, **provider_fields)
            session.add(provider)
            session.flush()
            original_provider_id = provider.id
            session.commit()
        initial_provider, retry_provider = provider_key, original_provider_id
    if not repeated_first:
        initial_provider, retry_provider = retry_provider, initial_provider
    accepted_args = {
        "message": "Compare these two fixture images.",
        "preferences": {"model": "fixture", "provider": initial_provider},
        "idempotency_key": "chat-with-lost-receipt",
        "input_artifact_ids": [first, first, second] if repeated_first else [first, second],
    }
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=LoseReceipt(app=app), headers=headers) as http,
    ):
        with pytest.raises(httpx2.ReadError, match="dropped the committed response"):
            await http.post(
                endpoint,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "chat", "arguments": accepted_args},
                },
            )
    with control_session_factory()() as session:
        operation = session.scalars(select(McpOperation)).one()
        accepted_id, conversation_id, task_id, run_id = (
            operation.id,
            operation.conversation_id,
            operation.task_id,
            operation.run_id,
        )
        inputs = session.get(Run, run_id).parameters["controller_inputs"]
        assert [item["snapshot"]["id"] for item in inputs] == [first, second]
        runs_before = session.scalar(select(func.count()).select_from(Run))
        [request_id] = request_ids
        acceptance_query = select(AccountEvent).where(AccountEvent.action == "mcp.operation_accepted")
        acceptance = session.scalars(acceptance_query).one()
        assert acceptance.details == {
            "integration_id": grant["credential"]["id"],
            "operation_id": accepted_id,
            "conversation_id": conversation_id,
            "task_id": task_id,
            "run_id": run_id,
            "tool": "chat",
            "correlation_id": request_id,
        }
        acceptance_id = acceptance.id
        if configured_provider:
            snapshot = session.get(Run, run_id).parameters["controller_provider"]
            assert (snapshot["provider"], snapshot["provider_id"]) == (provider_key, original_provider_id)
            session.get(ChatProvider, original_provider_id).key = "retired-fixture-provider"
            session.flush()
            replacement = ChatProvider(key=provider_key, **provider_fields)
            session.add(replacement)
            session.flush()
            replacement_id = replacement.id
            session.commit()

    reset_engine()
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        response = await sdk.call_tool(
            "chat",
            {
                **accepted_args,
                "preferences": {"model": "fixture", "provider": retry_provider},
                "wait_seconds": 0.01,
                "input_artifact_ids": [first, second] if repeated_first else [first, second, first],
            },
        )
        assert not response.is_error, response.structured_content
        receipt = response.structured_content
        assert receipt["operation_id"] == accepted_id and receipt["conversation_id"] == conversation_id
        assert receipt["task_id"] == task_id and receipt["run_ids"] == [run_id]
        assert receipt["status"] == "queued"
        changed = await sdk.call_tool("chat", {**accepted_args, "input_artifact_ids": [second, first]})
        assert changed.is_error and changed.structured_content["status_code"] == 409
        automatic = await sdk.call_tool("chat", {**accepted_args, "preferences": {"model": "fixture"}})
        assert automatic.is_error and automatic.structured_content["status_code"] == 409
        if configured_provider:
            different_provider = await sdk.call_tool(
                "chat", {**accepted_args, "preferences": {"model": "fixture", "provider": replacement_id}}
            )
            assert different_provider.is_error and different_provider.structured_content["status_code"] == 409
    with control_session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(McpOperation)) == 1
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
        assert session.scalar(select(func.count()).select_from(Message).where(Message.role == "user")) == 1
        assert session.scalar(select(func.count()).select_from(Run)) == runs_before
        acceptance = session.scalars(acceptance_query).one()
        assert acceptance.id == acceptance_id and acceptance.details["correlation_id"] == request_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("process_found", "disconnect"),
    [(True, False), (False, False), (True, True)],
    ids=["resumed-result", "confirmed-interruption", "disconnected-before-receipt"],
)
async def test_standards_client_recovers_inflight_generation_across_upgrade(process_found, disconnect):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from datetime import timedelta

    import httpx2
    from alembic import command
    from alembic.script import ScriptDirectory
    from app.db import alembic_config, control_session_factory, reset_engine, utcnow
    from app.engine import tick
    from app.models import AccountEvent, Artifact, McpOperation, Run, Task
    from app.photo_executor import PhotoPipeExecutor
    from app.runner_client import RunnerError, RunnerUnavailable
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select, text
    from test_image_models import registered
    from test_media_database_recovery import Media

    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(
        browser_client,
        profile="custom",
        capabilities=["images", "artifacts"],
        expires_at=(utcnow() + timedelta(hours=2)).isoformat(),
    )
    with control_session_factory()() as session:
        definition, _ = registered(session)
        arguments = {
            "prompt": "A blue recovery fixture",
            "model": definition.id,
            "idempotency_key": "recovery",
        }
        session.commit()

    endpoint = "http://127.0.0.1:8765/mcp"
    headers = {"Authorization": f"Bearer {grant['token']}"}

    @asynccontextmanager
    async def connected():
        async with (
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            await sdk.initialize()
            yield sdk, http

    media = Media("image")
    media.hardware = lambda: {"memory": {"available_mib": 64_000}}
    media.status = "running"

    def lose_observer():
        raise RunnerUnavailable("Fixture worker lost the process observation")

    def missing_process(*args, **kwargs):
        raise RunnerError(404, "Fixture Runner has no owned process")

    def dispatch():
        with control_session_factory()() as session:
            run_id = tick(session, "lost-mcp-worker", executors={media.name: media}, runner=media)
            assert run_id is not None and session.get(Run, run_id).status == "running"
            session.commit()
            return run_id

    progress = []
    request_ids = []

    async def disconnect_during_progress(scope, receive, send):
        body_received = False
        disconnected = asyncio.Event()

        async def receive_event():
            nonlocal body_received
            if not body_received:
                message = await receive()
                body_received = message["type"] == "http.request" and not message.get("more_body")
                return message
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def capture(message):
            if message["type"] == "http.response.start":
                request_ids.append(dict(message["headers"])[b"x-request-id"].decode("ascii"))
            await send(message)
            for line in message.get("body", b"").splitlines():
                if not line.startswith(b"data: "):
                    continue
                event = json.loads(line.removeprefix(b"data: "))
                assert "result" not in event and "error" not in event
                if event.get("method") == "notifications/progress":
                    assert event["params"]["progressToken"] == "image-fixture-progress"
                    progress.append(event["params"]["message"])
                    if progress == ["queued"]:
                        await asyncio.to_thread(dispatch)
                    elif progress == ["queued", "running"]:
                        disconnected.set()

        await app(scope, receive_event, capture)
        assert disconnected.is_set()
        raise httpx2.ReadError("Fixture client disconnected before the operation receipt")

    media.inspect_hook = lose_observer
    async with app.router.lifespan_context(app):
        if disconnect:
            transport = httpx2.ASGITransport(app=disconnect_during_progress)
            async with httpx2.AsyncClient(transport=transport, headers=headers) as http:
                with pytest.raises(httpx2.ReadError, match="disconnected before the operation receipt"):
                    await asyncio.wait_for(
                        http.post(
                            endpoint,
                            headers={
                                "Accept": "application/json, text/event-stream",
                                "MCP-Protocol-Version": "2025-11-25",
                            },
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {
                                    "name": "generate_image",
                                    "arguments": {**arguments, "wait_seconds": 25},
                                    "_meta": {"progressToken": "image-fixture-progress"},
                                },
                            },
                        ),
                        timeout=8,
                    )
            assert progress == ["queued", "running"]
            assert app.state.mcp_admission.total_active == 0
            with control_session_factory()() as session:
                operation = session.scalars(select(McpOperation)).one()
                operation_id, run_id = operation.id, operation.run_id
                saved_run = session.get(Run, run_id)
                assert saved_run.status == "running" and saved_run.cancellation_requested_at is None
                [request_id] = request_ids
                acceptance = session.scalars(
                    select(AccountEvent).where(AccountEvent.action == "mcp.operation_accepted")
                ).one()
                assert acceptance.details == {
                    "integration_id": grant["credential"]["id"],
                    "operation_id": operation_id,
                    "conversation_id": operation.conversation_id,
                    "task_id": operation.task_id,
                    "run_id": run_id,
                    "tool": "generate_image",
                    "correlation_id": request_id,
                }
        else:
            async with connected() as (sdk, _):
                accepted = (await sdk.call_tool("generate_image", arguments)).structured_content
                assert accepted["status"] == "queued"
                operation_id = accepted["operation_id"]
                [run_id] = accepted["run_ids"]
                assert dispatch() == run_id
        assert media.starts == 1 and media.cancels == 0

        async with connected() as (sdk, _):
            poll = (
                await sdk.call_tool("generate_image", arguments)
                if disconnect
                else await sdk.call_tool("get_status", {"operation_id": operation_id})
            )
            assert not poll.is_error, poll.structured_content
            active = poll.structured_content
            assert active["operation_id"] == operation_id
            assert active["status"] == "running" and not active["terminal"]
            assert active["run_ids"] == [run_id]

    # Project the disposable database back to the prior schema, then let normal
    # application startup migrate it while the Runner observation stays owned.
    reset_engine()
    command.downgrade(alembic_config(), "0050")
    reset_engine()
    with control_session_factory()() as session:
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == "0050"

    async with app.router.lifespan_context(app), connected() as (sdk, http):
        state = browser_client.get(SETTINGS).raise_for_status().json()
        assert state["enabled"] and state["operational"] and state["credentials"] == [grant["credential"]]
        assert state["usage"][grant["credential"]["id"]]["active"] == 1
        capabilities = (await sdk.call_tool("get_capabilities")).structured_content
        assert capabilities["capabilities"] == ["artifacts", "images"]
        replay = (await sdk.call_tool("generate_image", arguments)).structured_content
        assert (replay["operation_id"], replay["status"]) == (operation_id, "running")

        media.inspect_hook = None
        media.status = "exited"
        adapter = PhotoPipeExecutor()
        adapter.runner = lambda run: media
        if not process_found:
            media.inspect_process = missing_process
        with control_session_factory()() as session:
            head = ScriptDirectory.from_config(alembic_config()).get_current_head()
            assert session.scalar(text("SELECT version_num FROM alembic_version")) == head
            worked_run = tick(
                session, "replacement-mcp-worker", executors={media.name: adapter}, runner=media
            )
            assert worked_run == (run_id if process_found else None)
            assert session.scalar(select(func.count()).select_from(Task)) == 1
            saved_artifacts = select(func.count()).select_from(Artifact).where(Artifact.run_id == run_id)
            assert session.scalar(saved_artifacts) == int(process_found)
        assert media.starts == 1

        finished = (await sdk.call_tool("get_status", {"operation_id": operation_id})).structured_content
        status = "succeeded" if process_found else "interrupted"
        assert finished["status"] == status and finished["terminal"]
        if process_found:
            [artifact] = finished["artifacts"]
            result = await sdk.call_tool("get_artifact", {"artifact_id": artifact["id"]})
            assert any(isinstance(item, types.ImageContent) for item in result.content)
            retrieved = await http.get(artifact["download_url"])
            assert hashlib.sha256(retrieved.raise_for_status().content).hexdigest() == artifact["sha256"]
        else:
            assert finished["run_status"] == "interrupted" and finished["artifacts"] == []
            assert finished["error"] == {
                "type": "Interrupted",
                "message": "Lease expired and the owned process is not running",
                "run_id": run_id,
            }
            assert finished["next_action"] is None
            waited = await sdk.call_tool("wait_for_result", {"operation_id": operation_id})
            replayed = await sdk.call_tool("generate_image", arguments)
            assert waited.structured_content == replayed.structured_content == finished
            assert media.starts == 1

        browser_client.put(SETTINGS, json={"enabled": False}).raise_for_status()
        assert (await http.post("http://127.0.0.1:8765/mcp", json={})).status_code == 401
        assert browser_client.get(f"/api/runs/{run_id}").raise_for_status().json()["status"] == status


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["initialize", "discover"])
async def test_standards_client_recovers_the_current_image_retry(modern, monkeypatch):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from contextlib import asynccontextmanager
    from datetime import timedelta
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory, reset_engine, utcnow
    from app.engine import tick
    from app.models import Artifact, McpOperation, Run, Task
    from app.photo_executor import PhotoPipeExecutor
    from app.runner_client import RunnerClient, RunnerUnavailable
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select
    from test_media_database_recovery import Media

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["images", "artifacts"])
    headers = {"Authorization": f"Bearer {grant['token']}"}
    origin = "http://127.0.0.1:8765"
    arguments = {
        "prompt": "A blue square",
        "width": 768,
        "height": 1024,
        "steps": 8,
        "idempotency_key": "image-retry-chain",
    }

    @asynccontextmanager
    async def connected():
        async with (
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            streamable_http_client(f"{origin}/mcp", http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            if modern:
                assert "2026-07-28" in (await sdk.discover()).supported_versions
            else:
                assert (await sdk.initialize()).server_info.name == "ai-station"
            yield sdk, http

    class RetryMedia(Media):
        exit_code = 1

        def inspect_process(self, run_id, **offsets):
            return {**super().inspect_process(run_id, **offsets), "exit_code": self.exit_code}

    media = RetryMedia("image")
    media.hardware = lambda: {"memory": {"available_mib": 64_000}}
    monkeypatch.setattr(RunnerClient, "inspect_process", lambda self, run_id: media.inspect_process(run_id))

    def work(expected, adapter=media):
        with control_session_factory()() as session:
            assert (
                tick(session, "image-retry-fixture-worker", executors={media.name: adapter}, runner=media)
                == expected
            )

    def lose_observer():
        raise RunnerUnavailable("Fixture worker lost its observation")

    async with app.router.lifespan_context(app), connected() as (sdk, _):
        accepted = await sdk.call_tool("generate_image", arguments)
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        task_id = accepted.structured_content["task_id"]
        [original] = accepted.structured_content["run_ids"]
        attempts = [original]
        for _ in range(2):
            work(attempts[-1])
            failed = (await sdk.call_tool("get_status", operation)).structured_content
            assert failed["status"] == "failed" and failed["terminal"] and failed["artifacts"] == []
            assert failed["error"]["run_id"] == attempts[-1]
            retry = (
                client.post(
                    f"/api/images/runs/{attempts[-1]}/retry", json={"client_request_id": str(uuid4())}
                )
                .raise_for_status()
                .json()
            )
            assert retry["parent_run_id"] == attempts[-1] and retry["task_id"] == task_id
            attempts.append(retry["id"])
            pending = (await sdk.call_tool("get_status", operation)).structured_content
            assert pending["status"] == "queued" and pending["run_ids"][0] == attempts[-1]

        media.exit_code = 0
        media.status = "running"
        media.inspect_hook = lose_observer
        work(attempts[-1])
        running = (await sdk.call_tool("get_status", operation)).structured_content
        assert running["status"] == "running" and not running["terminal"]

    reset_engine()
    async with app.router.lifespan_context(app), connected() as (sdk, http):
        replay = await sdk.call_tool("generate_image", arguments)
        assert replay.structured_content == running
        waiting = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        assert waiting.structured_content == running
        assert media.starts == 3

        media.status = "exited"
        media.inspect_hook = None
        with control_session_factory()() as session:
            session.get(Run, attempts[-1]).lease_expires_at = utcnow() - timedelta(seconds=1)
            session.commit()
        adapter = PhotoPipeExecutor()
        adapter.runner = lambda run: media
        work(attempts[-1], adapter)
        assert media.starts == 3 and media.cancels == 0

        finished = (await sdk.call_tool("wait_for_result", operation)).structured_content
        assert finished["status"] == "succeeded" and finished["terminal"] and finished["error"] is None
        assert finished["operation_id"] == operation["operation_id"] and finished["task_id"] == task_id
        assert finished["run_ids"][0] == attempts[-1] and set(finished["run_ids"]) == set(attempts)
        [artifact] = finished["artifacts"]
        assert artifact["run_id"] == attempts[-1] and artifact["operation_id"] == operation["operation_id"]
        fetched = await sdk.call_tool("get_artifact", {"artifact_id": artifact["id"]})
        [image] = [item for item in fetched.content if isinstance(item, types.ImageContent)]
        downloaded = (await http.get(artifact["download_url"])).raise_for_status().content
        assert image.mime_type == "image/png" and base64.b64decode(image.data) == downloaded
        assert hashlib.sha256(downloaded).hexdigest() == artifact["sha256"]

    with control_session_factory()() as session:
        assert session.get(McpOperation, operation["operation_id"]).run_id == original
        for model, count in ((McpOperation, 1), (Task, 1), (Run, 3), (Artifact, 1)):
            assert session.scalar(select(func.count()).select_from(model)) == count


@pytest.mark.asyncio
@pytest.mark.parametrize("discovery", [False, True], ids=["operator-initialize", "account-discover"])
async def test_sdk_fetches_resumed_film_beyond_first_artifact_page(
    request, translator, tmp_path, discovery, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import av
    import httpx2
    from app import mcp_protocol
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run, Task
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_media_translation import settings as translation_settings

    started = request.getfixturevalue("video_bridge")
    other = None
    if discovery:
        admin, client, other = request.getfixturevalue("accounts")
    else:
        client = admin = browser()
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    foreign = issue(other, profile="custom", capabilities=["artifacts"])["token"] if other else None
    translation_settings(client)
    origin = "http://127.0.0.1:8765"
    staging = tmp_path / "verified-film"
    staging.mkdir(mode=0o700)
    arguments = {
        "prompt": "A calm coastline",
        "duration_seconds": 5,
        "width": 128,
        "height": 128,
        "translation": {"mode": "on"},
        "idempotency_key": "direct-resumed-delivery",
    }

    def finish_first_segment(task_id):
        with control_session_factory()() as session:
            plan = session.get(Task, task_id).metadata_json["media_plan"]
            first = session.get(Run, plan["segment_run_ids"][0])
            prep = first.metadata_json["prompt_translation"]["preparation_run_id"]
            assert tick(session, "resume-delivery-translation") == prep
            assert tick(session, "resume-delivery-first-segment") == first.id
            session.refresh(first)
            assert first.status == "succeeded"
            return first.id

    def finish_current_revision(task_id):
        with control_session_factory()() as session:
            plan = session.get(Task, task_id).metadata_json["media_plan"]
            for run_id in [*plan["segment_run_ids"], plan["compose_run_id"]]:
                run = session.get(Run, run_id)
                if run.status != "succeeded":
                    assert tick(session, "resume-delivery-fixture") == run_id
                    session.refresh(run)
                    assert run.status == "succeeded"

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(f"{origin}/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        if discovery:
            await sdk.discover()
        else:
            await sdk.initialize()
        accepted = await sdk.call_tool("generate_video", arguments)
        assert not accepted.is_error, accepted.structured_content
        initial = accepted.structured_content
        operation = {"operation_id": initial["operation_id"]}
        task_id = initial["task_id"]
        first_segment = await asyncio.to_thread(finish_first_segment, task_id)
        job_url = f"/api/media/jobs/{task_id}"
        assert client.post(job_url + "/cancel").raise_for_status().json()["status"] == "canceled"
        resumed = (
            client.post(
                job_url + "/resume",
                json={"expected_revision": 1, "client_request_id": str(uuid4())},
            )
            .raise_for_status()
            .json()
        )
        assert resumed["revision"] == 2 and resumed["completed_segments"] == 1
        await asyncio.to_thread(finish_current_revision, task_id)
        job = client.get(job_url).raise_for_status().json()
        assert job["completed_segments"] == job["total_segments"] == len(started)
        assert started[0] == first_segment and len(translator) == 1

        page = {**operation, "artifact_cursor": {}, "artifact_limit": 1}
        settled = await sdk.call_tool("wait_for_result", {**page, "wait_seconds": 0})
        assert not settled.is_error, settled.structured_content
        status = settled.structured_content
        assert status["status"] == "succeeded" and status["terminal"]
        assert status["task_id"] == task_id and status["operation_id"] == operation["operation_id"]
        [progress] = status["media_jobs"]
        [earlier] = status["artifacts"]
        film_id = progress["final_artifact_id"]
        assert progress["revision"] == 2 and film_id == job["final_artifact_id"]
        assert earlier["id"] != film_id and earlier["type"] == "json" and status["next_artifact_cursor"]
        assert json.loads(settled.content[0].text)["media_jobs"][0]["final_artifact_id"] == film_id
        full_size = len(
            mcp_protocol.tool_result(status).model_dump_json(by_alias=True, exclude_unset=True).encode()
        )
        with monkeypatch.context() as limits:
            limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
            compact_result = await sdk.call_tool("get_status", page)
            assert not compact_result.is_error and mcp_protocol.fits_event(compact_result)
        compact = json.loads(compact_result.content[0].text)
        assert compact["media_outputs"] == [
            {"task_id": task_id, "kind": "video", "final_artifact_id": film_id}
        ]
        assert compact["artifact_ids"] == [earlier["id"]]

        response = await sdk.call_tool("get_artifact", {"artifact_id": film_id})
        assert not response.is_error, response.structured_content
        film = response.structured_content
        assert film["id"] == film_id and film["operation_id"] == operation["operation_id"]
        assert film["run_id"] == status["run_ids"][0] and film["mime_type"] == "video/mp4"
        assert film["duration_seconds"] == job["duration_seconds"]
        assert film["delivery"] == ["authenticated_download"]
        staged = await stage_download_via_asgi(
            endpoint=f"{origin}/mcp",
            token=grant["token"],
            directory=staging,
            artifact_id=film_id,
            size_bytes=film["size_bytes"],
            sha256=film["sha256"],
        )
        data = staged.read_bytes()
        assert staged.resolve(strict=True).is_relative_to(staging.resolve(strict=True))
        assert staged.suffix == ".mp4"
        assert hashlib.sha256(data).hexdigest() == film["sha256"]
        with av.open(str(staged)) as movie:
            stream = movie.streams.video[0]
            assert stream.average_rate == 24 and (stream.width, stream.height) == (128, 128)
            assert sum(1 for _ in movie.decode(stream)) == arguments["duration_seconds"] * 24
        sample = await http.get(
            film["download_url"], headers={"Range": "bytes=0-31", "If-Range": f'"{film["sha256"]}"'}
        )
        assert sample.status_code == 206 and sample.content == data[:32]
        assert sample.headers["content-range"] == f"bytes 0-31/{film['size_bytes']}"
        if foreign:
            denial = await http.get(film["download_url"], headers={"Authorization": f"Bearer {foreign}"})
            assert denial.status_code == 404

        path = f"/api/artifacts/{film_id}"
        original = client.get(path).raise_for_status().json()
        trashed = (
            client.request("DELETE", path, json={"expected_updated_at": original["library_updated_at"]})
            .raise_for_status()
            .json()
        )
        hidden = (await sdk.call_tool("get_status", page)).structured_content
        assert hidden["status"] == "succeeded" and hidden["terminal"]
        assert "final_artifact_id" not in hidden["media_jobs"][0]
        assert (await http.get(film["download_url"])).status_code == 404
        client.post(
            path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        restored = (await sdk.call_tool("get_status", page)).structured_content
        assert restored["media_jobs"][0]["final_artifact_id"] == film_id
        client.delete(f"{CREDENTIALS}/{grant['credential']['id']}").raise_for_status()
        assert (await http.get(film["download_url"])).status_code == 401


@pytest.mark.asyncio
async def test_direct_long_film_keeps_original_and_reused_runs_after_many_resumes(request, translator):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.media_translation_text import digest
    from app.models import McpOperation, Run, Task
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_media_translation import settings as translation_settings

    started = request.getfixturevalue("video_bridge")
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    translation_settings(client)
    arguments = {
        "prompt": "A calm coastline",
        "duration_seconds": 300,
        "width": 128,
        "height": 128,
        "translation": {"mode": "on", "review": True},
        "idempotency_key": "direct-long-film-resumes",
    }

    def reach_review(task_id):
        with control_session_factory()() as session:
            plan = session.get(Task, task_id).metadata_json["media_plan"]
            first = plan["segment_run_ids"][0]
            media = session.get(Run, first)
            preparation_id = media.metadata_json["prompt_translation"]["preparation_run_id"]
            assert tick(session, "direct-film-history-fixture") == preparation_id
            review = session.get(Run, media.metadata_json["prompt_translation"]["review_run_id"])
            assert review.status == "waiting_for_approval"
            return first, preparation_id, review.id, review.parameters["effective"]

    def finish_first_segment(first, review_id):
        with control_session_factory()() as session:
            assert tick(session, "direct-film-history-review-fixture") == review_id
            assert tick(session, "direct-film-history-render-fixture") == first
            assert session.get(Run, first).status == "succeeded"

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool("generate_video", arguments)
        assert not submitted.is_error, submitted.structured_content
        initial = submitted.structured_content
        operation = {"operation_id": initial["operation_id"]}
        original, task_id = initial["run_ids"][0], initial["task_id"]
        reused, preparation_id, review_id, effective = await asyncio.to_thread(reach_review, task_id)
        waiting = (await sdk.call_tool("get_status", operation)).structured_content
        assert waiting["status"] == "waiting_for_approval" and waiting["approval_run_ids"] == [review_id]
        client.post(
            f"/api/generation/translations/{review_id}/review",
            json={"expected_hash": digest(effective), "effective": effective},
        ).raise_for_status()
        await asyncio.to_thread(finish_first_segment, reused, review_id)
        job_url = f"/api/media/jobs/{task_id}"
        for revision in range(1, 13):
            stopped = client.post(job_url + "/cancel").raise_for_status().json()
            assert stopped["status"] == "canceled" and stopped["revision"] == revision
            resumed = (
                client.post(
                    job_url + "/resume",
                    json={"expected_revision": revision, "client_request_id": str(uuid4())},
                )
                .raise_for_status()
                .json()
            )
            assert resumed["status"] == "queued" and resumed["completed_segments"] == 1

        with control_session_factory()() as session:
            [saved] = session.scalars(select(McpOperation))
            assert saved.id == operation["operation_id"] and saved.run_id == original
            plan = session.get(Task, task_id).metadata_json["media_plan"]
            latest = plan["compose_run_id"]
            assert plan["segment_run_ids"][0] == reused
            known = set(session.scalars(select(Run.id).where(Run.task_id == task_id)))
            assert len(known) > 1024

        status = await sdk.call_tool("get_status", operation)
        assert not status.is_error, status.structured_content
        pending = status.structured_content
        assert pending["status"] == "queued" and not pending["terminal"]
        assert pending["run_ids"][0] == latest
        assert {original, reused, preparation_id, review_id} <= set(pending["run_ids"])
        assert set(pending["run_ids"]) == known and pending["task_id"] == task_id
        [job] = pending["media_jobs"]
        assert job["revision"] == 13 and job["completed_segments"] == 1
        assert not job.get("final_artifact_id")
        assert all(artifact["type"] != "video" for artifact in pending["artifacts"])
        assert (await sdk.call_tool("generate_video", arguments)).structured_content == pending

        stopped = (await sdk.call_tool("cancel", operation)).structured_content
        assert stopped["status"] == "canceled" and stopped["terminal"]
        assert stopped["artifacts"] == pending["artifacts"]
        assert stopped["run_ids"] == pending["run_ids"]
        assert (await sdk.call_tool("cancel", operation)).structured_content == stopped
        assert started == [reused]
        assert len(translator) == 1


@pytest.mark.asyncio
async def test_chat_can_poll_and_stop_a_long_film_with_multiple_revisions(request, react_model):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run, Task
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    started = request.getfixturevalue("video_bridge")
    instruction = "Make a five-minute continuous coastal film."
    react_model["immediate"] = [
        {"kind": "video", "description": instruction, "reference_mode": "independent"}
    ]
    react_model["actions"] = [
        react_action(
            "video_generate", instruction=instruction, duration_seconds=300, composition_mode="continuous"
        )
    ]
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    arguments = {
        "message": instruction,
        "preferences": {"model": "test-model"},
        "idempotency_key": "long-coastal-film",
    }

    def await_plan():
        for _ in range(12):
            with control_session_factory()() as session:
                task = session.scalar(
                    select(Task).where(Task.metadata_json["media_plan"]["kind"].as_string() == "video")
                )
                if task:
                    return task.id
                assert tick(session, "long-film-plan-fixture") is not None
        pytest.fail("Chat did not publish the film plan")

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool("chat", arguments)
        assert not submitted.is_error, submitted.structured_content
        initial = submitted.structured_content
        operation = {"operation_id": initial["operation_id"]}
        task_id = await asyncio.to_thread(await_plan)
        assert task_id != initial["task_id"]
        job_url = f"/api/media/jobs/{task_id}"
        for revision in range(1, 4):
            stopped = client.post(job_url + "/cancel").raise_for_status().json()
            assert stopped["status"] == "canceled" and stopped["revision"] == revision
            resumed = (
                client.post(
                    job_url + "/resume",
                    json={"expected_revision": revision, "client_request_id": str(uuid4())},
                )
                .raise_for_status()
                .json()
            )
            assert resumed["status"] == "queued" and resumed["revision"] == revision + 1

        with control_session_factory()() as session:
            registered = set(session.scalars(select(Run.id).where(Run.task_id == task_id)))
            assert len(registered) > 256
            latest = session.get(Task, task_id).metadata_json["media_plan"]["compose_run_id"]

        pending = await sdk.call_tool("get_status", operation)
        assert not pending.is_error, pending.structured_content
        receipt = pending.structured_content
        assert receipt["operation_id"] == operation["operation_id"] and not receipt["terminal"]
        assert registered <= set(receipt["run_ids"])
        [job] = receipt["media_jobs"]
        assert job["revision"] == 4 and job["completed_segments"] == 0
        assert job["duration_seconds"] == 300
        assert (await sdk.call_tool("chat", arguments)).structured_content == receipt

        stopped = await sdk.call_tool("cancel", operation)
        assert not stopped.is_error, stopped.structured_content
        receipt = stopped.structured_content
        assert receipt["status"] == "canceled" and receipt["terminal"] and receipt["artifacts"] == []
        assert registered <= set(receipt["run_ids"]) and receipt["media_jobs"][0]["status"] == "canceled"
        assert (await sdk.call_tool("cancel", operation)).structured_content == receipt
        assert client.get(f"/api/runs/{latest}").raise_for_status().json()["status"] == "canceled"
        assert not started


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "fixture", "recovery"),
    [
        ("video", "video_bridge", "stopped-segment"),
        ("video", "video_bridge", "failed-translation"),
        ("avatar", "whole_avatar_bridge", "native-failure"),
    ],
)
async def test_chat_observes_the_current_whole_media_revision(
    request, react_model, kind, fixture, recovery, monkeypatch
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import McpOperation, Run, Task
    from app.state import TERMINAL
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    bridge_state = request.getfixturevalue(fixture)
    if kind == "video":
        instruction = "Make a five-second film of a quiet lake."
        outcome = {"kind": "video", "description": instruction, "reference_mode": "independent"}
        action = react_action("video_generate", instruction=instruction, duration_seconds=5)
        input_ids = []
    else:
        instruction = "Animate this portrait using the complete recording."
        input_ids, native = bridge_state
        native["fail"] = True
        outcome = {
            "kind": "avatar",
            "description": instruction,
            "reference_mode": "provided",
            "source_inputs": ["input:image:1", "input:audio:1"],
        }
        action = react_action(
            "avatar_animate", instruction=instruction, images=["input:image:1"], audio="input:audio:1"
        )
    react_model["immediate"] = [outcome]
    react_model["actions"] = [
        action,
        "Thought: The complete film is verified.\nAnswer: Your complete film is ready.",
    ]

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    if recovery == "failed-translation":
        from test_media_translation import settings as translation_settings

        async def fail_translation(*_):
            raise ValueError("Synthetic translator unavailable")
            yield

        monkeypatch.setattr("app.media_translation.completion_stream", fail_translation)
        translation_settings(client, model="test-model")
    arguments = {
        "message": instruction,
        "input_artifact_ids": input_ids,
        "preferences": {"model": "test-model"},
        "idempotency_key": "chat-whole-media-resume",
    }

    def await_first_stage(root_id):
        for _ in range(25):
            with control_session_factory()() as session:
                assert tick(session, "chat-resume-fixture") is not None
                task = session.scalar(
                    select(Task).where(Task.metadata_json["media_plan"]["kind"].as_string() == kind)
                )
                if task is None:
                    continue
                plan = task.metadata_json["media_plan"]
                if recovery == "failed-translation":
                    ids = [*plan["segment_run_ids"], plan["compose_run_id"]]
                    if any(session.get(Run, identifier).status not in TERMINAL for identifier in ids):
                        continue
                    receipt = session.get(Run, ids[0]).metadata_json["prompt_translation"]
                    replaced_id = receipt["preparation_run_id"]
                    assert session.get(Run, replaced_id).error_message == "Synthetic translator unavailable"
                    retained_id, finished = None, True
                elif kind == "video":
                    retained_id = plan["segment_run_ids"][0]
                    finished = session.get(Run, retained_id).status == "succeeded"
                    replaced_id = plan["compose_run_id"]
                else:
                    replaced_id = plan["whole_run_id"]
                    retained_id = None
                    finished = session.get(Run, replaced_id).status == "failed"
                if finished:
                    root = session.get(Run, root_id)
                    assert root.status == "waiting_for_tool" and task.id != root.task_id
                    return task.id, retained_id, replaced_id
        pytest.fail("The canonical scheduler did not reach the first revision's fixture stage")

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool("chat", arguments)
        assert not submitted.is_error, submitted.structured_content
        accepted = submitted.structured_content
        operation = {"operation_id": accepted["operation_id"]}
        root_id = accepted["run_ids"][0]
        task_id, retained_id, replaced_id = await asyncio.to_thread(await_first_stage, root_id)
        job_url = f"/api/media/jobs/{task_id}"
        if recovery == "stopped-segment":
            assert client.post(job_url + "/cancel").raise_for_status().json()["status"] == "canceled"
        else:
            assert client.get(job_url).raise_for_status().json()["status"] == "failed"
            if kind == "avatar":
                native["fail"] = False
        resumed = (
            client.post(
                job_url + "/resume",
                json={
                    "expected_revision": 1,
                    "client_request_id": str(uuid4()),
                    "translation": "original" if recovery == "failed-translation" else "reuse",
                },
            )
            .raise_for_status()
            .json()
        )
        assert resumed["revision"] == 2 and resumed["status"] == "queued"
        pending = (await sdk.call_tool("get_status", operation)).structured_content
        assert not pending["terminal"] and pending["artifacts"] == []
        assert replaced_id in pending["run_ids"]

        await asyncio.to_thread(drain)
        completed_job = client.get(job_url).raise_for_status().json()
        assert completed_job["status"] == "succeeded" and completed_job["revision"] == 2
        with control_session_factory()() as session:
            [step] = session.get(Run, root_id).metadata_json["controller_steps"]
            observed = step["observation"]
            assert observed["status"] == "succeeded", observed["errors"]
            assert observed["errors"] == [] and observed["recovered_errors"]
            assert session.get(McpOperation, operation["operation_id"]).run_id == root_id
            earlier = session.get(Run, replaced_id)
            assert earlier.status == ("canceled" if recovery == "stopped-segment" else "failed")
            assert any(item["capability"] == earlier.capability for item in observed["recovered_errors"])
            if retained_id:
                assert (
                    retained_id in session.get(Task, task_id).metadata_json["media_plan"]["segment_run_ids"]
                )
                assert len(bridge_state) == 2 and bridge_state[0] == retained_id
            elif kind == "avatar":
                assert len(native["whole"]) == 2
        finished = (
            await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        ).structured_content
        assert finished["status"] == "succeeded" and finished["terminal"] and finished["error"] is None
        assert (
            finished["operation_id"] == operation["operation_id"]
            and finished["task_id"] == accepted["task_id"]
        )
        assert (
            finished["conversation_id"] == accepted["conversation_id"] and replaced_id in finished["run_ids"]
        )
        [film] = finished["artifacts"]
        assert film["id"] == completed_job["final_artifact_id"] and film["run_id"] != replaced_id
        data = (await http.get(film["download_url"])).raise_for_status().content
        assert hashlib.sha256(data).hexdigest() == film["sha256"]
        [progress] = finished["media_jobs"]
        assert progress["revision"] == 2 and progress["final_artifact_id"] == film["id"]
        assert (await sdk.call_tool("chat", arguments)).structured_content == finished


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("retry_passes", "retries"),
    [(True, 1), (False, 1), (True, 4)],
    ids=["verified-output", "latest-review-failure", "older-than-browser-history"],
)
async def test_chat_observes_the_current_verified_image_edit_retry(
    edit_runtime, monkeypatch, retry_passes, retries
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from io import BytesIO
    from uuid import uuid4

    import httpx2
    from app import assistant_decisions
    from app.db import control_session_factory
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.models import Artifact, McpOperation, Run
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from PIL import Image
    from sqlalchemy import select

    original_infer = assistant_decisions.infer
    decisions = []
    aliases = ["input:image:1"]
    monkeypatch.setattr(LocalChatProvider, "models", lambda _: ["test-model"])
    edit_runtime["verdict"] = "uncertain"

    async def infer(session, run, messages, *, json_output=True):
        if run.executor_type != "assistant_decision":
            return await original_infer(session, run, messages, json_output=json_output)
        if messages[0]["content"].startswith("Infer the user's requested outcomes"):
            return json.dumps(
                {
                    "reason": "Change the supplied rectangle's color",
                    "immediate": [
                        {
                            "kind": "image",
                            "description": "Make the supplied red rectangle blue",
                            "reference_mode": "provided",
                            "source_inputs": aliases,
                        }
                    ],
                }
            )
        decisions.append(run.id)
        if len(decisions) == 1:
            return react_action(
                "image_edit", instruction="Change red to blue; keep the shape", images=aliases
            )
        return "Thought: The edit was verified.\nAnswer: The edited image is ready."

    monkeypatch.setattr(assistant_decisions, "infer", infer)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    data = BytesIO()
    Image.new("RGB", (512, 768), "red").save(data, "PNG")
    reference = (
        client.post("/api/images/uploads", files={"file": ("rectangle.png", data.getvalue(), "image/png")})
        .raise_for_status()
        .json()
    )
    arguments = {
        "message": "Make this rectangle blue",
        "input_artifact_ids": [reference["id"]],
        "preferences": {"model": "test-model"},
        "idempotency_key": "chat-verified-edit-retry",
    }

    def await_edit_failure(root_id, edit_id=None):
        for _ in range(45):
            with control_session_factory()() as session:
                assert tick(session, "chat-edit-retry-fixture", executors=edit_runtime["executors"])
                edit = (
                    session.get(Run, edit_id)
                    if edit_id
                    else session.scalar(select(Run).where(Run.executor_type == "image_edit"))
                )
                if edit is not None and edit.status == "failed":
                    root = session.get(Run, root_id)
                    assert (
                        root.status == "waiting_for_tool" and root.metadata_json["controller_phase"] == "tool"
                    )
                    assert edit.error_type == "ImageEditNotVerified" and not edit.metadata_json.get(
                        "accepted_artifact_ids"
                    )
                    return edit.id, edit.task_id, edit.error_message
        pytest.fail("The scheduler did not finish the original edit before the controller's observation")

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool("chat", arguments)
        assert not submitted.is_error, submitted.structured_content
        accepted = submitted.structured_content
        lookup = {"operation_id": accepted["operation_id"]}
        root_id = accepted["run_ids"][0]
        original_id, task_id, original_error = await asyncio.to_thread(await_edit_failure, root_id)
        before = (await sdk.call_tool("get_status", lookup)).structured_content
        assert not before["terminal"] and before["artifacts"] == []

        edit_runtime["verdict"] = "passed"
        attempts = [original_id]
        for index in range(retries):
            last = index == retries - 1
            edit_runtime["quality_verdict"] = "passed" if last and retry_passes else "failed"
            retry = (
                client.post(
                    f"/api/images/runs/{attempts[-1]}/retry", json={"client_request_id": str(uuid4())}
                )
                .raise_for_status()
                .json()
            )
            assert retry["task_id"] == task_id and retry["parent_run_id"] == attempts[-1]
            attempts.append(retry["id"])
            if not last:
                await asyncio.to_thread(await_edit_failure, root_id, attempts[-1])
        pending = (await sdk.call_tool("get_status", lookup)).structured_content
        assert not pending["terminal"] and set(attempts) <= set(pending["run_ids"])

        await asyncio.to_thread(drain_edits, edit_runtime)
        with control_session_factory()() as session:
            root = session.get(Run, root_id)
            [step] = root.metadata_json["controller_steps"]
            if retries > 1:
                latest_ids = session.scalars(
                    select(Run.id)
                    .where(Run.task_id == task_id)
                    .order_by(Run.created_at.desc(), Run.id.desc())
                    .limit(40)
                ).all()
                assert len(latest_ids) == 40 and original_id not in latest_ids
            observed = step["observation"]
            assert observed["status"] == ("succeeded" if retry_passes else "failed")
            assert any(item["error"] == original_error for item in observed["recovered_errors"])
            assert session.get(McpOperation, lookup["operation_id"]).run_id == root_id
        result = (await sdk.call_tool("wait_for_result", {**lookup, "wait_seconds": 0})).structured_content
        assert result["operation_id"] == lookup["operation_id"] and result["terminal"]
        assert (
            result["conversation_id"] == accepted["conversation_id"]
            and result["task_id"] == accepted["task_id"]
        )
        assert result["run_ids"][0] == root_id and set(attempts) <= set(result["run_ids"])
        if retry_passes:
            assert result["status"] == "succeeded", result["error"]
            assert result["error"] is None and len(decisions) == 2
            [published] = result["artifacts"]
            assert published["mime_type"] == "image/png"
            original_bytes = (await http.get(published["download_url"])).raise_for_status().content
            assert hashlib.sha256(original_bytes).hexdigest() == published["sha256"]
        else:
            assert result["status"] == "failed" and result["artifacts"] == [] and len(decisions) == 1
            assert result["error"]["type"] == "ImageEditNotVerified"
            assert (
                "technical quality" in result["error"]["message"]
                and result["error"]["message"] != original_error
            )
        assert (await sdk.call_tool("chat", arguments)).structured_content == result

    with control_session_factory()() as session:
        original = session.get(Run, original_id)
        latest = session.get(Run, retry["id"])
        assert original.status == "failed" and not original.metadata_json.get("accepted_artifact_ids")
        if retry_passes:
            assert latest.metadata_json["accepted_artifact_ids"] == [published["id"]]
            row = session.get(Artifact, published["id"])
            assert row.parent_artifact_ids == [reference["id"]]
        else:
            assert latest.status == "failed" and not latest.metadata_json.get("accepted_artifact_ids")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "fixture", "options"),
    [
        ("generate_music", "music_bridge", {"caption": "Quiet piano", "duration_seconds": 10}),
        ("generate_video", "video_bridge", {"prompt": "A lake", "frames": 49, "width": 128, "height": 128}),
        ("animate_image", "video_bridge", {"prompt": "A lake", "frames": 49, "width": 128, "height": 128}),
        ("generate_avatar", "avatar_bridge", {}),
    ],
)
@pytest.mark.parametrize("stopped_first", [False, True], ids=["retry", "new-task-after-stop"])
async def test_sdk_follows_direct_media_retry_only_on_the_original_task(
    request, monkeypatch, name, fixture, options, stopped_first
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.models import McpOperation, Run
    from app.runner_client import RunnerClient
    from app.runs import mark_failed, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    request.getfixturevalue(fixture)
    monkeypatch.setattr(RunnerClient, "inspect_process", lambda *_: {"alive": False})
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["audio", "video", "artifacts"])
    if name in {"animate_image", "generate_avatar"}:
        from test_avatars import inputs

        portrait, audio = inputs(client)
        options = {**options, "image_artifact_id": portrait["id"]}
        if name == "generate_avatar":
            options["audio_artifact_id"] = audio["id"]
    integration_id = grant["credential"]["id"]
    arguments = {**options, "idempotency_key": "owned-direct-media-retry"}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool(name, arguments)
        assert not submitted.is_error, submitted.structured_content
        initial = submitted.structured_content
        operation = {"operation_id": initial["operation_id"]}
        [original] = initial["run_ids"]
        if stopped_first:
            assert (await sdk.call_tool("cancel", operation)).structured_content["status"] == "canceled"
        else:
            with control_session_factory()() as session:
                root = session.get(Run, original)
                transition(session, root, RunStatus.CLAIMED, event_type="fixture.claimed")
                mark_failed(session, root, "FixtureMediaFailure", "The synthetic media attempt failed")
                session.commit()
        retry = (
            client.post(f"/api/generation/media/{original}/retry", json={"client_request_id": str(uuid4())})
            .raise_for_status()
            .json()
        )
        assert (retry["task_id"] != initial["task_id"]) is stopped_first
        waited = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        assert not waited.is_error, waited.structured_content
        status = waited.structured_content
        assert status["operation_id"] == initial["operation_id"] and status["task_id"] == initial["task_id"]
        assert status["status"] == ("canceled" if stopped_first else "queued")
        assert status["terminal"] is stopped_first
        assert status["run_ids"] == ([original] if stopped_first else [retry["id"], original])
        assert (await sdk.call_tool(name, arguments)).structured_content == status
        usage = client.get(SETTINGS).raise_for_status().json()["usage"][integration_id]
        assert usage["operations"] == 1 and usage["active"] == int(not stopped_first)
        canceled = await sdk.call_tool("cancel", operation)
        assert not canceled.is_error and canceled.structured_content["status"] == "canceled"
        assert canceled.structured_content["terminal"]
    with control_session_factory()() as session:
        [saved] = session.scalars(select(McpOperation))
        assert saved.id == initial["operation_id"] and saved.run_id == original
        assert set(session.scalars(select(Run.id))) == {original, retry["id"]}
        assert session.get(Run, retry["id"]).status == ("queued" if stopped_first else "canceled")


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["succeeded", "partially_completed", "canceled"])
async def test_sdk_spoken_avatar_reports_outcome_of_current_render_attempt(avatar_bridge, outcome):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from uuid import uuid4

    import httpx2
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import McpOperation, Run, Task
    from app.runs import mark_failed, transition
    from app.state import RunStatus
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import func, select
    from test_avatars import inputs

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["audio", "video", "artifacts"])
    portrait, voice = inputs(client)
    arguments = {
        "image_artifact_id": portrait["id"],
        "audio_artifact_id": voice["id"],
        "speech_text": "A neutral test sentence.",
        "idempotency_key": "spoken-avatar-render-retry",
    }

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.discover()
        submitted = await sdk.call_tool("generate_avatar", arguments)
        assert not submitted.is_error, submitted.structured_content
        initial = submitted.structured_content
        operation = {"operation_id": initial["operation_id"]}
        [speech_id] = initial["run_ids"]

        with control_session_factory()() as session:
            assert tick(session, "spoken-avatar-fixture") == speech_id
            speech = session.get(Run, speech_id)
            assert speech.executor_type == "chatterbox" and speech.status == "succeeded"
            original = session.get(Run, speech.metadata_json["avatar_run_id"])
            assert original.executor_type == "echomimic" and original.parent_run_id == speech_id
            original_id = original.id
            transition(session, original, RunStatus.CLAIMED, event_type="fixture.claimed")
            if outcome == "canceled":
                transition(session, original, RunStatus.CANCEL_REQUESTED, event_type="fixture.stop")
                original.metadata_json = {**original.metadata_json, "cleanup_requires_inspection": True}
                transition(session, original, RunStatus.INTERRUPTED, event_type="run.interrupted")
            else:
                mark_failed(
                    session, original, "FixtureOriginalRenderFailure", "Synthetic first render failed"
                )
            session.commit()

        failed = (await sdk.call_tool("get_status", operation)).structured_content
        assert failed["status"] == "partially_completed" and failed["terminal"]
        assert failed["error"]["run_id"] == original_id
        [speech_artifact] = failed["artifacts"]
        assert speech_artifact["run_id"] == speech_id
        retry = (
            client.post(
                f"/api/generation/media/{original_id}/retry", json={"client_request_id": str(uuid4())}
            )
            .raise_for_status()
            .json()
        )
        retry_id = retry["id"]
        assert retry["task_id"] == initial["task_id"] and retry["parent_run_id"] == original_id
        queued = (await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})).structured_content
        assert queued["status"] == "queued" and not queued["terminal"] and queued["error"] is None
        assert queued["run_status"] == "succeeded"
        assert queued["run_ids"] == [speech_id, original_id, retry_id]

        if outcome == "canceled":
            stopped = await sdk.call_tool("cancel", operation)
            assert not stopped.is_error
        else:
            with control_session_factory()() as session:
                if outcome == "succeeded":
                    assert tick(session, "spoken-avatar-retry-fixture") == retry_id
                    assert session.get(Run, retry_id).status == "succeeded"
                else:
                    latest = session.get(Run, retry_id)
                    transition(session, latest, RunStatus.CLAIMED, event_type="fixture.claimed")
                    mark_failed(session, latest, "FixtureRetryRenderFailure", "Synthetic retry failed")
                    session.commit()

        finished = (
            await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        ).structured_content
        assert (
            finished["operation_id"] == initial["operation_id"] and finished["task_id"] == initial["task_id"]
        )
        assert finished["run_ids"] == [speech_id, original_id, retry_id]
        assert finished["run_status"] == "succeeded" and finished["terminal"]
        assert finished["status"] == outcome
        if outcome == "succeeded":
            film = next(item for item in finished["artifacts"] if item["run_id"] == retry_id)
            assert film["mime_type"] == "video/mp4"
            video_bytes = (await http.get(film["download_url"])).raise_for_status().content
            assert hashlib.sha256(video_bytes).hexdigest() == film["sha256"]
        if outcome == "partially_completed":
            assert finished["error"]["run_id"] == retry_id
            assert finished["error"]["type"] == "FixtureRetryRenderFailure"
        else:
            assert finished["error"] is None
        assert speech_artifact["id"] in {item["id"] for item in finished["artifacts"]}
        assert (await sdk.call_tool("generate_avatar", arguments)).structured_content == finished

    with control_session_factory()() as session:
        [saved] = session.scalars(select(McpOperation))
        assert saved.id == initial["operation_id"] and saved.run_id == speech_id
        assert session.scalar(select(func.count()).select_from(Task)) == 1
        assert set(session.scalars(select(Run.id))) == {speech_id, original_id, retry_id}


@pytest.mark.asyncio
async def test_standards_client_sees_stop_pending_during_owned_media_recovery():
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta

    import httpx2
    from app.db import control_session_factory, utcnow
    from app.engine import tick
    from app.events import list_events
    from app.models import ResourceLock, Run
    from app.recovery import recover_stale
    from app.runner_client import RunnerUnavailable
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from test_image_models import registered
    from test_media_database_recovery import Media

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["images", "artifacts"])
    with control_session_factory()() as session:
        definition, _ = registered(session)
        args = {
            "prompt": "A blue recovery fixture",
            "model": definition.id,
            "idempotency_key": "recover-stop",
        }
        session.commit()

    media = Media("image")
    media.status = "running"
    media.hardware = lambda: {"memory": {"available_mib": 64_000}}

    def lose_observer():
        raise RunnerUnavailable("Fixture worker lost the process observation")

    media.inspect_hook = lose_observer
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        accepted = (await sdk.call_tool("generate_image", args)).structured_content
        operation = {"operation_id": accepted["operation_id"]}
        [run_id] = accepted["run_ids"]
        with control_session_factory()() as session:
            assert (
                tick(session, "first-fixture-worker", executors={media.name: media}, runner=media) == run_id
            )
            run = session.get(Run, run_id)
            assert run.status == "running"
            run.lease_expires_at = utcnow() - timedelta(seconds=1)
            lock = ResourceLock(resource_key="gpu:7", run_id=run_id)
            session.add(lock)
            session.commit()
            assert recover_stale(session, runner=media) == [run_id]
            session.commit()
            assert run.status == "queued" and run.metadata_json["media_inspection_resume"]
            lock_id = lock.id
            assert lock.released_at is None
        assert media.starts == 1 and media.cancels == 0
        recovering = (await sdk.call_tool("get_status", operation)).structured_content
        assert recovering["status"] == "queued" and not recovering["terminal"]

        stopped = (await sdk.call_tool("cancel", operation)).structured_content
        with control_session_factory()() as session:
            pending = session.get(Run, run_id)
            assert pending.status == "queued" and pending.metadata_json["cancel_on_resume"]
            assert pending.cancellation_requested_at and media.cancels == 0
        assert stopped["status"] == "cancel_requested" and not stopped["terminal"]
        assert stopped["run_status"] == "queued" and stopped["next_action"]["tool"] == "get_status"
        assert (await sdk.call_tool("cancel", operation)).structured_content == stopped
        assert (await sdk.call_tool("generate_image", args)).structured_content == stopped

        notifications = []

        async def progress(_value, _total, message):
            notifications.append(message)

        observed = await sdk.call_tool(
            "wait_for_result", {**operation, "wait_seconds": 0.05}, progress_callback=progress
        )
        assert observed.structured_content == stopped
        assert notifications == ["cancel_requested"]

        media.inspect_hook = None
        with control_session_factory()() as session:
            assert (
                tick(session, "replacement-fixture-worker", executors={media.name: media}, runner=media)
                == run_id
            )
            assert session.get(ResourceLock, lock_id).released_at is not None
            assert (
                sum(event.event_type == "task.stop_requested" for event in list_events(session, run_id)) == 1
            )
        assert media.starts == media.cancels == 1
        finished = (await sdk.call_tool("get_status", operation)).structured_content
        assert finished["status"] == "canceled" and finished["terminal"] and finished["artifacts"] == []


@pytest.fixture
def oversized_png(tmp_path):
    import random

    from PIL import Image

    source = tmp_path / "wide-envelope.png"
    size = (512, 600)
    pixels = random.Random(131).randbytes(size[0] * size[1] * 3)
    Image.frombytes("RGB", size, pixels).save(source)
    assert 768 * 1024 < source.stat().st_size < 1024 * 1024
    return source


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["native", "preview", "recheck"])
async def test_inline_artifact_read_deadline_keeps_library_and_downloads_available(
    tmp_path, oversized_png, monkeypatch, stage
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from threading import Event

    import httpx2
    from app import mcp_limits, mcp_protocol, mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["artifacts"])
    if stage == "preview":
        source = oversized_png
    else:
        source = tmp_path / "inline-fixture.png"
        source.write_bytes(png())
    original = source.read_bytes()
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=source,
            artifact_type="image",
            mime_type="image/png",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id
        expected_path = artifact.thumbnail_relative_path if stage == "preview" else artifact.relative_path
        session.commit()

    entered, release = Event(), Event()
    requests = []
    inline_file = mcp_transfer._bounded_file
    scoped_call = mcp_protocol.scoped_call

    def wait_on_read():
        requests.append(stage)
        entered.set()
        assert release.wait(5), "The fixture did not release its artifact worker"

    def held_file(path):
        if path.as_posix().endswith(expected_path):
            wait_on_read()
        return inline_file(path)

    def held_recheck(request, tool, args):
        if tool is TOOLS["get_artifact"] and args.delivery == "download":
            wait_on_read()
        return scoped_call(request, tool, args)

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        admission = app.state.mcp_admission
        arguments = {"artifact_id": artifact_id}
        with monkeypatch.context() as fixture:
            fixture.setattr(mcp_limits, "MAX_INFLIGHT_ARTIFACT_READS", 1, raising=False)
            fixture.setattr(mcp_protocol, "ARTIFACT_READ_TIMEOUT", 0.4, raising=False)
            if stage == "recheck":
                fixture.setattr(mcp_protocol, "scoped_call", held_recheck)
            else:
                fixture.setattr(mcp_transfer, "_bounded_file", held_file)
            pending = asyncio.create_task(sdk.call_tool("get_artifact", arguments))
            try:
                assert await asyncio.to_thread(entered.wait, 3), "The fixture did not reach artifact delivery"
                delayed = await asyncio.wait_for(asyncio.shield(pending), 2)
                assert delayed.is_error and delayed.structured_content["status_code"] == 503
                assert all(isinstance(part, types.TextContent) for part in delayed.content)
                assert len(admission.artifact_reads) == 1
                busy = await sdk.call_tool("get_artifact", arguments)
                assert busy.is_error and busy.structured_content["status_code"] == 503
                assert requests == [stage]
                listing = await sdk.call_tool("list_artifacts", {"kind": "image"})
                assert not listing.is_error, listing.structured_content
                [item] = listing.structured_content["artifacts"]
                assert item["id"] == artifact_id and item["sha256"] == hashlib.sha256(original).hexdigest()
                original_reply = await http.get(f"{endpoint}/artifacts/{artifact_id}")
                assert original_reply.status_code == 200 and original_reply.content == original
            finally:
                release.set()
                await asyncio.gather(pending, return_exceptions=True)
                async with asyncio.timeout(3):
                    while getattr(admission, "artifact_reads", ()):
                        await asyncio.sleep(0.01)

        assert not admission.artifact_reads
        result = await sdk.call_tool("get_artifact", arguments)
        assert not result.is_error, result.structured_content
        [image] = [part for part in result.content if isinstance(part, types.ImageContent)]
        if stage == "preview":
            assert image.mime_type == "image/jpeg" and result.structured_content["embedded"] == "preview"
        else:
            assert base64.b64decode(image.data) == original
        assert result.structured_content["sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.asyncio
async def test_artifact_delivery_preserves_published_files_without_metadata_objects(tmp_path):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app.artifacts import register_file
    from app.db import control_session_factory
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator, profile="custom", capabilities=["artifacts"])
    original = png()
    source = tmp_path / "source.png"
    source.write_bytes(original)
    with control_session_factory()() as session:
        published = {}
        for label, saved in {"null": None, "array": ["legacy"], "string": "legacy"}.items():
            row = register_file(
                session,
                source=source,
                artifact_type="image",
                mime_type="image/png",
                original_filename=f"{label}.png",
                run_id=None,
            )
            row.metadata_json = saved
            published[row.id] = label
        withheld = register_file(
            session,
            source=source,
            artifact_type="image",
            mime_type="image/png",
            original_filename="internal.png",
            run_id=None,
            metadata={"internal_media": True},
        ).id
        session.commit()

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        # Direct original downloads already use the same published Library records.
        existing = await http.get(f"{endpoint}/artifacts/{next(iter(published))}")
        assert existing.raise_for_status().content == original
        listing = await sdk.call_tool("list_artifacts", {"kind": "image"})
        assert not listing.is_error, listing.structured_content
        entries = {item["id"]: item for item in listing.structured_content["artifacts"]}
        assert entries.keys() == published.keys()
        for artifact_id, label in published.items():
            entry = entries[artifact_id]
            assert entry["filename"] == f"{label}.png"
            assert entry["dimensions"] is None and entry["duration_seconds"] is None
            assert not entry["partial"]
            detail = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
            assert not detail.is_error, detail.structured_content
            assert detail.structured_content == {**entry, "embedded": "original"}
            [image] = [part for part in detail.content if isinstance(part, types.ImageContent)]
            assert image.mime_type == "image/png" and base64.b64decode(image.data) == original
        denied = await sdk.call_tool("get_artifact", {"artifact_id": withheld})
        assert denied.is_error and denied.structured_content["status_code"] == 404
        assert (await http.get(f"{endpoint}/artifacts/{withheld}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["inline", "download"])
async def test_artifact_file_check_reports_unavailable_for_both_delivery_paths(
    tmp_path, monkeypatch, delivery
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.artifacts import register_file
    from app.config import get_settings
    from app.db import control_session_factory
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    source = tmp_path / "source.png"
    source.write_bytes(png())
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=source,
            artifact_type="image",
            mime_type="image/png",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id
        stored = get_settings().data_dir.resolve() / artifact.relative_path
        session.commit()

    is_file = Path.is_file

    def unavailable(path):
        if path == stored:
            raise PermissionError("Fixture storage is unavailable")
        return is_file(path)

    endpoint = "http://127.0.0.1:8765/mcp"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        with monkeypatch.context() as patch:
            patch.setattr(Path, "is_file", unavailable)
            if delivery == "inline":
                response = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
                assert response.is_error
                assert response.structured_content == {
                    "error": "Artifact file is unavailable",
                    "status_code": 404,
                }
            else:
                response = await http.get(f"{endpoint}/artifacts/{artifact_id}")
                assert response.status_code == 404
                assert response.json() == {"detail": "Artifact file is unavailable"}
                assert response.headers["x-request-id"]
        original = await http.get(f"{endpoint}/artifacts/{artifact_id}")
        assert original.raise_for_status().content == source.read_bytes()


@pytest.mark.asyncio
async def test_parallel_authenticated_ranges_share_original_verification(oversized_png, monkeypatch):
    from threading import Event, Lock

    import httpx
    from app import mcp_http, mcp_transfer
    from app.artifacts import register_file
    from app.config import get_settings
    from app.mcp_operations import integration_session

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["artifacts"])["token"]
    other_file = oversized_png.with_name("parallel-note.txt")
    other_file.write_bytes(b"A separate fixture file\n")
    with integration_session(app, token, write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=oversized_png,
            artifact_type="image",
            mime_type="image/png",
            original_filename=oversized_png.name,
            run_id=None,
        )
        other = register_file(
            session,
            source=other_file,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=other_file.name,
            run_id=None,
        )
        path = get_settings().data_dir / artifact.relative_path
        identity, sha256, other_id = artifact.id, artifact.sha256, other.id

    first_hash_started, release_first_hash, second_request_started = Event(), Event(), Event()
    check_lock, checks = Lock(), []
    verify = mcp_transfer.verify_artifact_file
    original = mcp_http.original
    split = oversized_png.stat().st_size // 2
    suffix = f"bytes={split}-"

    def pause_first_verification(incoming, *args):
        if incoming == path:
            with check_lock:
                checks.append(incoming)
                first = len(checks) == 1
            if first:
                first_hash_started.set()
                assert release_first_hash.wait(8), "The test did not release the original verification"
        return verify(incoming, *args)

    def observe_original(request):
        if request.headers.get("range") == suffix:
            second_request_started.set()
        return original(request)

    monkeypatch.setattr(mcp_transfer, "verify_artifact_file", pause_first_verification)
    monkeypatch.setattr(mcp_http, "original", observe_original)
    endpoint = "http://127.0.0.1:8765/mcp/artifacts"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
    ):
        url = f"{endpoint}/{identity}"
        transfers = [asyncio.create_task(http.get(url, headers={"Range": f"bytes=0-{split - 1}"}))]
        try:
            assert await asyncio.to_thread(first_hash_started.wait, 3)
            second = asyncio.create_task(http.get(url, headers={"Range": suffix}))
            transfers.append(second)
            assert await asyncio.to_thread(second_request_started.wait, 3)
            separate = await asyncio.wait_for(http.head(f"{endpoint}/{other_id}"), timeout=3)
            assert separate.status_code == 200
            await asyncio.wait({second}, timeout=0.25)
        finally:
            release_first_hash.set()
            responses = await asyncio.gather(*transfers)

    assert checks == [path]
    assert all(response.status_code == 206 for response in responses)
    assert all(response.headers["etag"] == f'"{sha256}"' for response in responses)
    complete = b"".join(response.content for response in responses)
    assert complete == oversized_png.read_bytes()
    assert hashlib.sha256(complete).hexdigest() == sha256


@pytest.mark.asyncio
async def test_standards_client_continues_library_listing_after_artifacts_change(tmp_path):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from datetime import timedelta

    import httpx2
    from app.artifacts import register_file
    from app.db import utcnow
    from app.mcp_operations import integration_session
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["artifacts"])
    source = tmp_path / "library-cursor.png"
    original = png()
    source.write_bytes(original)
    note = tmp_path / "library-cursor.txt"
    note.write_text("A separate Library file.")
    now = utcnow() - timedelta(minutes=5)
    with integration_session(app, grant["token"], write=True) as (session, _, _):
        artifacts = [
            register_file(
                session,
                source=source,
                artifact_type="image",
                mime_type="image/png",
                original_filename=f"fixture-{index}.png",
                run_id=None,
            )
            for index in range(5)
        ]
        for artifact in artifacts[:-1]:
            artifact.created_at = now
        artifacts[-1].created_at = now - timedelta(minutes=1)
        ordered = [*sorted(artifact.id for artifact in artifacts[:-1]), artifacts[-1].id]
        document = register_file(
            session,
            source=note,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=note.name,
            run_id=None,
        )
        document.created_at = now - timedelta(seconds=1)

    endpoint = "http://127.0.0.1:8765/mcp"
    query = {"kind": "image", "limit": 2}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client(endpoint, http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        first = (await sdk.call_tool("list_artifacts", query)).structured_content
        assert [item["id"] for item in first["artifacts"]] == ordered[:2]
        assert first["next_offset"] == 2
        for artifact_id in ordered[:2]:
            client.request(
                "DELETE", f"/api/artifacts/{artifact_id}", json={"expected_updated_at": None}
            ).raise_for_status()
        client.post(
            "/api/images/uploads", files={"file": ("newer.png", original, "image/png")}
        ).raise_for_status()

        shifted = (
            await sdk.call_tool("list_artifacts", {**query, "offset": first["next_offset"]})
        ).structured_content
        assert [item["id"] for item in shifted["artifacts"]] == ordered[3:]

        cursor = first["next_before"]
        assert cursor == {"before": now.isoformat(), "before_id": ordered[1]}
        continued = await sdk.call_tool("list_artifacts", {**query, **cursor})
        assert not continued.is_error, continued.structured_content
        second = continued.structured_content
        assert [item["id"] for item in second["artifacts"]] == ordered[2:4]
        assert second["next_offset"] is None
        third = (await sdk.call_tool("list_artifacts", {**query, **second["next_before"]})).structured_content
        assert [item["id"] for item in third["artifacts"]] == ordered[4:]
        assert third["next_before"] is None and third["next_offset"] is None

        recovered = second["artifacts"][0]
        assert recovered["dimensions"] == {"width": 64, "height": 48}
        assert recovered["sha256"] == hashlib.sha256(original).hexdigest()
        assert (await http.get(recovered["download_url"])).raise_for_status().content == original
        for invalid in ({"before": cursor["before"]}, {**cursor, "offset": 1}):
            response = await sdk.call_tool("list_artifacts", {**query, **invalid})
            assert response.is_error and response.structured_content["status_code"] == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("name_length", [2400, 3600], ids=["text-budget", "structured-budget"])
async def test_standards_client_pages_library_metadata_within_the_event_budget(tmp_path, name_length):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from app.artifacts import register_file
    from app.db import utcnow
    from app.mcp_operations import integration_session
    from app.mcp_protocol import fits_event
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(browser_client, profile="custom", capabilities=["artifacts"])["token"]
    source = tmp_path / "library-metadata.txt"
    contents = b"A recovered Library original.\n"
    source.write_bytes(contents)
    now = utcnow()
    filenames = {}
    with integration_session(app, token, write=True) as (session, _, _):
        for index in range(72):
            # Older records can hold display names longer than the current upload limit.
            filename = f"Archive {index} " + "\U0001f4c4" * name_length + ".txt"
            artifact = register_file(
                session,
                source=source,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=filename,
                run_id=None,
            )
            artifact.created_at = now
            filenames[artifact.id] = filename

    async def page(sdk, **position):
        response = await sdk.call_tool("list_artifacts", {"kind": "text", "limit": 100, **position})
        assert not response.is_error and fits_event(response)
        structured = response.structured_content
        assert "artifacts" in structured, "The structured event omitted the Library metadata page"
        text = json.loads(response.content[0].text)
        assert "artifacts" in text, "The text event omitted the Library metadata page"
        assert text == structured
        assert "details_truncated" not in structured
        for item in structured["artifacts"]:
            assert item["filename"] == filenames[item["id"]]
        return structured, [item["id"] for item in structured["artifacts"]]

    endpoint = "http://127.0.0.1:8765/mcp"
    ordered = sorted(filenames)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
    ):
        async with (
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            first, found = await page(sdk)
            assert 0 < len(found) < len(ordered) and found == ordered[: len(found)]
            assert first["next_offset"] == len(found)
            cursor = first["next_before"]
            assert cursor == {"before": now.isoformat(), "before_id": found[-1]}
            _, offset_page = await page(sdk, offset=first["next_offset"])
            assert offset_page and offset_page == ordered[len(found) : len(found) + len(offset_page)]

        browser_client.request(
            "DELETE", f"/api/artifacts/{found[-1]}", json={"expected_updated_at": None}
        ).raise_for_status()
        async with (
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=6) as sdk,
        ):
            await sdk.discover()
            for _ in ordered:
                continued, items = await page(sdk, **cursor)
                assert items and continued["next_offset"] is None
                found.extend(items)
                cursor = continued["next_before"]
                if cursor is None:
                    artifact = continued["artifacts"][-1]
                    break
            else:
                pytest.fail("The Library cursor did not reach the end")
            assert found == ordered
            assert artifact["sha256"] == hashlib.sha256(contents).hexdigest()
            assert (await http.get(artifact["download_url"])).raise_for_status().content == contents


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "kind"), [("rotate", "image"), ("revoke", "document"), ("trash", "preview")]
)
async def test_inline_artifact_rechecks_access_after_read(tmp_path, monkeypatch, request, change, kind):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from contextlib import asynccontextmanager
    from threading import Event

    import httpx2
    from app import mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from PIL import Image

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    credential = f"{CREDENTIALS}/{grant['credential']['id']}"
    endpoint = "http://127.0.0.1:8765/mcp"
    if kind == "document":
        source = tmp_path / "greeting.txt"
        source.write_text("Synthetic embedded document.\n", encoding="utf-8")
        artifact_type, mime = "text", "text/plain"
    else:
        if kind == "preview":
            source = request.getfixturevalue("oversized_png")
        else:
            source = tmp_path / "fixture.png"
            Image.new("RGB", (32, 32), "navy").save(source)
        artifact_type, mime = "image", "image/png"
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=source,
            artifact_type=artifact_type,
            mime_type=mime,
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id
        session.commit()
    args = {"artifact_id": artifact_id}
    library_path = f"/api/artifacts/{artifact_id}"
    read, release = Event(), Event()
    read_file = mcp_transfer._bounded_file

    def pause_after_read(path):
        data = read_file(path)
        read.set()
        assert release.wait(5), "Fixture did not release the inline file read"
        return data

    @asynccontextmanager
    async def connected(bearer):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {bearer}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (reader, writer),
            ClientSession(reader, writer, read_timeout_seconds=6) as sdk,
        ):
            await sdk.initialize()
            yield sdk

    async with app.router.lifespan_context(app):
        async with connected(token) as sdk, asyncio.timeout(12):
            with monkeypatch.context() as patch:
                patch.setattr(mcp_transfer, "_bounded_file", pause_after_read)
                pending = asyncio.create_task(sdk.call_tool("get_artifact", args))
                try:
                    assert await asyncio.to_thread(read.wait, 3)
                    if change == "rotate":
                        rotated = await asyncio.to_thread(operator.post, credential + "/rotate")
                        replacement = rotated.raise_for_status().json()["token"]
                    elif change == "revoke":
                        (await asyncio.to_thread(operator.delete, credential)).raise_for_status()
                        replacement = (await asyncio.to_thread(issue, operator))["token"]
                    else:
                        row = operator.get(library_path).raise_for_status().json()
                        trashed = (
                            operator.request(
                                "DELETE",
                                library_path,
                                json={"expected_updated_at": row["library_updated_at"]},
                            )
                            .raise_for_status()
                            .json()
                        )
                        replacement = token
                finally:
                    release.set()
                    denied = await pending

            assert denied.is_error
            assert denied.structured_content["status_code"] == (404 if change == "trash" else 401)
            assert set(denied.structured_content) == {"error", "status_code"}
            assert len(denied.content) == 1 and isinstance(denied.content[0], types.TextContent)
        if change == "trash":
            operator.post(
                library_path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
        async with connected(replacement) as sdk:
            current = await sdk.call_tool("get_artifact", args)
            assert not current.is_error and current.structured_content["id"] == artifact_id
            assert current.structured_content["embedded"] == ("preview" if kind == "preview" else "original")
            block_type = types.EmbeddedResource if kind == "document" else types.ImageContent
            assert any(isinstance(block, block_type) for block in current.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["verify", "open"])
@pytest.mark.parametrize(
    ("method", "cancel_request"),
    [
        pytest.param("GET", False, id="range-deadline"),
        pytest.param("HEAD", False, id="head-deadline"),
        pytest.param("GET", True, id="canceled-request"),
    ],
)
async def test_original_preparation_keeps_its_admission_slot(
    tmp_path, monkeypatch, stage, method, cancel_request
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from threading import Event

    import httpx2
    from app import mcp_http, mcp_transfer
    from app.artifacts import register_file
    from app.mcp_limits import Admission
    from app.mcp_operations import integration_session
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    source = tmp_path / "preparing-original.txt"
    original = b"An ordinary Library file for the verification fixture.\n"
    source.write_bytes(original)
    with integration_session(app, token, write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id

    budget = Admission(max_inflight=2)
    monkeypatch.setattr(app.state, "mcp_admission", budget)
    if not cancel_request:
        monkeypatch.setattr(mcp_http, "ARTIFACT_PREPARE_TIMEOUT", 0.1)
    entered, release = Event(), Event()
    checks = []
    opened = []
    verify = mcp_transfer.verify_artifact_file
    open_original = mcp_transfer._open_verified_original

    def stalled_verification(path, *args):
        checks.append(path)
        entered.set()
        assert release.wait(5), "Fixture did not release file verification"
        return verify(path, *args)

    def stalled_open(path, observed):
        source = open_original(path, observed)
        opened.append(source)
        checks.append(path)
        entered.set()
        try:
            assert release.wait(5), "Fixture did not release the opened descriptor"
        except BaseException:
            source.close()
            raise
        return source

    if stage == "verify":
        monkeypatch.setattr(mcp_transfer, "verify_artifact_file", stalled_verification)
    else:
        monkeypatch.setattr(mcp_transfer, "_open_verified_original", stalled_open)
    origin = "http://127.0.0.1:8765"
    url = f"{origin}/mcp/artifacts/{artifact_id}"
    etag = f'"{hashlib.sha256(original).hexdigest()}"'
    range_headers = {"Range": "bytes=6-", "If-Range": etag}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client(origin + "/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        headers = range_headers if method == "GET" else {}
        pending = asyncio.create_task(http.request(method, url, headers=headers))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            if cancel_request:
                pending.cancel()
            done, _ = await asyncio.wait({pending}, timeout=1.5)
            assert pending in done, "Download preparation exceeded its response budget"
            if cancel_request:
                assert pending.cancelled()
            else:
                delayed = pending.result()
                assert delayed.status_code == 503 and delayed.headers["retry-after"] == "1"
                assert "etag" not in delayed.headers and "content-range" not in delayed.headers
                diagnostic = operator.get(SETTINGS).raise_for_status().json()["recent_requests"]
                recent = diagnostic[grant["credential"]["id"]]
                assert (recent["request_id"], recent["http_status"]) == (delayed.headers["x-request-id"], 503)
            assert budget.total_downloads == 1
            another = await http.get(url)
            assert another.status_code == 429 and len(checks) == 1
            await sdk.initialize()
            link = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id, "delivery": "download"})
            assert not link.is_error and link.structured_content["download_url"] == url
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)

        async with asyncio.timeout(3):
            while budget.total_downloads:
                await asyncio.sleep(0.01)
        assert budget.total_active == 0
        if stage == "open":
            [abandoned] = opened
            assert abandoned.closed
        resumed = await http.get(url, headers=range_headers)
        assert resumed.status_code == 206 and resumed.headers["etag"] == etag
        assert resumed.headers["content-range"] == f"bytes 6-{len(original) - 1}/{len(original)}"
        assert resumed.content == original[6:]
        assert len(checks) == (1 if stage == "verify" else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, range_header",
    [("GET", None), ("GET", "bytes=6-"), ("HEAD", None), ("GET", "bytes=0-4,10-16")],
    ids=["full", "range", "head", "multipart"],
)
async def test_original_rejects_replacement_between_verification_and_open(
    tmp_path, monkeypatch, method, range_header
):
    from email import policy
    from email.parser import BytesParser
    from threading import Event

    import httpx2
    from app.artifacts import register_file
    from app.config import get_settings
    from app.mcp_operations import integration_session
    from app.mcp_transfer import ArtifactDownload

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator)["token"]
    source = tmp_path / "source.txt"
    data = b"First version of an isolated Library document.\n"
    source.write_bytes(data)
    with integration_session(app, token, write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        stored = get_settings().data_dir / artifact.relative_path
        url = f"http://127.0.0.1:8765/mcp/artifacts/{artifact.id}"
    replacement = stored.with_name("replacement-fixture.txt")
    replacement.write_bytes(data.replace(b"First", b"Other"))
    verified, release = Event(), Event()
    build_response = ArtifactDownload.response

    def pause_after_verification(download):
        response = build_response(download)
        verified.set()
        assert release.wait(5)
        return response

    async def pathsend_available(scope, receive, send):
        await app({**scope, "extensions": {"http.response.pathsend": {}}}, receive, send)

    headers = {"Range": range_header} if range_header else {}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=pathsend_available), headers={"Authorization": f"Bearer {token}"}
    ) as http:
        with monkeypatch.context() as patch:
            patch.setattr(ArtifactDownload, "response", pause_after_verification)
            pending = asyncio.create_task(http.request(method, url, headers=headers))
            try:
                assert await asyncio.to_thread(verified.wait, 3)
                replacement.replace(stored)
            finally:
                release.set()
                denied = await asyncio.wait_for(pending, timeout=5)

        assert denied.status_code == 409
        if method == "GET":
            assert denied.json() == {"detail": "Artifact bytes no longer match the Library record"}
        assert "etag" not in denied.headers and "content-range" not in denied.headers
        assert denied.headers["cache-control"] == "no-store" and denied.headers["x-request-id"]

        stored.write_bytes(data)
        restored = await http.request(method, url, headers=headers)
        assert restored.status_code == (206 if range_header else 200)
        assert restored.headers["etag"] == f'"{hashlib.sha256(data).hexdigest()}"'
        if range_header == "bytes=0-4,10-16":
            content_type = restored.headers["content-type"]
            message = BytesParser(policy=policy.default).parsebytes(
                f"Content-Type: {content_type}\r\n\r\n".encode() + restored.content
            )
            parts = list(message.iter_parts())
            assert [part["Content-Range"] for part in parts] == [
                f"bytes 0-4/{len(data)}",
                f"bytes 10-16/{len(data)}",
            ]
            assert [part.get_payload(decode=True) for part in parts] == [data[:5], data[10:17]]
        elif method == "GET":
            assert restored.content == (data[6:] if range_header else data)


@pytest.mark.parametrize(
    "range_header, status, body",
    [("items=0-1", 400, b"Only support bytes range"), ("bytes=1000-", 416, b"")],
    ids=["malformed", "unsatisfiable"],
)
def test_original_range_errors_keep_download_safeguards(tmp_path, range_header, status, body):
    from uuid import UUID

    from app.artifacts import register_file
    from app.mcp_operations import integration_session

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    source = tmp_path / "source.txt"
    data = b"Synthetic Library document.\n"
    source.write_bytes(data)
    with integration_session(app, grant["token"], write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        url = f"/mcp/artifacts/{artifact.id}"

    denied = browser().get(url, headers={"Range": range_header})
    assert denied.status_code == 401 and "content-range" not in denied.headers
    response = browser().get(
        url, headers={"Authorization": f"Bearer {grant['token']}", "Range": range_header}
    )
    assert response.status_code == status and response.content == body
    assert response.headers.get("content-range") == (f"bytes */{len(data)}" if status == 416 else None)
    assert "etag" not in response.headers and "content-disposition" not in response.headers
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert UUID(response.headers["x-request-id"]).version == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replace", "edit"])
@pytest.mark.parametrize("when", ["headers", "first-chunk"])
async def test_original_stops_when_its_file_changes_after_response_headers(tmp_path, caplog, change, when):
    import httpx2
    from app.artifacts import register_file
    from app.config import get_settings
    from app.mcp_operations import integration_session
    from starlette.responses import FileResponse

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    source = tmp_path / "source.txt"
    first_chunk = b"a" * FileResponse.chunk_size
    data = first_chunk + b"First version of an isolated Library document.\n"
    source.write_bytes(data)
    with integration_session(app, token, write=True) as (session, _, _):
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        stored = get_settings().data_dir / artifact.relative_path
        artifact_id = artifact.id
    updated = data.replace(b"First", b"Other")
    replacement = stored.with_name("replacement-fixture.txt")
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    captured = []
    changed = False

    async def change_after_headers(scope, receive, _send):
        async def send(message):
            nonlocal changed
            captured.append(message.copy())
            trigger = "http.response.start" if when == "headers" else "http.response.body"
            if message["type"] == trigger and not changed:
                changed = True
                if change == "replace":
                    replacement.write_bytes(updated)
                    replacement.replace(stored)
                else:
                    stored.write_bytes(updated)

        await app(scope, receive, send)
        raise httpx2.ReadError("Fixture original response ended early")

    headers = {"Authorization": f"Bearer {token}"}
    url = f"http://127.0.0.1:8765/mcp/artifacts/{artifact_id}"
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=change_after_headers), headers=headers) as http,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as retry,
    ):
        with pytest.raises(httpx2.ReadError, match="Fixture original response ended early"):
            await http.get(url)
        start, *body = captured
        assert start["type"] == "http.response.start" and start["status"] == 200
        if when == "headers":
            assert not body
        else:
            assert body == [{"type": "http.response.body", "body": first_chunk, "more_body": True}]
        correlation = dict(start["headers"])[b"x-request-id"].decode("ascii")
        [entry] = [
            record for record in caplog.records if record.message.startswith("mcp_artifact_interrupted ")
        ]
        assert json.loads(entry.message.partition(" ")[2]) == {
            "integration_id": grant["credential"]["id"],
            "correlation_id": correlation,
            "artifact_id": artifact_id,
            "reason": "original_changed",
        }

        assert (await retry.get(url)).status_code == 409
        stored.write_bytes(data)
        assert (await retry.get(url)).raise_for_status().content == data


@pytest.mark.asyncio
async def test_original_does_not_send_headers_when_final_authorization_stalls(tmp_path, monkeypatch):
    from threading import Event

    import httpx2
    from app import mcp_http, mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(operator)["token"]
    source = tmp_path / "verified.txt"
    data = b"Synthetic original for the final authorization deadline.\n"
    source.write_bytes(data)
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id
        session.commit()

    entered, release = Event(), Event()
    confirm, open_file = mcp_http.confirm_original, mcp_transfer._open_verified_original
    opened = []

    def pause_final_check(request, download):
        entered.set()
        assert release.wait(5), "Fixture did not release final authorization"
        return confirm(request, download)

    def track_open(path, observed):
        descriptor = open_file(path, observed)
        opened.append(descriptor)
        return descriptor

    headers = {"Authorization": f"Bearer {token}", "Range": "bytes=6-"}
    endpoint = f"http://127.0.0.1:8765/mcp/artifacts/{artifact_id}"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
    ):
        admission = app.state.mcp_admission
        with monkeypatch.context() as patch:
            patch.setattr(mcp_http, "ARTIFACT_AUTH_TIMEOUT", 0.1)
            patch.setattr(mcp_http, "confirm_original", pause_final_check)
            patch.setattr(mcp_transfer, "_open_verified_original", track_open)
            try:
                denied = await asyncio.wait_for(http.get(endpoint, headers=headers), timeout=3)
                assert entered.is_set() and denied.status_code == 503
                assert denied.headers["retry-after"] == "1"
                assert not {"etag", "content-range", "content-disposition"} & set(denied.headers)
                [descriptor] = opened
                assert descriptor.closed and admission.total_downloads == 0
                assert admission.authorizing == len(admission.authorization_checks) == 1
            finally:
                release.set()
                await asyncio.gather(*admission.authorization_checks)
        assert admission.authorizing == 0 and not admission.authorization_checks
        retried = await http.get(endpoint, headers=headers)
        assert retried.status_code == 206 and retried.content == data[6:]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "change", "method"),
    [
        ("verified", "rotate", "GET"),
        ("verified", "revoke", "GET"),
        ("verified", "trash", "GET"),
        ("opened", "rotate", "GET"),
        ("opened", "revoke", "HEAD"),
        ("opened", "trash", "GET"),
        ("opened", "disable", "HEAD"),
    ],
)
async def test_original_range_rechecks_access_after_file_verification(
    tmp_path, monkeypatch, phase, change, method
):
    from threading import Event

    import httpx2
    from app import mcp_transfer
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.mcp_transfer import ArtifactDownload

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    token = grant["token"]
    credential = f"{CREDENTIALS}/{grant['credential']['id']}"
    data = b"Synthetic verified original for a range transfer.\n"
    source = tmp_path / "verified.txt"
    source.write_bytes(data)
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=source,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=source.name,
            run_id=None,
        )
        artifact_id = artifact.id
        session.commit()
    endpoint = f"http://127.0.0.1:8765/mcp/artifacts/{artifact_id}"
    library_path = f"/api/artifacts/{artifact_id}"
    headers = {"Range": "bytes=6-", "If-Range": f'"{hashlib.sha256(data).hexdigest()}"'}
    verified, release = Event(), Event()
    response_for = ArtifactDownload.response
    open_original = mcp_transfer._open_verified_original
    opened = []

    def wait_for_change():
        verified.set()
        assert release.wait(5), "Fixture did not release the verified file response"

    def pause_after_verification(download):
        response = response_for(download)
        wait_for_change()
        return response

    def pause_after_open(path, observed):
        descriptor = open_original(path, observed)
        opened.append(descriptor)
        try:
            wait_for_change()
        except BaseException:
            descriptor.close()
            raise
        return descriptor

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
    ):
        with monkeypatch.context() as patch:
            if phase == "verified":
                patch.setattr(ArtifactDownload, "response", pause_after_verification)
            else:
                patch.setattr(mcp_transfer, "_open_verified_original", pause_after_open)
            pending = asyncio.create_task(
                http.request(method, endpoint, headers={**headers, "Authorization": f"Bearer {token}"})
            )
            try:
                assert await asyncio.to_thread(verified.wait, 3)
                if change == "rotate":
                    rotated = await asyncio.to_thread(operator.post, credential + "/rotate")
                    replacement = rotated.raise_for_status().json()["token"]
                elif change == "revoke":
                    (await asyncio.to_thread(operator.delete, credential)).raise_for_status()
                    replacement = (await asyncio.to_thread(issue, operator))["token"]
                elif change == "disable":
                    (
                        await asyncio.to_thread(operator.put, SETTINGS, json={"enabled": False})
                    ).raise_for_status()
                    replacement = token
                else:
                    row = operator.get(library_path).raise_for_status().json()
                    trashed = (
                        operator.request(
                            "DELETE", library_path, json={"expected_updated_at": row["library_updated_at"]}
                        )
                        .raise_for_status()
                        .json()
                    )
                    replacement = token
            finally:
                release.set()
                denied = await pending

        assert denied.status_code == (404 if change == "trash" else 401)
        assert not {"content-range", "etag", "content-disposition"} & set(denied.headers)
        assert denied.headers["cache-control"] == "no-store" and denied.headers["x-request-id"]
        if method == "HEAD":
            assert denied.content == b""
        if phase == "opened":
            [descriptor] = opened
            assert descriptor.closed
        if change == "trash":
            operator.post(
                library_path + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()
        else:
            assert denied.headers["www-authenticate"].startswith("Bearer")
        if change == "disable":
            (await asyncio.to_thread(operator.put, SETTINGS, json={"enabled": True})).raise_for_status()
        resume_headers = {**headers, "Authorization": f"Bearer {replacement}"}
        resumed = await http.request(method, endpoint, headers=resume_headers)
        assert resumed.status_code == 206 and resumed.content == (data[6:] if method == "GET" else b"")
        assert resumed.headers["content-range"] == f"bytes 6-{len(data) - 1}/{len(data)}"
        assert resumed.headers["etag"] == headers["If-Range"]


@pytest.mark.parametrize(
    ("image_format", "size"), [("PNG", (48, 36)), ("JPEG", (481, 36))], ids=["png", "oversized-jpeg"]
)
@pytest.mark.asyncio
async def test_standards_client_uses_original_when_cached_preview_is_unsuitable(
    oversized_png, image_format, size
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app.artifacts import register_file
    from app.config import get_settings
    from app.db import control_session_factory
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client
    from PIL import Image

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    with control_session_factory()() as session:
        artifact = register_file(
            session,
            source=oversized_png,
            artifact_type="image",
            mime_type="image/png",
            original_filename=oversized_png.name,
            run_id=None,
        )
        args = {"artifact_id": artifact.id}
        thumbnail = get_settings().data_dir / artifact.thumbnail_relative_path
        session.commit()

    expected = thumbnail.read_bytes()
    Image.new("RGB", size, "magenta").save(thumbnail, format=image_format)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=5) as sdk,
    ):
        await sdk.initialize()
        result = await sdk.call_tool("get_artifact", args)
        assert not result.is_error
        assert [item.type for item in result.content] == ["text"]
        metadata = result.structured_content
        assert "embedded" not in metadata and metadata["delivery"] == ["authenticated_download"]
        original = (await http.get(metadata["download_url"])).raise_for_status().content
        assert original == oversized_png.read_bytes()
        assert hashlib.sha256(original).hexdigest() == metadata["sha256"]

        thumbnail.write_bytes(expected)
        recovered = await sdk.call_tool("get_artifact", args)
        assert not recovered.is_error and recovered.structured_content["embedded"] == "preview"
        [image] = [item for item in recovered.content if isinstance(item, types.ImageContent)]
        assert image.mime_type == "image/jpeg" and base64.b64decode(image.data) == expected


@pytest.mark.asyncio
async def test_standards_client_can_receive_a_bounded_preview_and_download_the_original(
    oversized_png, monkeypatch, caplog
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64

    import httpx2
    from app import mcp_protocol, mcp_transfer
    from app.artifacts import register_file
    from app.config import get_settings
    from app.mcp_operations import integration_session
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    checks = []
    verify = mcp_transfer.verify_artifact_file

    def observe_hash(path, *args):
        checks.append(path)
        return verify(path, *args)

    monkeypatch.setattr(mcp_transfer, "verify_artifact_file", observe_hash)
    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(browser_client, profile="extended")
    source = oversized_png
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=3) as sdk,
    ):
        await sdk.initialize()
        probe = await asyncio.wait_for(
            http.get("http://127.0.0.1:8765/mcp", headers={"Accept": "text/event-stream"}), timeout=1
        )
        assert probe.status_code == 405
        assert probe.headers["allow"] == "POST"
        accepted = await sdk.call_tool(
            "chat", {"message": "Make a large fixture image", "preferences": {"model": "fixture"}}
        )
        operation = accepted.structured_content
        assert operation["status"] == "queued"
        with integration_session(app, grant["token"], write=True) as (session, _, _):
            artifact = register_file(
                session,
                source=source,
                artifact_type="image",
                mime_type="image/png",
                original_filename=source.name,
                run_id=operation["run_ids"][0],
            )
            artifact_id = artifact.id
            stored_file = get_settings().data_dir / artifact.relative_path
        result = await sdk.call_tool("get_artifact", {"artifact_id": artifact_id})
        assert result.structured_content["embedded"] == "preview"
        assert result.structured_content["delivery"] == ["authenticated_download", "native_preview"]
        listing = await sdk.call_tool("list_artifacts", {"kind": "image"})
        [listed] = listing.structured_content["artifacts"]
        assert listed == {key: value for key, value in result.structured_content.items() if key != "embedded"}
        assert listed["operation_id"] == operation["operation_id"]
        assert listed["conversation_id"] == operation["conversation_id"]
        [image] = [item for item in result.content if isinstance(item, types.ImageContent)]
        assert image.mime_type == "image/jpeg"
        assert len(base64.b64decode(image.data)) < source.stat().st_size

        args = {"artifact_id": artifact_id}
        full_size = len(result.model_dump_json(by_alias=True, exclude_unset=True).encode())
        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
            compact = await sdk.call_tool("get_artifact", args)
            assert mcp_protocol.fits_event(compact)
        assert compact.content[1:] == [image]
        receipt = json.loads(compact.content[0].text)
        for key in ("id", "embedded", "size_bytes", "sha256", "download_url"):
            assert receipt[key] == result.structured_content[key]

        with monkeypatch.context() as patch:
            patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 16 * 1024)
            download_only = await sdk.call_tool("get_artifact", args)
        assert [part.type for part in download_only.content] == ["text"]
        download_receipt = json.loads(download_only.content[0].text)
        assert "embedded" not in download_receipt
        assert "embedded" not in download_only.structured_content
        assert all(
            download_receipt[field] == result.structured_content[field]
            for field in ("id", "download_url", "size_bytes", "sha256")
        )
        original = await http.get(download_receipt["download_url"])
        original.raise_for_status()
        assert original.content == source.read_bytes()
        download_url = result.structured_content["download_url"]
        etag = original.headers["etag"]
        assert etag.startswith('"') and etag.endswith('"')
        part = await http.get(download_url, headers={"Range": "bytes=0-15"})
        assert part.status_code == 206 and part.content == original.content[:16]
        replacement = await http.get(download_url, headers={"Range": "bytes=16-", "If-Range": '"stale"'})
        assert replacement.status_code == 200 and replacement.content == original.content
        suffix = await http.get(download_url, headers={"Range": "bytes=16-", "If-Range": etag})
        assert suffix.status_code == 206 and suffix.headers["etag"] == etag
        size_bytes = result.structured_content["size_bytes"]
        assert suffix.headers["content-range"] == f"bytes 16-{size_bytes - 1}/{size_bytes}"
        assert part.content + suffix.content == original.content
        assert (
            hashlib.sha256(part.content + suffix.content).hexdigest() == result.structured_content["sha256"]
        )
        assert checks == [stored_file]
        diagnostics = browser_client.get(SETTINGS).raise_for_status().json()["recent_requests"]
        contact = diagnostics[grant["credential"]["id"]]
        assert contact["request_id"] == suffix.headers["x-request-id"]
        assert (contact["http_status"], contact["surface"]) == (206, "artifact")

        # Change the isolated Library original after a successful full and ranged read.
        stored_file.write_bytes(original.content[:-1] + bytes([original.content[-1] ^ 1]))
        changed = await http.get(download_url, headers={"Range": "bytes=16-", "If-Range": etag})
        assert changed.status_code == 409
        assert changed.json() == {"detail": "Artifact bytes no longer match the Library record"}
        contact = (
            browser_client.get(SETTINGS)
            .raise_for_status()
            .json()["recent_requests"][grant["credential"]["id"]]
        )
        assert (contact["request_id"], contact["http_status"]) == (changed.headers["x-request-id"], 409)
        changed_head = await http.head(download_url)
        assert changed_head.status_code == 409

        stored_file.write_bytes(original.content)
        restored = await http.get(download_url, headers={"Range": "bytes=16-", "If-Range": etag})
        assert restored.status_code == 206 and restored.content == original.content[16:]
        assert restored.headers["etag"] == etag == f'"{result.structured_content["sha256"]}"'

    responses = [original, part, replacement, suffix, changed, changed_head, restored]
    traces = [
        json.loads(entry.message.split(" ", 1)[1])
        for entry in caplog.records
        if entry.name == "uvicorn.error.mcp" and entry.message.startswith("mcp_artifact_response ")
    ]
    assert len(traces) == len(responses)
    for trace, response in zip(traces, responses, strict=True):
        assert trace.pop("elapsed_ms") >= 0
        assert trace == {
            "integration_id": grant["credential"]["id"],
            "correlation_id": response.headers["x-request-id"],
            "artifact_id": artifact_id,
            "method": response.request.method,
            "status_code": response.status_code,
        }


def configure_installed_hermes(tmp_path, monkeypatch, token):
    profile = tmp_path / "hermes-profile"
    for setting, directory in (
        ("HERMES_HOME", profile),
        ("HERMES_MANAGED_DIR", tmp_path / "hermes-managed"),
        ("HERMES_BUNDLED_PLUGINS", tmp_path / "hermes-bundled-plugins"),
    ):
        directory.mkdir(mode=0o700)
        monkeypatch.setenv(setting, str(directory))
    monkeypatch.setenv("HERMES_CONFIG_BACKEND", "file")
    monkeypatch.delenv("HERMES_ENABLE_PROJECT_PLUGINS", raising=False)
    from tools import mcp_tool, mcp_tool_config, mcp_tool_transport

    monkeypatch.setenv("AI_STATION_MCP_TOKEN", token)
    (profile / "config.yaml").write_text(
        """
mcp_servers:
  ai_station:
    url: "http://127.0.0.1:8765/mcp"
    headers:
      Authorization: "Bearer ${AI_STATION_MCP_TOKEN}"
    tools:
      include: [chat, generate_speech, create_document, get_status, get_artifact, upload_artifact]
    connect_timeout: 3
""",
        encoding="utf-8",
    )
    config = mcp_tool_config._load_mcp_config()["ai_station"]
    original_factory = mcp_tool_transport._make_redirect_header_stripper

    def asgi_client_factory(httpx_module, url, **settings):
        builder = original_factory(httpx_module, url, **settings)

        def build_client(**kwargs):
            kwargs.pop("mounts", None)
            limit = mcp_tool_transport._make_mcp_body_cap_transport
            kwargs["transport"] = limit(httpx_module, httpx_module.ASGITransport(app=app))
            return builder(**kwargs)

        return build_client

    monkeypatch.setattr(mcp_tool_transport, "_make_redirect_header_stripper", asgi_client_factory)
    return mcp_tool.MCPServerTask, config, profile


@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
def test_installed_hermes_client_uses_only_the_fixture_configuration(tmp_path, monkeypatch):
    inherited = tmp_path / "inherited-hermes-managed"
    inherited.mkdir(mode=0o700)
    marker = "AI_STATION_TEST_HERMES_MANAGED_MARKER"
    (inherited / ".env").write_text(f"{marker}=inherited\n", encoding="utf-8")
    monkeypatch.setenv(marker, "fixture")
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(inherited))

    _, config, _ = configure_installed_hermes(tmp_path, monkeypatch, "fixture-token")
    assert config["url"] == "http://127.0.0.1:8765/mcp"
    assert os.environ[marker] == "fixture"


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
@pytest.mark.parametrize(
    "interruption",
    [None, "end", "restart", "close"],
    ids=["normal", "disconnect-after-original", "restart-during-range", "close-before-resume"],
)
async def test_installed_hermes_stages_the_full_resolution_image(
    tmp_path, monkeypatch, oversized_png, interruption
):
    import base64
    import errno
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import httpx
    from app import mcp_protocol
    from mcp_artifact_download import download_original
    from PIL import Image
    from test_mcp_artifact_download import CloseInterruptedStream, InterruptedStream, connection_failure

    original = oversized_png.read_bytes()
    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, grant["token"])
    from gateway.platforms.base import BasePlatformAdapter, Platform, SendResult
    from tools.mcp_tool_handlers import _render_call_tool_result

    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            uploaded = await server.session.call_tool(
                "upload_artifact",
                {
                    "filename": oversized_png.name,
                    "kind": "image",
                    "data_base64": base64.b64encode(original).decode(),
                },
            )
            assert not uploaded.is_error, uploaded.structured_content
            args = {"artifact_id": uploaded.structured_content["id"]}
            full = await server.session.call_tool("get_artifact", args)
            full_size = len(full.model_dump_json(by_alias=True, exclude_unset=True).encode())
            with monkeypatch.context() as patch:
                patch.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                compact = await server.session.call_tool("get_artifact", args)
                assert mcp_protocol.fits_event(compact)

            images = []
            rendered = json.loads(_render_call_tool_result(compact, "ai_station", images, for_model=True))
            receipt = json.loads(rendered["result"].splitlines()[0])
            assert receipt["embedded"] == "preview"
            [preview] = map(Path, images)
            assert preview.resolve().is_relative_to(profile.resolve())
            with Image.open(preview) as image:
                assert image.format == "JPEG" and max(image.size) <= 480

            staging = profile / "ai-station-files"
            staging.mkdir(mode=0o700)
            download = {
                "endpoint": config["url"],
                "token": grant["token"],
                "directory": staging,
                "artifact_id": receipt["id"],
                "size_bytes": receipt["size_bytes"],
                "sha256": receipt["sha256"],
            }
            if interruption:
                resumes = interruption in {"restart", "close"}
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as upstream:
                    requests = []

                    async def interrupted_download(request):
                        requests.append(request)
                        assert request.headers["Authorization"] == f"Bearer {grant['token']}"
                        attempt = len(requests)
                        if resumes and attempt > 1:
                            assert request.headers["Range"] == "bytes=16-"
                            assert request.headers["If-Range"] == f'"{receipt["sha256"]}"'
                        if interruption == "restart" and attempt == 2:
                            connection_failure(
                                request,
                                ConnectionRefusedError(errno.ECONNREFUSED, "Fixture station restarting"),
                            )
                        response = (
                            await upstream.get(request.url, headers=request.headers)
                        ).raise_for_status()
                        if resumes and attempt > 1:
                            assert response.status_code == 206
                            return httpx.Response(206, headers=response.headers, content=response.content)
                        prefix = response.content[:16] if resumes else response.content
                        stream = CloseInterruptedStream if interruption == "close" else InterruptedStream
                        return httpx.Response(
                            response.status_code,
                            headers=response.headers,
                            stream=stream(prefix),
                        )

                    async with httpx.AsyncClient(
                        transport=httpx.MockTransport(interrupted_download)
                    ) as client:
                        original_path = await download_original(client, **download)
                    assert len(requests) == {"end": 1, "close": 2, "restart": 3}[interruption]
            else:
                original_path = await stage_download_via_asgi(**download)
            monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
            monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
            monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(staging))
            assert BasePlatformAdapter.validate_media_delivery_path(str(original_path)) == str(original_path)
            response = f"Original.\n[[as_document]]\nMEDIA:{original_path}"
            attachments, caption = BasePlatformAdapter.extract_media(response)
            assert attachments == [(str(original_path), False)] and caption == "Original."
            assert original_path.suffix == ".png" and original_path.read_bytes() == original
            sent = SendResult(success=True)
            adapter = SimpleNamespace(
                name="fixture", platform=Platform.WHATSAPP, send_document=AsyncMock(return_value=sent)
            )
            event = SimpleNamespace(source=SimpleNamespace(chat_id="fixture-chat"))
            deliveries = []
            await BasePlatformAdapter._deliver_media_attachments(
                adapter,
                event,
                attachments,
                [],
                force_document_attachments="[[as_document]]" in response,
                human_delay=0,
                metadata={},
                record_delivery=deliveries.append,
            )
            adapter.send_document.assert_awaited_once_with(
                chat_id="fixture-chat", file_path=str(original_path), metadata={}
            )
            assert deliveries == [sent]
        finally:
            await server.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
@pytest.mark.parametrize(
    ("container", "encoder", "suffix", "mime_type"),
    [
        ("mp4", "aac", ".m4a", "audio/mp4"),
        ("ogg", "libopus", ".ogg", "audio/ogg"),
        ("webm", "libopus", ".webm", "audio/webm"),
        ("flac", "flac", ".flac", "audio/flac"),
    ],
)
async def test_installed_hermes_stages_a_compressed_recording(
    tmp_path, monkeypatch, container, encoder, suffix, mime_type
):
    import base64

    import av
    from ai_station_runner.transcription_decode import decode

    source = tmp_path / f"microphone{suffix}"
    with av.open(str(source), mode="w", format=container) as output:
        stream = output.add_stream(encoder, rate=48_000)
        stream.layout = "mono"
        frame = av.AudioFrame(format="s16", layout="mono", samples=48_000)
        frame.sample_rate = 48_000
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in (*stream.encode(frame), *stream.encode(None)):
            output.mux(packet)
    original = source.read_bytes()
    pcm, decoded = decode(original)
    assert decoded["duration_seconds"] == pytest.approx(1, abs=0.04)
    assert decoded["sample_rate"] == 16000 and decoded["channels"] == 1
    assert len(pcm) == round(decoded["duration_seconds"] * 16000)

    operator = browser()
    operator.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    operator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(operator)
    task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, grant["token"])
    from gateway.platforms.base import BasePlatformAdapter

    staging = profile / "ai-station-files"
    staging.mkdir(mode=0o700)
    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
    monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(staging))

    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            uploaded = await server.session.call_tool(
                "upload_artifact",
                {
                    "filename": source.name,
                    "kind": "audio",
                    "data_base64": base64.b64encode(original).decode(),
                },
            )
            assert not uploaded.is_error, uploaded.structured_content
            payload = await server.session.call_tool(
                "get_artifact", {"artifact_id": uploaded.structured_content["id"]}
            )
            assert not payload.is_error, payload.structured_content
            assert [part.type for part in payload.content] == ["text"]
            artifact = payload.structured_content
            assert artifact["mime_type"] == mime_type and artifact["delivery"] == ["authenticated_download"]
            assert artifact["sha256"] == hashlib.sha256(original).hexdigest()
            downloaded = await stage_download_via_asgi(
                endpoint=config["url"],
                token=grant["token"],
                directory=staging,
                artifact_id=artifact["id"],
                size_bytes=artifact["size_bytes"],
                sha256=artifact["sha256"],
            )
            assert downloaded.suffix == suffix and downloaded.read_bytes() == original
            assert BasePlatformAdapter.validate_media_delivery_path(str(downloaded)) == str(downloaded)
            attachments, caption = BasePlatformAdapter.extract_media(f"Recording.\nMEDIA:{downloaded}")
            assert attachments == [(str(downloaded), False)] and caption == "Recording."
        finally:
            await server.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
@pytest.mark.parametrize("kind", ["image", "speech", "document", "video"])
async def test_installed_hermes_client_discovers_and_receives_an_attachment(
    tmp_path, monkeypatch, request, kind
):
    """Run the real Hermes client and station scheduler with ASGI and scripted inference."""

    browser_client = browser()
    browser_client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    browser_client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    if kind == "video":
        model = request.getfixturevalue("model")
        fixture = request.getfixturevalue("film_bridge")
        video_bytes = b"Synthetic video payload\n" * 65536
        fixture["final_film_bytes"] = video_bytes
        model["outcomes"] = [{"kind": "video", "count": 1, "description": "A ten-second cinematic video"}]
        model["decisions"] = [
            tool("video.generate", instruction="A cinematic dusk landscape", duration_seconds=10),
            finish(1),
        ]
        grant = issue(browser_client)
        specialist = "chat"
        arguments = {
            "message": "Generate a ten-second cinematic video.",
            "preferences": {"model": "test-model"},
            "idempotency_key": "hermes-ten-second-clip",
        }
    elif kind == "image":
        model = request.getfixturevalue("model")
        request.getfixturevalue("bridge")
        model["decisions"] = [tool("image.generate", instruction="Futuristic Warsaw at night"), finish(1)]
        grant = issue(browser_client)
        specialist = "chat"
        arguments = {
            "message": "Generate a photorealistic image of a futuristic Warsaw at night.",
            "preferences": {"model": "test-model"},
            "idempotency_key": "hermes-simulated-warsaw",
        }
    elif kind == "speech":
        request.getfixturevalue("audio_bridge")
        grant = issue(browser_client, profile="custom", capabilities=["audio", "artifacts"])
        specialist = "generate_speech"
        arguments = {
            "text": "Witaj z Warszawy",
            "reference_artifact_id": speech_reference(browser_client)["id"],
            "idempotency_key": "hermes-simulated-voice",
            # The Python 3.14 client harness has no matching NumPy build.
            # The Python 3.12 worker regression covers volume leveling.
            "level_volume": False,
        }
    else:
        grant = issue(browser_client, profile="custom", capabilities=["documents", "artifacts"])
        specialist = "create_document"
        arguments = {"filename": "warsaw-notes.md", "content": "# Łódź and Warsaw\n\nFixture notes.\n"}
    task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, grant["token"])
    from tools.mcp_tool_handlers import _render_call_tool_result

    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            assert {specialist, "get_artifact", "get_status"} <= {tool.name for tool in server._tools}
            accepted = await asyncio.wait_for(server.session.call_tool(specialist, arguments), timeout=5)
            if kind == "document":
                assert accepted.is_error is False
                artifact = accepted.structured_content
            else:
                assert accepted.structured_content["status"] == "queued"
                operation_id = accepted.structured_content["operation_id"]
                if kind == "video":
                    from app.db import control_session_factory
                    from app.engine import tick
                    from app.models import McpOperation, Run, Task
                    from sqlalchemy import func, select

                    await server.shutdown()
                    server = task("ai_station")
                    await asyncio.wait_for(server.start(config), timeout=10)
                    replay = await server.session.call_tool("chat", arguments)
                    assert replay.structured_content["operation_id"] == operation_id

                    def advance_video(completed_segments):
                        for _ in range(20):
                            with control_session_factory()() as session:
                                for task in session.scalars(select(Task)):
                                    plan = task.metadata_json.get("media_plan")
                                    if (
                                        plan
                                        and sum(
                                            session.get(Run, run_id).status == "succeeded"
                                            for run_id in plan["segment_run_ids"]
                                        )
                                        >= completed_segments
                                    ):
                                        return
                                assert tick(session, "hermes video test") is not None
                        pytest.fail("The canonical scheduler did not reach the requested fixture milestone")

                    await asyncio.to_thread(advance_video, 0)
                    poll = await server.session.call_tool("get_status", {"operation_id": operation_id})
                    assert (
                        not poll.structured_content["terminal"] and not poll.structured_content["artifacts"]
                    )
                    [planned] = poll.structured_content["media_jobs"]
                    assert planned["duration_seconds"] == 10
                    assert planned["completed_segments"] == 0 and planned["total_segments"] > 1
                    await asyncio.to_thread(advance_video, 1)
                    progressed = await server.session.call_tool("get_status", {"operation_id": operation_id})
                    assert not progressed.structured_content["terminal"]
                    assert not progressed.structured_content["artifacts"]
                    [active_job] = progressed.structured_content["media_jobs"]
                    assert active_job["completed_segments"] == 1
                    assert active_job["total_segments"] == planned["total_segments"]
                    assert "final_artifact_id" not in active_job
                await asyncio.to_thread(drain)
                finished = await server.session.call_tool("get_status", {"operation_id": operation_id})
                assert finished.structured_content["status"] == "succeeded", finished.structured_content[
                    "error"
                ]
                [artifact] = finished.structured_content["artifacts"]
                if kind == "video":
                    [job] = finished.structured_content["media_jobs"]
                    assert job["completed_segments"] == job["total_segments"] == planned["total_segments"]
                    assert job["final_artifact_id"] == artifact["id"] and artifact["duration_seconds"] == 10
                    with control_session_factory()() as session:
                        assert session.scalar(select(func.count()).select_from(McpOperation)) == 1
                        assert (
                            session.scalar(
                                select(func.count())
                                .select_from(Run)
                                .where(Run.executor_type == "assistant_controller")
                            )
                            == 1
                        )
            payload = await server.session.call_tool("get_artifact", {"artifact_id": artifact["id"]})
            images = []
            rendered = json.loads(_render_call_tool_result(payload, "ai_station", images))
            if kind == "video":
                from gateway.platforms.base import BasePlatformAdapter

                assert artifact["size_bytes"] > 1024 * 1024
                assert [block.type for block in payload.content] == ["text"]
                assert not images and "MEDIA:" not in rendered["result"]
                staging = profile / "ai-station-files"
                staging.mkdir(mode=0o700)
                downloaded = await stage_download_via_asgi(
                    endpoint=config["url"],
                    token=grant["token"],
                    directory=staging,
                    artifact_id=artifact["id"],
                    size_bytes=artifact["size_bytes"],
                    sha256=artifact["sha256"],
                )
                monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
                monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
                monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(staging))
                assert BasePlatformAdapter.validate_media_delivery_path(str(downloaded)) == str(downloaded)
                attachments, caption = BasePlatformAdapter.extract_media(
                    f"The film is ready.\nMEDIA:{downloaded}"
                )
                assert caption == "The film is ready." and attachments == [(str(downloaded), False)]
                assert downloaded.suffix == ".mp4" and downloaded.read_bytes() == video_bytes
                return
            marker = "[MCP resource saved to " if kind == "document" else "MEDIA:"
            [attachment] = [
                Path(line.removeprefix(marker).split(" (", 1)[0])
                for line in rendered["result"].splitlines()
                if line.startswith(marker)
            ]
            assert attachment.resolve().is_relative_to(profile.resolve())
            delivered = attachment.read_bytes()
            if kind == "image":
                assert images == [str(attachment)] and delivered == png()
            elif kind == "speech":
                assert images == [] and attachment.suffix == ".wav"
                assert [block.type for block in payload.content] == ["text", "audio"]
                assert artifact["mime_type"] == "audio/wav" and artifact["duration_seconds"] == pytest.approx(
                    0.2
                )
                headers = {"Authorization": f"Bearer {grant['token']}"}
                original = browser().get(artifact["download_url"], headers=headers).raise_for_status().content
                assert delivered.startswith(b"RIFF") and delivered == original
            else:
                assert images == [] and attachment.suffix == ".md"
                assert [block.type for block in payload.content] == ["text", "resource"]
                assert delivered == arguments["content"].encode()
            assert hashlib.sha256(delivered).hexdigest() == artifact["sha256"]
        finally:
            await server.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
async def test_installed_hermes_client_sees_the_selected_image_model_in_a_compact_receipt(
    tmp_path, monkeypatch, react_model
):
    from app import mcp_protocol, mcp_results
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run
    from sqlalchemy import select
    from test_image_models import registered

    with control_session_factory()() as session:
        model, checkpoint = registered(session)
        model.name = "LUSTIFY v10"
        model_id, checkpoint_path = model.id, checkpoint.host_path
        session.commit()
    react_model["immediate"] = [
        {"kind": "image", "description": "A picture of Warsaw", "reference_mode": "independent"}
    ]
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    task, config, _ = configure_installed_hermes(tmp_path, monkeypatch, issue(client)["token"])
    from tools.mcp_tool_handlers import _render_call_tool_result

    def reach_image_run():
        for _ in range(12):
            with control_session_factory()() as session:
                run = session.scalar(select(Run).where(Run.executor_type == "photo_pipe"))
                if run:
                    assert run.status == "queued"
                    return run.id
                assert tick(session, "Hermes image receipt fixture") is not None
        pytest.fail("The image Run did not reach the scheduler")

    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            accepted = await server.session.call_tool(
                "chat",
                {
                    "message": "Generate an image of Warsaw using LUSTIFY v10 with 768x1024 resolution and eight steps.",
                    "preferences": {"model": "test-model"},
                },
            )
            assert not accepted.is_error
            operation = {"operation_id": accepted.structured_content["operation_id"]}
            photo_id = await asyncio.to_thread(reach_image_run)
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", 8192)
                limits.setattr(mcp_results, "assistant_text", lambda *_: "Synthetic reply. " + "Ł" * 20_000)
                response = await server.session.call_tool("get_status", operation)
                assert mcp_protocol.fits_event(response)
            rendered = _render_call_tool_result(response, "ai_station", [], for_model=True)
            assert checkpoint_path not in rendered
            receipt = json.loads(json.loads(rendered)["result"].splitlines()[0])
            assert receipt["model"] == "test-model"
            assert receipt["media_models"] == [
                {
                    "run_id": photo_id,
                    "capability": "image.generate",
                    "model_id": model_id,
                    "model": "LUSTIFY v10",
                    "settings": {"width": 768, "height": 1024, "steps": 8},
                }
            ]
        finally:
            await server.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
async def test_installed_hermes_client_attaches_the_composed_soundtrack(tmp_path, monkeypatch, request):
    av = pytest.importorskip("av", reason="Requires the station's CPU media dependencies")
    request.getfixturevalue("sports_car_turn")
    request.getfixturevalue("cpu_film_bridge")

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, grant["token"])
    from app import mcp_protocol
    from gateway.platforms.base import BasePlatformAdapter
    from tools.mcp_tool_handlers import _render_call_tool_result

    staging = profile / "ai-station-files"
    staging.mkdir(mode=0o700)
    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
    monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(staging))
    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            queued = await server.session.call_tool(
                "chat", {"message": SPORTS_CAR_REQUEST, "preferences": {"model": "test-model"}}
            )
            assert queued.structured_content["status"] == "queued"
            operation = queued.structured_content["operation_id"]
            await asyncio.to_thread(drain)
            final = await server.session.call_tool("get_status", {"operation_id": operation})
            result = final.structured_content
            assert result["status"] == "succeeded", result["error"]
            [mix] = result["soundtrack_mixes"]
            full_size = len(final.model_dump_json(by_alias=True, exclude_unset=True).encode())
            with monkeypatch.context() as limits:
                limits.setattr(mcp_protocol, "MAX_TOOL_RESULT_BYTES", full_size - 32)
                compact = await server.session.call_tool("get_status", {"operation_id": operation})
                assert mcp_protocol.fits_event(compact)
            images = []
            rendered = json.loads(_render_call_tool_result(compact, "ai_station", images, for_model=True))
            model_receipt = json.loads(rendered["result"].splitlines()[0])
            assert not images and model_receipt["status"] == "succeeded"
            [model_mix] = model_receipt["soundtrack_mixes"]
            assert model_mix == mix
            files = [item["id"] for item in result["artifacts"]]
            assert mix["source_video_artifact_id"] in files and mix["soundtrack_artifact_id"] in files
            offset = files.index(mix["video_artifact_id"])
            page = await server.session.call_tool(
                "get_status", {"operation_id": operation, "artifact_offset": offset, "artifact_limit": 1}
            )
            assert [item["id"] for item in page.structured_content["artifacts"]] == [mix["video_artifact_id"]]
            assert page.structured_content["soundtrack_mixes"] == [mix]
            download = await server.session.call_tool(
                "get_artifact", {"artifact_id": model_mix["video_artifact_id"]}
            )
            assert not download.is_error and [block.type for block in download.content] == ["text"]
            metadata = download.structured_content
            assert metadata["operation_id"] == operation
            assert metadata["mime_type"] == "video/mp4"
            path = await stage_download_via_asgi(
                endpoint=config["url"],
                token=grant["token"],
                directory=staging,
                artifact_id=metadata["id"],
                size_bytes=metadata["size_bytes"],
                sha256=metadata["sha256"],
            )
            assert BasePlatformAdapter.validate_media_delivery_path(str(path)) == str(path)
            attachments, caption = BasePlatformAdapter.extract_media(f"The film is ready.\nMEDIA:{path}")
            assert caption == "The film is ready." and attachments == [(str(path), False)]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == metadata["sha256"]
            video_frames = audio_samples = 0
            audio_signal = False
            with av.open(str(path)) as media:
                assert len(media.streams.video) == len(media.streams.audio) == 1
                assert media.streams.audio[0].sample_rate == 48_000
                for frame in media.decode(video=0, audio=0):
                    if isinstance(frame, av.VideoFrame):
                        video_frames += 1
                    else:
                        audio_samples += frame.samples
                        audio_signal |= bool(frame.to_ndarray().any())
            assert video_frames == 120 and audio_samples == 240_000 and audio_signal
        finally:
            await server.shutdown()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AI_STATION_TEST_HERMES_CLIENT") != "1", reason="Requires the opt-in installed Hermes client"
)
async def test_installed_hermes_client_continues_and_delivers_the_verified_edit(
    tmp_path, monkeypatch, request
):
    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    from app import assistant_decisions
    from app.db import control_session_factory
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.models import Artifact, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    task, config, profile = configure_installed_hermes(tmp_path, monkeypatch, issue(client)["token"])
    from gateway.platforms.base import BasePlatformAdapter
    from tools.mcp_tool_handlers import _render_call_tool_result

    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "1")
    monkeypatch.setenv("HERMES_MEDIA_TRUST_RECENT_FILES", "0")
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(profile / "cache" / "images"))

    fixture = request.getfixturevalue("edit_runtime")
    fixture["identical_first"] = True
    intent = {"kind": "image", "description": "Futuristic Warsaw at night", "reference_mode": "independent"}
    actions = [
        react_action("image_generate", instruction="Futuristic Warsaw at night", image_model="qwen"),
        "Thought: The image is ready.\nAnswer: Here is the original image.",
    ]
    animation_references = []
    original_infer = assistant_decisions.infer
    monkeypatch.setattr(LocalChatProvider, "models", lambda _: ["test-model"])

    async def infer(session, run, messages, *, json_output=True):
        if run.executor_type != "assistant_decision":
            return await original_infer(session, run, messages, json_output=json_output)
        if messages[0]["content"].startswith("Infer the user's requested outcomes"):
            return json.dumps({"reason": "Fulfil the request", "immediate": [intent]})
        if intent["kind"] == "video" and not animation_references:
            prefix = "CURRENT REQUEST AND AVAILABLE STATE:\n"
            [state] = [
                json.loads(message["content"].removeprefix(prefix))
                for message in messages
                if message["content"].startswith(prefix)
            ]
            animation_references.extend(state["reference_context"]["active_images"])
            return react_action(
                "video_generate",
                instruction="Animate the watercolor",
                images=animation_references,
                duration_seconds=5,
            )
        return actions.pop(0)

    monkeypatch.setattr(assistant_decisions, "infer", infer)

    def advance_to_review():
        pending = Artifact.metadata_json["image_edit_review"]["status"].as_string() == "pending"
        for _ in range(45):
            with control_session_factory()() as session:
                assert tick(session, "Hermes edit fixture", executors=fixture["executors"]) is not None
                candidate_id = session.scalar(select(Artifact.id).where(pending))
                if candidate_id:
                    return candidate_id
        pytest.fail("The verified edit did not publish a candidate for review")

    async def fetch_image(server, artifact):
        response = await server.session.call_tool("get_artifact", {"artifact_id": artifact["id"]})
        assert not response.is_error and [part.type for part in response.content] == ["text", "image"]
        for key in ("operation_id", "conversation_id", "run_id", "sha256"):
            assert response.structured_content[key] == artifact[key]
        images = []
        rendered = json.loads(_render_call_tool_result(response, "ai_station", images))
        [attachment] = images
        assert f"MEDIA:{attachment}" in rendered["result"]
        assert Path(attachment).resolve().is_relative_to(profile.resolve())
        assert BasePlatformAdapter.validate_media_delivery_path(attachment) == attachment
        parsed, caption = BasePlatformAdapter.extract_media(f"The image is ready.\nMEDIA:{attachment}")
        assert parsed == [(attachment, False)] and caption == "The image is ready."
        assert hashlib.sha256(Path(attachment).read_bytes()).hexdigest() == artifact["sha256"]
        return attachment

    server = task("ai_station")
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(server.start(config), timeout=10)
            accepted = await server.session.call_tool(
                "chat",
                {
                    "message": "Generate a photorealistic image of a futuristic Warsaw at night.",
                    "preferences": {"model": "test-model"},
                },
            )
            conversation = accepted.structured_content["conversation_id"]
            first = accepted.structured_content["operation_id"]
            assert accepted.structured_content["status"] == "queued"
            await asyncio.to_thread(drain_edits, fixture)
            finished = await server.session.call_tool("get_status", {"operation_id": first})
            assert finished.structured_content["status"] == "succeeded", finished.structured_content["error"]
            [original] = finished.structured_content["artifacts"]
            original_path = await fetch_image(server, original)

            await server.shutdown()
            server = task("ai_station")
            await asyncio.wait_for(server.start(config), timeout=10)
            previous = await server.session.call_tool("get_status", {"operation_id": first})
            assert previous.structured_content["artifacts"] == [original]

            instruction = "Make the previous image look like a watercolor painting."
            intent.update(
                description="Make the same scene look like a watercolor painting",
                reference_mode="provided",
                source_inputs=["previous:image:1"],
            )
            actions.extend(
                [
                    react_action("image_edit", instruction=instruction, images=["previous:image:1"]),
                    "Thought: The edit was verified.\nAnswer: Here is the verified watercolor.",
                ]
            )
            accepted = await server.session.call_tool(
                "chat", {"conversation_id": conversation, "message": instruction}
            )
            second = accepted.structured_content["operation_id"]
            assert accepted.structured_content["conversation_id"] == conversation and second != first

            candidate = await asyncio.to_thread(advance_to_review)
            status = await server.session.call_tool("get_status", {"operation_id": second})
            assert not status.structured_content["terminal"] and not status.structured_content["artifacts"]
            blocked = await server.session.call_tool("get_artifact", {"artifact_id": candidate})
            assert blocked.is_error and blocked.structured_content["status_code"] == 404

            await asyncio.to_thread(drain_edits, fixture)
            final = await server.session.call_tool("get_status", {"operation_id": second})
            result = final.structured_content
            assert result["status"] == "succeeded", result["error"]
            assert result["assistant_message"] == "Here is the verified watercolor."
            [edited] = result["artifacts"]
            assert edited["id"] == candidate and edited["sha256"] != original["sha256"]
            assert (edited["operation_id"], edited["conversation_id"]) == (second, conversation)
            with control_session_factory()() as session:
                [edit] = list(session.scalars(select(Run).where(Run.executor_type == "image_edit")))
                assert edit.parameters["user_request"] == instruction
                [source] = edit.parameters["source_inputs"]
                assert (source["artifact_id"], source["sha256"]) == (original["id"], original["sha256"])
                published = session.get(Artifact, candidate)
                assert published.parent_artifact_ids == [original["id"]]
                assert published.metadata_json["image_edit_review"]["status"] == "accepted"
            assert await fetch_image(server, edited) != original_path

            request.getfixturevalue("film_bridge")
            intent.clear()
            intent.update(kind="video", description="Animate the latest image into a five-second video")
            actions.append("Thought: The animation is ready.\nAnswer: The watercolor animation is ready.")
            accepted = await server.session.call_tool(
                "chat",
                {
                    "conversation_id": conversation,
                    "message": "Animate the latest image into a five-second video.",
                },
            )
            third = accepted.structured_content["operation_id"]
            assert accepted.structured_content["conversation_id"] == conversation
            await asyncio.to_thread(drain)
            final = await server.session.call_tool("get_status", {"operation_id": third})
            assert final.structured_content["status"] == "succeeded", final.structured_content["error"]
            [animation] = final.structured_content["artifacts"]
            assert animation["type"] == "video"
            with control_session_factory()() as session:
                clips = list(session.scalars(select(Run).where(Run.executor_type == "wan_video")))
                assert clips
                assert all(clip.parameters["parent_artifact_ids"] == [edited["id"]] for clip in clips), (
                    animation_references
                )
        finally:
            await server.shutdown()
