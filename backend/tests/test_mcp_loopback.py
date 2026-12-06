"""MCP interoperability over ASGI, Uvicorn's HTTP engines, and opt-in loopback TCP."""

import asyncio
import base64
import hashlib
import json
import os
from contextlib import asynccontextmanager

import pytest
from test_account_private_api import PASSWORD
from test_account_private_api import private_app as private_app
from test_mcp_credentials import CREDENTIALS, SETTINGS
from test_mcp_transport import oversized_png as oversized_png

CHAT_FIRST_TOOLS = [
    "chat",
    "get_status",
    "wait_for_result",
    "get_artifact",
    "cancel",
    "get_capabilities",
    "list_image_generation_models",
    "upload_artifact",
]


@asynccontextmanager
async def endpoint(app, transport, monkeypatch):
    from httpx2 import ASGITransport

    if transport == "asgi":
        async with app.router.lifespan_context(app):
            yield "http://127.0.0.1:8765", ASGITransport(app=app, client=("127.0.0.1", 50000))
        return

    import socket

    import uvicorn
    from app.config import clear_settings_cache

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        monkeypatch.setenv("AI_STATION_PORT", str(port))
        clear_settings_cache()
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                proxy_headers=False,
                access_log=False,
                log_config=None,
                lifespan="on",
                timeout_graceful_shutdown=5,
            )
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        pytest.fail("Uvicorn exited before starting the test listener")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}", None
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=10)


class MemoryTransport(asyncio.Transport):
    def __init__(self, http_protocol, pause_when):
        self.http_protocol = http_protocol
        self.pause_when = pause_when
        self.paused = asyncio.Event()
        self.closed = False
        self.wire = bytearray()

    def get_extra_info(self, name, default=None):
        return {"sockname": ("127.0.0.1", 8765), "peername": ("127.0.0.1", 50000)}.get(name, default)

    def write(self, data):
        assert not self.closed
        self.wire.extend(data)
        if self.pause_when is not None and not self.paused.is_set() and self.pause_when(self.wire):
            self.http_protocol.pause_writing()
            self.paused.set()

    def is_closing(self):
        return self.closed

    def close(self):
        if not self.closed:
            self.closed = True
            self.http_protocol.connection_lost(None)


@asynccontextmanager
async def memory_request(config, method, path, headers, *, body=None, pause_when=None):
    import h11
    from uvicorn.server import ServerState

    state = ServerState()
    server = config.http_protocol_class(config, state, {})
    transport = MemoryTransport(server, pause_when)
    server.connection_made(transport)
    client = h11.Connection(h11.CLIENT)
    request_headers = [("Host", "127.0.0.1:8765"), ("Connection", "close"), *headers]
    if body is not None:
        request_headers.append(("Content-Length", str(len(body))))
    request = h11.Request(
        method=method,
        target=path,
        headers=request_headers,
    )
    encoded = client.send(request)
    if body is not None:
        encoded += client.send(h11.Data(data=body))
    server.data_received(encoded + client.send(h11.EndOfMessage()))
    [task] = state.tasks
    try:
        yield server, transport, task
    finally:
        transport.close()
        await asyncio.wait_for(task, timeout=3)
        assert not state.connections


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transport",
    [
        "asgi",
        pytest.param(
            "tcp",
            marks=pytest.mark.skipif(
                os.environ.get("AI_STATION_TEST_MCP_TCP") != "1",
                reason="Requires an isolated loopback namespace and AI_STATION_TEST_MCP_TCP=1",
            ),
        ),
    ],
)
async def test_chat_first_sdk_loopback_contract(private_app, transport, monkeypatch, oversized_png):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from app.db import control_session_factory
    from app.models import McpOperation, Run
    from httpx2 import AsyncClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select
    from test_images import png

    original = png()
    digest = hashlib.sha256(original).hexdigest()
    large_original = oversized_png.read_bytes()
    large_digest = hashlib.sha256(large_original).hexdigest()
    submission = {
        "message": "Keep this sample turn available for reconnect.",
        "preferences": {"model": "fixture"},
        "idempotency_key": "loopback-operation",
    }
    async with endpoint(private_app, transport, monkeypatch) as (origin, http_transport):
        url = f"{origin}/mcp"
        async with (
            AsyncClient(base_url=origin, transport=http_transport, trust_env=False) as browser,
            AsyncClient(transport=http_transport, trust_env=False) as http,
        ):
            account = {"username": "Owner", "password": PASSWORD}
            assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
            (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
            settings = (await browser.get(SETTINGS)).raise_for_status().json()
            assert settings["operational"]
            assert settings["endpoint"] == url
            grant = await browser.post(CREDENTIALS, json={"name": "Loopback SDK fixture"})
            assert grant.status_code == 201
            issued = grant.json()
            assert issued["credential"]["profile"] == "chat-first"
            assert issued["credential"]["owner_id"]

            cookie_only = await browser.post(url, json={})
            assert cookie_only.request.headers.get("cookie")
            assert cookie_only.status_code == 401

            authorization = {"Authorization": f"Bearer {issued['token']}"}
            http.headers.update(authorization)
            async with (
                streamable_http_client(url, http_client=http) as (read, write),
                ClientSession(read, write, read_timeout_seconds=5) as client,
            ):
                handshake = await client.initialize()
                assert handshake.protocol_version == "2025-11-25"
                assert handshake.server_info.name == "ai-station"
                assert [tool.name for tool in (await client.list_tools()).tools] == CHAT_FIRST_TOOLS
                result = await client.call_tool("get_capabilities", {})
                assert not result.is_error
                assert result.structured_content["profile"] == "chat-first"
                assert result.structured_content["preferred_tool"] == "chat"
                assert result.structured_content["tools"] == CHAT_FIRST_TOOLS
                render_models = await client.call_tool("list_image_generation_models", {})
                assert not render_models.is_error
                choice = render_models.structured_content
                assert choice["default_model_id"] == "qwen"
                assert any(model["id"] == "qwen" for model in choice["models"])
                assert all(model["id"] != "realesrgan" for model in choice["models"])
                initial = await client.call_tool("chat", submission)
                assert not initial.is_error, initial.structured_content
                queued = initial.structured_content
                assert queued["model_role"] == "language"
                assert queued["status"] == "queued" and not queued["terminal"]

                upload = {
                    "kind": "image",
                    "filename": "loopback-fixture.png",
                    "data_base64": base64.b64encode(original).decode("ascii"),
                    "idempotency_key": "loopback-artifact",
                }
                created = await client.call_tool("upload_artifact", upload)
                assert not created.is_error, created.structured_content
                metadata = created.structured_content
                artifact_id = metadata["id"]
                download_url = f"{origin}/mcp/artifacts/{artifact_id}"
                assert metadata["download_url"] == download_url
                assert metadata["size_bytes"] == len(original) and metadata["sha256"] == digest
                replay = await client.call_tool("upload_artifact", upload)
                assert not replay.is_error and replay.structured_content["id"] == artifact_id

                inline = await client.call_tool("get_artifact", {"artifact_id": artifact_id})
                assert not inline.is_error and inline.structured_content["embedded"] == "original"
                [image] = [block for block in inline.content if block.type == "image"]
                assert image.mime_type == "image/png" and base64.b64decode(image.data) == original

            async with (
                AsyncClient(transport=http_transport, trust_env=False, headers=authorization) as reconnected,
                streamable_http_client(url, http_client=reconnected) as (read, write),
                ClientSession(read, write, read_timeout_seconds=6) as client,
            ):
                discovery = await client.discover()
                assert "2026-07-28" in discovery.supported_versions
                assert client.protocol_version == "2026-07-28"
                assert [tool.name for tool in (await client.list_tools()).tools] == CHAT_FIRST_TOOLS
                operation = {"operation_id": queued["operation_id"]}
                waited = await client.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
                assert not waited.is_error and waited.structured_content == queued
                repeated = await client.call_tool("chat", submission)
                assert not repeated.is_error and repeated.structured_content == queued
                stopped = await client.call_tool("cancel", operation)
                assert not stopped.is_error
                closed = stopped.structured_content
                assert closed["status"] == "canceled" and closed["terminal"]
                assert closed["run_ids"] == queued["run_ids"]

                large_upload = {
                    "kind": "image",
                    "filename": oversized_png.name,
                    "data_base64": base64.b64encode(large_original).decode("ascii"),
                }
                large = await client.call_tool("upload_artifact", large_upload)
                assert not large.is_error, large.structured_content
                large_id = large.structured_content["id"]
                preview = await client.call_tool("get_artifact", {"artifact_id": large_id})
                assert not preview.is_error, preview.structured_content
                assert preview.structured_content["embedded"] == "preview"
                assert preview.structured_content["sha256"] == large_digest
                assert preview.structured_content["size_bytes"] == len(large_original)
                [thumbnail] = [block for block in preview.content if block.type == "image"]
                assert thumbnail.mime_type == "image/jpeg"
                assert len(base64.b64decode(thumbnail.data)) < len(large_original)
                large_url = preview.structured_content["download_url"]
                assert large_url == f"{origin}/mcp/artifacts/{large_id}"
                original_link = await client.call_tool(
                    "get_artifact", {"artifact_id": large_id, "delivery": "download"}
                )
                assert not original_link.is_error
                assert [block.type for block in original_link.content] == ["text"]
                assert original_link.structured_content == {
                    key: value for key, value in preview.structured_content.items() if key != "embedded"
                }

            validator = f'"{digest}"'
            first_range = {"Range": "bytes=0-15", "If-Range": validator}
            remainder = {"Range": "bytes=16-", "If-Range": validator}
            assert (await browser.get(download_url, headers=first_range)).status_code == 401
            first = await http.get(download_url, headers=first_range)
            last = await http.get(download_url, headers=remainder)
            assert first.status_code == last.status_code == 206
            assert first.headers["content-type"] == last.headers["content-type"] == "image/png"
            assert first.headers["etag"] == last.headers["etag"] == validator
            assert first.headers["content-range"] == f"bytes 0-15/{len(original)}"
            assert last.headers["content-range"] == f"bytes 16-{len(original) - 1}/{len(original)}"
            assert first.content + last.content == original
            large_download = await http.get(large_url)
            assert large_download.raise_for_status().content == large_original
            assert large_download.headers["etag"] == f'"{large_digest}"'

            (await browser.delete(f"{CREDENTIALS}/{issued['credential']['id']}")).raise_for_status()
            revoked = await http.post(url, json={})
            assert revoked.status_code == 401
            revoked_file = await http.get(download_url, headers=remainder)
            assert revoked_file.status_code == 401 and "content-range" not in revoked_file.headers
        with control_session_factory()() as session:
            [saved] = session.scalars(select(McpOperation))
            assert saved.id == queued["operation_id"]
            runs = list(session.scalars(select(Run.id).where(Run.task_id == saved.task_id)))
            assert runs == queued["run_ids"]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["h11", "httptools"])
@pytest.mark.parametrize("ending", ["disconnect", "timeout", "resume-writing"])
async def test_uvicorn_original_delivery_with_transport_backpressure(
    private_app, tmp_path, monkeypatch, caplog, protocol, ending
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    if protocol == "httptools":
        pytest.importorskip("httptools")

    import uvicorn
    from app import mcp_http
    from app.artifacts import register_file
    from app.mcp_operations import integration_session
    from httpx2 import AsyncClient, Headers
    from starlette.responses import FileResponse

    source = tmp_path / "uvicorn-original.txt"
    first_chunk = b"a" * FileResponse.chunk_size
    original = first_chunk + b"Remainder of the synthetic Library document.\n"
    source.write_bytes(original)
    sha256 = hashlib.sha256(original).hexdigest()
    if ending == "timeout":
        monkeypatch.setattr(mcp_http, "ARTIFACT_SEND_TIMEOUT", 0.2)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")

    async with (
        endpoint(private_app, "asgi", monkeypatch) as (origin, asgi_transport),
        AsyncClient(base_url=origin, trust_env=False, transport=asgi_transport) as browser,
    ):
        account = {"username": "Owner", "password": PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "In-memory HTTP fixture"}))
            .raise_for_status()
            .json()
        )
        token = grant["token"]
        with integration_session(private_app, token, write=True) as (session, _, _):
            artifact = register_file(
                session,
                source=source,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=source.name,
                run_id=None,
            )
            assert artifact.owner_id == grant["credential"]["owner_id"]
            path = f"/mcp/artifacts/{artifact.id}"

        config = uvicorn.Config(
            private_app,
            http=protocol,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            lifespan="off",
        )
        config.load()

        def prefix_written(wire):
            return len(wire.partition(b"\r\n\r\n")[2]) >= len(first_chunk)

        def open_request(*headers, pause_after_prefix=False):
            return memory_request(
                config,
                "GET",
                path,
                [("Authorization", f"Bearer {token}"), *headers],
                pause_when=prefix_written if pause_after_prefix else None,
            )

        def read_response(transport):
            head, separator, body = bytes(transport.wire).partition(b"\r\n\r\n")
            assert separator
            status, *headers = head.split(b"\r\n")
            return int(status.split(b" ")[1]), Headers(item.split(b": ", 1) for item in headers), body

        admission = private_app.state.mcp_admission
        async with open_request(pause_after_prefix=True) as (server, transport, handling):
            await asyncio.wait_for(transport.paused.wait(), timeout=3)
            assert admission.total_downloads == 1
            if ending == "disconnect":
                transport.close()
            elif ending == "resume-writing":
                server.resume_writing()
            await asyncio.wait_for(asyncio.shield(handling), timeout=3)
            assert transport.closed and admission.total_active == admission.total_downloads == 0
            status, headers, received = read_response(transport)
            validator = headers["etag"]
            assert status == 200 and validator == f'"{sha256}"'
            assert int(headers["content-length"]) == len(original)
            assert server.cycle.response_complete == (ending == "resume-writing")

        if ending == "resume-writing":
            assert received == original
            assert not any(
                record.message.startswith("mcp_artifact_interrupted ") for record in caplog.records
            )
        else:
            assert received == first_chunk
            [interruption] = [
                record for record in caplog.records if record.message.startswith("mcp_artifact_interrupted ")
            ]
            assert headers["x-request-id"] in interruption.message
            expected_reason = "disconnected" if ending == "disconnect" else "send_timeout"
            assert f'"reason":"{expected_reason}"' in interruption.message
            async with open_request(("Range", f"bytes={len(received)}-"), ("If-Range", validator)) as (
                server,
                transport,
                handling,
            ):
                await asyncio.wait_for(asyncio.shield(handling), timeout=3)
                assert transport.closed and server.cycle.response_complete
                status, resumed_headers, remainder = read_response(transport)
                assert status == 206 and resumed_headers["etag"] == validator
                assert hashlib.sha256(received + remainder).hexdigest() == sha256
        assert admission.total_active == admission.total_downloads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["initial", "after-body", "original"])
async def test_mcp_ingress_authorization_deadline(private_app, tmp_path, monkeypatch, caplog, stage):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from threading import Event

    from app import mcp_http, mcp_limits
    from app.artifacts import register_file
    from app.mcp_operations import integration_session
    from httpx2 import AsyncClient

    admission = private_app.state.mcp_admission
    entered, release = Event(), Event()
    authorize = mcp_http.authorize
    attempts = 0

    def pause_one_lookup(request):
        nonlocal attempts
        attempts += 1
        if attempts == (2 if stage == "after-body" else 1):
            entered.set()
            assert release.wait(5), "Fixture did not release its authorization worker"
        return authorize(request)

    source = tmp_path / "ingress-original.txt"
    original = b"Ordinary Library bytes for the ingress deadline fixture.\n"
    source.write_bytes(original)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    async with (
        endpoint(private_app, "asgi", monkeypatch) as (origin, asgi_transport),
        AsyncClient(base_url=origin, trust_env=False, transport=asgi_transport) as browser,
    ):
        account = {"username": "Owner", "password": PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "Authorization deadline fixture"}))
            .raise_for_status()
            .json()
        )
        token = grant["token"]
        headers = {"Authorization": f"Bearer {token}"}
        with integration_session(private_app, token, write=True) as (session, _, _):
            artifact = register_file(
                session,
                source=source,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=source.name,
                run_id=None,
            )
            path = f"/mcp/artifacts/{artifact.id}"

        async def submit():
            if stage == "original":
                return await browser.get(path, headers=headers)
            return await browser.post(
                "/mcp",
                headers={**headers, "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "fixture", "version": "1"},
                    },
                },
            )

        monkeypatch.setattr(mcp_limits, "MAX_INFLIGHT_AUTHORIZATIONS", 1)
        monkeypatch.setattr(mcp_http, "INGRESS_AUTH_TIMEOUT", 0.4, raising=False)
        monkeypatch.setattr(mcp_http, "authorize", pause_one_lookup)
        pending = asyncio.create_task(submit())
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            denied = await asyncio.wait_for(asyncio.shield(pending), 2)
            assert denied.status_code == 503 and denied.headers["retry-after"] == "1"
            assert denied.headers["cache-control"] == "no-store"
            assert denied.json()["detail"] == "MCP authorization did not complete. Retry the same request."
            assert admission.authorizing == 1
            assert admission.total_active == admission.total_downloads == 0
            busy = await browser.get(path, headers=headers)
            assert busy.status_code == 429 and busy.headers["retry-after"] == "1"
            assert "etag" not in denied.headers and "etag" not in busy.headers
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            async with asyncio.timeout(3):
                while admission.authorizing:
                    await asyncio.sleep(0.01)

        [logged] = [
            json.loads(record.message.partition(" ")[2])
            for record in caplog.records
            if record.message.startswith("mcp_http_denied ")
            and denied.headers["x-request-id"] in record.message
        ]
        assert logged["status_code"] == 503
        assert logged.get("integration_id") == (grant["credential"]["id"] if stage == "after-body" else None)
        assert token not in caplog.text
        retry = await submit()
        assert retry.status_code == 200
        if stage == "original":
            assert retry.content == original
        else:
            assert "2025-11-25" in retry.text
        assert admission.authorizing == admission.total_active == admission.total_downloads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["h11", "httptools"])
@pytest.mark.parametrize(
    ("stage", "method"), [("verification", "GET"), ("open", "HEAD"), ("authorization", "GET")]
)
async def test_uvicorn_original_disconnect_during_preparation(
    private_app, tmp_path, monkeypatch, caplog, protocol, stage, method
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    if protocol == "httptools":
        pytest.importorskip("httptools")

    from threading import Event

    import uvicorn
    from app import mcp_http, mcp_transfer
    from app.artifacts import register_file
    from app.mcp_limits import Admission
    from app.mcp_operations import integration_session
    from httpx2 import AsyncClient

    source = tmp_path / "uvicorn-original.txt"
    original = b"An ordinary Library file for the disconnect fixture.\n"
    source.write_bytes(original)
    entered, release = Event(), Event()
    opened = []
    verify_file = mcp_transfer.verify_artifact_file
    open_file = mcp_transfer._open_verified_original
    confirm_original = mcp_http.confirm_original

    def wait_for_disconnect():
        entered.set()
        assert release.wait(5), "Fixture did not release its stalled worker"

    def track_open(path, observed):
        descriptor = open_file(path, observed)
        opened.append(descriptor)
        if stage == "open":
            try:
                wait_for_disconnect()
            except BaseException:
                descriptor.close()
                raise
        return descriptor

    def pause_verification(*args):
        wait_for_disconnect()
        return verify_file(*args)

    def pause_authorization(*args, **kwargs):
        wait_for_disconnect()
        return confirm_original(*args, **kwargs)

    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    admission = Admission(max_inflight=2)
    monkeypatch.setattr(private_app.state, "mcp_admission", admission)
    async with (
        endpoint(private_app, "asgi", monkeypatch) as (origin, asgi_transport),
        AsyncClient(base_url=origin, trust_env=False, transport=asgi_transport) as browser,
    ):
        account = {"username": "Owner", "password": PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "Disconnect fixture"})).raise_for_status().json()
        )
        token = grant["token"]
        with integration_session(private_app, token, write=True) as (session, _, _):
            artifact = register_file(
                session,
                source=source,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=source.name,
                run_id=None,
            )
            artifact_id = artifact.id
        path = f"/mcp/artifacts/{artifact_id}"
        authorization = f"Bearer {token}"
        config = uvicorn.Config(
            private_app,
            http=protocol,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            lifespan="off",
        )
        config.load()

        with monkeypatch.context() as patch:
            patch.setattr(mcp_transfer, "_open_verified_original", track_open)
            if stage == "verification":
                patch.setattr(mcp_transfer, "verify_artifact_file", pause_verification)
            elif stage == "authorization":
                patch.setattr(mcp_http, "confirm_original", pause_authorization)
                patch.setattr(mcp_http, "ARTIFACT_AUTH_TIMEOUT", 4)
            async with memory_request(config, method, path, [("Authorization", authorization)]) as (
                server,
                transport,
                handling,
            ):
                try:
                    assert await asyncio.to_thread(entered.wait, 3)
                    assert admission.total_downloads == 1
                    transport.close()
                    done, _ = await asyncio.wait({handling}, timeout=1)
                    assert handling in done, "Disconnected HTTP handler kept waiting for its worker"
                    assert not server.cycle.response_started and not transport.wire
                    if stage == "authorization":
                        assert admission.total_downloads == 0 and admission.authorizing == 1
                        assert opened and opened[0].closed
                    else:
                        assert admission.total_downloads == len(admission.download_preparations) == 1
                finally:
                    release.set()
            async with asyncio.timeout(3):
                while admission.download_preparations or admission.authorization_checks:
                    await asyncio.sleep(0.01)
            assert admission.total_downloads == admission.total_active == admission.authorizing == 0
            [abandoned] = opened
            assert abandoned.closed

        [interruption] = [
            json.loads(record.message.partition(" ")[2])
            for record in caplog.records
            if record.message.startswith("mcp_artifact_interrupted ")
        ]
        assert interruption["artifact_id"] == artifact_id
        assert interruption["integration_id"] == grant["credential"]["id"]
        assert interruption["reason"] == "disconnected" and interruption["correlation_id"]
        validator = f'"{hashlib.sha256(original).hexdigest()}"'
        resumed = await browser.get(
            path, headers={"Authorization": authorization, "Range": "bytes=6-", "If-Range": validator}
        )
        assert resumed.status_code == 206 and resumed.headers["etag"] == validator
        assert resumed.content == original[6:]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["h11", "httptools"])
@pytest.mark.parametrize(
    ("surface", "authorized", "expected_status"),
    [("protocol", False, 401), ("protocol", True, 429), ("artifact", False, 401), ("artifact", True, 503)],
    ids=["protocol-credential", "protocol-admission", "original-credential", "original-preparation"],
)
async def test_uvicorn_bounds_failed_mcp_response(
    private_app, tmp_path, monkeypatch, caplog, protocol, surface, authorized, expected_status
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    if protocol == "httptools":
        pytest.importorskip("httptools")

    import uvicorn
    from app import mcp_http
    from app.artifacts import register_file
    from app.mcp_operations import integration_session
    from fastapi import HTTPException
    from httpx2 import AsyncClient, Headers

    source = tmp_path / "response-retry.txt"
    original = b"Ordinary Library bytes for the response retry.\n"
    source.write_bytes(original)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    monkeypatch.setattr(mcp_http, "PROTOCOL_SEND_TIMEOUT", 0.2)
    monkeypatch.setattr(mcp_http, "ARTIFACT_SEND_TIMEOUT", 0.2)

    async with (
        endpoint(private_app, "asgi", monkeypatch) as (origin, transport),
        AsyncClient(base_url=origin, trust_env=False, transport=transport) as browser,
    ):
        account = {"username": "Owner", "password": PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "Failed response fixture"}))
            .raise_for_status()
            .json()
        )
        token = grant["token"]
        integration_id = grant["credential"]["id"]
        bearer = {"Authorization": f"Bearer {token}"}
        with integration_session(private_app, token, write=True) as (session, _, _):
            artifact_id = register_file(
                session,
                source=source,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=source.name,
                run_id=None,
            ).id
        artifact_path = f"/mcp/artifacts/{artifact_id}"
        admission = private_app.state.mcp_admission

        def temporarily_unavailable(_request):
            raise HTTPException(503, "Fixture is verifying the original", headers={"Retry-After": "1"})

        config = uvicorn.Config(
            private_app,
            http=protocol,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            lifespan="off",
        )
        config.load()
        path = artifact_path if surface == "artifact" else "/mcp"
        method = "GET" if surface == "artifact" else "POST"
        headers = list(bearer.items()) if authorized else []
        if method == "POST":
            headers += [
                ("Accept", "application/json, text/event-stream"),
                ("Content-Type", "application/json"),
            ]
        async with memory_request(
            config,
            method,
            path,
            headers,
            body=b"{}" if method == "POST" else None,
            pause_when=lambda wire: b"\r\n\r\n" in wire,
        ) as (server, wire, handling):
            with monkeypatch.context() as fixture:
                if authorized:
                    if surface == "artifact":
                        fixture.setattr(mcp_http, "original", temporarily_unavailable)
                    else:
                        fixture.setattr(admission, "max_inflight", 0)
                await asyncio.wait_for(wire.paused.wait(), timeout=3)
                assert admission.total_active == admission.total_downloads == 0
                done, _ = await asyncio.wait({handling}, timeout=1.5)
                assert handling in done, "MCP error handler kept waiting for its client"
                assert wire.closed and server.cycle.response_started and not server.cycle.response_complete

        response_head, _, response_body = bytes(wire.wire).partition(b"\r\n\r\n")
        status, *raw_headers = response_head.split(b"\r\n")
        response_headers = Headers(item.split(b": ", 1) for item in raw_headers)
        assert int(status.split(b" ")[1]) == expected_status
        assert not response_body and response_headers["cache-control"] == "no-store"
        if authorized:
            assert response_headers["retry-after"] == "1"
        else:
            assert response_headers["www-authenticate"].startswith("Bearer")
        request_id = response_headers["x-request-id"]
        [interruption] = [
            json.loads(record.getMessage().removeprefix("mcp_http_failure_interrupted "))
            for record in caplog.records
            if record.getMessage().startswith("mcp_http_failure_interrupted ")
        ]
        assert interruption["correlation_id"] == request_id
        assert interruption["surface"] == surface and interruption["reason"] == "send_timeout"
        assert interruption.get("integration_id") == (integration_id if authorized else None)
        assert token not in caplog.text
        if surface == "protocol":
            settings = (await browser.get(SETTINGS)).raise_for_status().json()
            assert integration_id not in settings["recent_requests"]
        retry = await browser.get(artifact_path, headers={**bearer, "Range": "bytes=4-"})
        assert retry.status_code == 206 and retry.content == original[4:]


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["h11", "httptools"])
@pytest.mark.parametrize("mcp_version", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("ending", ["timeout", "disconnect", "resume-writing"])
async def test_uvicorn_mcp_response_backpressure_preserves_the_accepted_run(
    private_app, monkeypatch, caplog, protocol, mcp_version, ending
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    if protocol == "httptools":
        pytest.importorskip("httptools")

    import uvicorn
    from app import mcp_http
    from app.db import control_session_factory
    from app.models import AccountEvent, McpOperation, Run
    from httpx2 import AsyncClient, Headers
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select

    if ending == "timeout":
        monkeypatch.setattr(mcp_http, "PROTOCOL_SEND_TIMEOUT", 0.2)
    caplog.set_level("INFO", logger="uvicorn.error.mcp")
    submission = {
        "message": "Keep this fixture available after response backpressure.",
        "preferences": {"model": "fixture"},
        "idempotency_key": "uvicorn-response",
    }
    meta = {"progressToken": "response-backpressure"}
    headers = [
        ("Accept", "application/json, text/event-stream"),
        ("Content-Type", "application/json"),
        ("MCP-Protocol-Version", mcp_version),
    ]
    if mcp_version == "2026-07-28":
        headers.extend([("MCP-Method", "tools/call"), ("MCP-Name", "chat")])
        meta.update(
            {
                "io.modelcontextprotocol/protocolVersion": mcp_version,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        )
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 71,
            "method": "tools/call",
            "params": {"name": "chat", "arguments": {**submission, "wait_seconds": 0.1}, "_meta": meta},
        }
    ).encode()

    async with (
        endpoint(private_app, "asgi", monkeypatch) as (origin, asgi_transport),
        AsyncClient(base_url=origin, trust_env=False, transport=asgi_transport) as browser,
        AsyncClient(trust_env=False, transport=asgi_transport) as http,
    ):
        account = {"username": "Owner", "password": PASSWORD}
        assert (await browser.post("/api/auth/setup", json=account)).status_code == 201
        (await browser.put(SETTINGS, json={"enabled": True})).raise_for_status()
        grant = (
            (await browser.post(CREDENTIALS, json={"name": "HTTP response fixture"}))
            .raise_for_status()
            .json()
        )
        credential_id = grant["credential"]["id"]
        authorization = f"Bearer {grant['token']}"
        http.headers["Authorization"] = authorization
        headers.append(("Authorization", authorization))
        url = f"{origin}/mcp"

        async def recent():
            settings = (await browser.get(SETTINGS)).raise_for_status().json()
            return settings["recent_requests"][credential_id]

        @asynccontextmanager
        async def connected(version):
            async with (
                streamable_http_client(url, http_client=http) as (read, write),
                ClientSession(read, write, read_timeout_seconds=6) as sdk,
            ):
                if version == "2025-11-25":
                    await sdk.initialize()
                else:
                    await sdk.discover()
                yield sdk

        async with connected(mcp_version) as sdk:
            assert not (await sdk.call_tool("get_capabilities", {})).is_error
        previous = await recent()
        config = uvicorn.Config(
            private_app,
            http=protocol,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            lifespan="off",
        )
        config.load()
        writing = asyncio.Event()
        async with memory_request(
            config,
            "POST",
            "/mcp",
            headers,
            body=body,
            pause_when=lambda wire: b"notifications/progress" in wire,
        ) as (server, transport, handling):
            drain = server.flow.drain

            async def observed_drain():
                writing.set()
                await drain()

            server.flow.drain = observed_drain
            await asyncio.wait_for(transport.paused.wait(), timeout=3)
            await asyncio.wait_for(writing.wait(), timeout=3)
            assert private_app.state.mcp_admission.total_active == 1
            assert await recent() == previous
            if ending == "disconnect":
                transport.close()
            elif ending == "resume-writing":
                server.resume_writing()
            await asyncio.wait_for(asyncio.shield(handling), timeout=3)
            assert transport.closed and private_app.state.mcp_admission.total_active == 0
            assert server.cycle.response_complete == (ending == "resume-writing")

        head, _, wire_body = bytes(transport.wire).partition(b"\r\n\r\n")
        status, *raw_headers = head.split(b"\r\n")
        assert status.startswith(b"HTTP/1.1 200 ")
        response_headers = Headers(item.split(b": ", 1) for item in raw_headers)
        request_id = response_headers["x-request-id"]
        assert wire_body.endswith(b"0\r\n\r\n") == (ending == "resume-writing")
        events = [json.loads(line[6:]) for line in wire_body.splitlines() if line.startswith(b"data: ")]
        assert [event["params"]["progressToken"] for event in events if "method" in event] == [
            meta["progressToken"]
        ]
        results = [event for event in events if "result" in event]
        if ending == "resume-writing":
            [result] = results
            assert result["id"] == 71
            assert (await recent())["request_id"] == request_id
        else:
            assert not results
            assert await recent() == previous
        if ending == "timeout":
            [interruption] = [
                json.loads(record.getMessage().removeprefix("mcp_protocol_interrupted "))
                for record in caplog.records
                if record.getMessage().startswith("mcp_protocol_interrupted ")
            ]
            assert interruption == {
                "integration_id": credential_id,
                "correlation_id": request_id,
                "reason": "send_timeout",
            }

        with control_session_factory()() as session:
            operation = session.scalars(select(McpOperation)).one()
            operation_id, run_id = operation.id, operation.run_id
            assert session.get(Run, run_id).cancellation_requested_at is None
            acceptance = session.scalars(
                select(AccountEvent).where(AccountEvent.action == "mcp.operation_accepted")
            ).one()
            assert acceptance.details["correlation_id"] == request_id
        other_version = "2026-07-28" if mcp_version == "2025-11-25" else "2025-11-25"
        async with connected(other_version) as sdk:
            replay = await sdk.call_tool("chat", submission)
            assert not replay.is_error
            receipt = replay.structured_content
            assert receipt["operation_id"] == operation_id and receipt["run_ids"] == [run_id]
            assert receipt["status"] == "queued"
            if ending == "resume-writing":
                assert result["result"]["structuredContent"] == receipt
        with control_session_factory()() as session:
            assert session.scalars(select(McpOperation.id)).one() == operation_id
