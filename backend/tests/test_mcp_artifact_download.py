import asyncio
import errno
import hashlib
import json
import os
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from uuid import uuid4

import httpcore
import httpx
import mcp_artifact_download
import pytest
from mcp_artifact_download import MAX_BYTES, STAGING_LOCK_NAME, download_original


def staged_entries(directory):
    return [path for path in directory.iterdir() if path.name != STAGING_LOCK_NAME]


class InterruptedStream(httpx.AsyncByteStream):
    def __init__(self, chunk):
        self.chunk = chunk

    async def __aiter__(self):
        yield self.chunk
        raise httpx.ReadError("Fixture stream interrupted")


class CloseInterruptedStream(httpx.ByteStream):
    async def aclose(self):
        raise httpx.CloseError("Fixture response close interrupted")


@pytest.fixture
def download_args(tmp_path):
    directory = tmp_path / "attachments"
    directory.mkdir(mode=0o700)
    return {
        "endpoint": "https://fixture.private.ts.net/mcp",
        "token": "synthetic-client-credential",
        "directory": directory,
        "artifact_id": str(uuid4()),
        "size_bytes": 3,
        "sha256": hashlib.sha256(b"mp4").hexdigest(),
    }


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_download_command_cancels_stalled_transfer_and_releases_slot(
    download_args, monkeypatch, capsys, phase
):
    directory = download_args["directory"]
    entered_stall = False
    completed_stall = False
    attempts = 0

    class StalledStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"m"
            await stall()

    async def stall():
        nonlocal entered_stall, completed_stall
        entered_stall = True
        await asyncio.sleep(0.5)
        completed_stall = True

    async def response(_request):
        nonlocal attempts
        attempts += 1
        if phase == "headers":
            await stall()
        return httpx.Response(200, stream=StalledStream())

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: async_client(transport=httpx.MockTransport(response), **kw)
    )
    monkeypatch.setattr(mcp_artifact_download, "MAX_SECONDS", 0.1)
    monkeypatch.setenv("AI_STATION_MCP_ENDPOINT", download_args["endpoint"])
    monkeypatch.setenv("AI_STATION_MCP_TOKEN", download_args["token"])
    monkeypatch.setenv("AI_STATION_MCP_DOWNLOAD_DIR", str(directory))
    monkeypatch.setattr(
        sys,
        "argv",
        ["mcp_artifact_download.py", download_args["artifact_id"], "3", download_args["sha256"]],
    )
    with pytest.raises(SystemExit) as exc:
        mcp_artifact_download.main()
    assert exc.value.code == 1 and "time limit" in capsys.readouterr().err
    assert entered_stall and not completed_stall
    assert attempts == 1 and not staged_entries(directory)


@pytest.mark.asyncio
async def test_download_refuses_redirects_with_the_authorization_header_confined_to_station(download_args):
    requests = []

    def response(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "https://another.example/redirect"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response), follow_redirects=True) as client:
        with pytest.raises(ValueError, match="HTTP 307"):
            await download_original(client, **download_args)
    [request] = requests
    assert str(request.url) == f"{download_args['endpoint']}/artifacts/{download_args['artifact_id']}"
    assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
    assert not staged_entries(download_args["directory"])


@pytest.mark.asyncio
async def test_download_keeps_authorization_denial_when_response_close_fails(download_args):
    requests = []

    def reject(request):
        requests.append(request)
        return httpx.Response(401, stream=CloseInterruptedStream(b""))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        with pytest.raises(ValueError, match="HTTP 401"):
            await download_original(client, **download_args)
    assert len(requests) == 1 and not staged_entries(download_args["directory"])


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX staging directory permissions")
@pytest.mark.parametrize("failure", ["denied", "canceled"])
@pytest.mark.asyncio
async def test_download_preserves_primary_error_when_staging_permissions_change(download_args, failure):
    directory = download_args["directory"]
    waiting = asyncio.Event()

    class PausedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"m"
            directory.chmod(0o755)
            waiting.set()
            await asyncio.Event().wait()

    def response(_request):
        if failure == "denied":
            directory.chmod(0o755)
            return httpx.Response(401)
        return httpx.Response(200, stream=PausedStream(), headers={"Content-Type": "video/mp4"})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            if failure == "denied":
                with pytest.raises(ValueError, match="HTTP 401"):
                    await download_original(client, **download_args)
            else:
                transfer = asyncio.create_task(download_original(client, **download_args))
                try:
                    await asyncio.wait_for(waiting.wait(), timeout=2)
                finally:
                    transfer.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await transfer
    finally:
        directory.chmod(0o700)

    [part] = list(directory.rglob("*.part"))
    assert not list(directory.rglob("attachment-*"))
    assert part.read_bytes() == (b"m" if failure == "canceled" else b"")
    expired = time.time() - mcp_artifact_download.RETENTION_SECONDS - 1
    os.utime(part, (expired, expired))
    assert mcp_artifact_download.prune_expired(directory) == 1
    assert not staged_entries(directory)


@pytest.mark.parametrize("content", [b"bad", b"oversize"])
@pytest.mark.asyncio
async def test_inconsistent_artifact_bytes_leave_no_attachment(download_args, content):
    def response(_request):
        return httpx.Response(200, stream=httpx.ByteStream(content), headers={"Content-Type": "video/mp4"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        with pytest.raises(ValueError, match="SHA-256|size or time limit"):
            await download_original(client, **download_args)
    assert not staged_entries(download_args["directory"])


@pytest.mark.parametrize("size", [3, 1024 * 1024 + 3], ids=["short", "multiple-blocks"])
@pytest.mark.asyncio
async def test_download_checks_staged_bytes_before_publishing(download_args, monkeypatch, size):
    original = b"a" * size
    download_args.update(size_bytes=size, sha256=hashlib.sha256(original).hexdigest())
    transfer = mcp_artifact_download._transfer

    async def transfer_with_storage_fault(client, url, headers, target, *args, **kwargs):
        class FixtureWriter:
            def __getattr__(self, name):
                return getattr(target, name)

            def write(self, data):
                return target.write(data[:-1] + data[-1:].upper())

        return await transfer(client, url, headers, FixtureWriter(), *args, **kwargs)

    def respond(_request):
        return httpx.Response(200, content=original, headers={"Content-Type": "text/plain"})

    monkeypatch.setattr(mcp_artifact_download, "_transfer", transfer_with_storage_fault)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="SHA-256"):
            await download_original(client, **download_args)
    assert not staged_entries(download_args["directory"])


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX staging directory permissions")
@pytest.mark.parametrize("location", ["directory", "slot"])
@pytest.mark.asyncio
async def test_verified_original_requires_private_staging_at_publication(download_args, location):
    directory = download_args["directory"]
    changed = None

    def response(_request):
        nonlocal changed
        [part] = list(directory.rglob("*.part"))
        changed = directory if location == "directory" else part.parent
        changed.chmod(0o755)
        return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            with pytest.raises(ValueError, match="require a private directory"):
                await download_original(client, **download_args)
    finally:
        if changed is not None:
            changed.chmod(0o700)

    [part] = list(directory.rglob("*.part"))
    assert part.read_bytes() == b"mp4" and not list(directory.rglob("attachment-*"))
    expired = time.time() - mcp_artifact_download.RETENTION_SECONDS - 1
    os.utime(part, (expired, expired))
    assert mcp_artifact_download.prune_expired(directory) == 1
    assert not staged_entries(directory)


@pytest.mark.skipif(os.name != "posix", reason="Requires moving a partial file while its handle is open")
@pytest.mark.parametrize("status", [200, 401])
@pytest.mark.asyncio
async def test_download_preserves_a_replaced_partial(download_args, status):
    directory = download_args["directory"]
    original = directory.parent / "moved-partial"
    replacement = directory.parent / "local-copy"
    replacement.write_bytes(b"new")
    partial = None

    def response(_request):
        nonlocal partial
        [partial] = directory.rglob("*.part")
        partial.rename(original)
        replacement.rename(partial)
        return httpx.Response(status, content=b"mp4", headers={"Content-Type": "video/mp4"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        expected = "partial file changed" if status == 200 else "HTTP 401"
        with pytest.raises(ValueError, match=expected):
            await download_original(client, **download_args)

    assert partial.read_bytes() == b"new"
    assert original.read_bytes() == (b"mp4" if status == 200 else b"")
    assert not list(directory.rglob("attachment-*"))

    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        retried = await download_original(client, **download_args)
    assert retried.parent != partial.parent and retried.read_bytes() == b"mp4"
    assert partial.read_bytes() == b"new"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("endpoint", "http://fixture.private.ts.net/mcp"),
        ("endpoint", "https://fixture.private.ts.net/mcp?other=ignored"),
        ("artifact_id", "../secret"),
        ("size_bytes", MAX_BYTES + 1),
    ],
)
@pytest.mark.asyncio
async def test_unusable_configuration_is_rejected_before_authorized_fetch(download_args, key, value):
    download_args[key] = value
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected network access"))
    ) as client:
        with pytest.raises(ValueError):
            await download_original(client, **download_args)
    assert not list(download_args["directory"].iterdir())


@pytest.mark.asyncio
async def test_verifies_transfer_before_publishing_a_media_filename(download_args):
    root = download_args["directory"]

    class VideoStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            assert not list(root.rglob("*.mp4"))
            yield b"mp"
            assert not list(root.rglob("*.mp4"))
            yield b"4"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=VideoStream(), headers={"Content-Type": "video/mp4"})
        )
    ) as client:
        path = await download_original(client, **download_args)
    assert path.read_bytes() == b"mp4" and path.suffix == ".mp4"
    assert list(root.rglob("*.mp4")) == [path]


@pytest.mark.parametrize(
    ("mime_type", "suffix"),
    [("audio/mp4", ".m4a"), ("audio/ogg", ".ogg"), ("audio/webm", ".webm"), ("audio/flac", ".flac")],
)
@pytest.mark.asyncio
async def test_staged_recording_preserves_its_container_suffix(download_args, mime_type, suffix):
    original = b"Fixture bytes for the MIME mapping check"
    download_args["size_bytes"] = len(original)
    download_args["sha256"] = hashlib.sha256(original).hexdigest()

    def serve(_request):
        return httpx.Response(200, content=original, headers={"Content-Type": mime_type})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        path = await download_original(client, **download_args)

    assert path.suffix == suffix
    assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_staged_git_diff_is_a_verified_diff_file(download_args):
    diff = b"--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-Old heading\n+New heading\n"
    download_args.update(size_bytes=len(diff), sha256=hashlib.sha256(diff).hexdigest())

    def serve(_request):
        return httpx.Response(200, content=diff, headers={"Content-Type": "text/x-diff; charset=utf-8"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        path = await download_original(client, **download_args)
    assert path.suffix == ".diff" and path.read_bytes() == diff


@pytest.mark.parametrize("headers", [{}, {"ETag": 'W/"library-version"'}])
@pytest.mark.asyncio
async def test_interrupted_transfer_removes_only_its_own_staging(download_args, headers):
    root = download_args["directory"]
    retained = root / "already-delivered.mp4"
    retained.write_bytes(b"existing file")
    requests = []

    def response(request):
        requests.append(request)
        assert "Range" not in request.headers and "If-Range" not in request.headers
        return httpx.Response(200, stream=InterruptedStream(b"m"), headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        with pytest.raises(httpx.ReadError, match="Fixture stream interrupted"):
            await download_original(client, **download_args)
    assert len(requests) == 3
    assert staged_entries(root) == [retained]
    assert retained.read_bytes() == b"existing file"


@pytest.mark.parametrize(
    "failure", ["connect-timeout", "header-write", "write-timeout", "header-read", "body-read", "empty-body"]
)
@pytest.mark.asyncio
async def test_download_retries_from_zero_after_an_early_interruption(download_args, failure):
    root = download_args["directory"]
    requests = []

    def response(request):
        requests.append(request)
        assert str(request.url) == f"{download_args['endpoint']}/artifacts/{download_args['artifact_id']}"
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        assert "Range" not in request.headers and "If-Range" not in request.headers
        assert not list(root.rglob("*.mp4"))
        if len(requests) == 1:
            if failure == "connect-timeout":
                raise httpx.ConnectTimeout("Fixture connection timed out", request=request)
            if failure == "header-write":
                raise httpx.WriteError("Fixture request interrupted", request=request)
            if failure == "write-timeout":
                raise httpx.WriteTimeout("Fixture request timed out", request=request)
            if failure == "header-read":
                raise httpx.ReadError("Fixture headers interrupted", request=request)
            stream = InterruptedStream(b"") if failure == "body-read" else httpx.ByteStream(b"")
            return httpx.Response(200, stream=stream, headers={"Content-Type": "video/mp4"})
        assert len(requests) == 2
        return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        path = await download_original(client, **download_args)
    assert len(requests) == 2
    assert path.suffix == ".mp4" and path.read_bytes() == b"mp4"


@pytest.mark.parametrize("etag", [None, 'W/"library-version"'], ids=["missing", "weak"])
@pytest.mark.parametrize("interrupted", [True, False], ids=["read-error", "short-body"])
@pytest.mark.asyncio
async def test_partial_download_restarts_without_a_strong_validator(download_args, etag, interrupted):
    requests = []

    def respond(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        assert "Range" not in request.headers and "If-Range" not in request.headers
        headers = {"Content-Type": "video/mp4"}
        if etag is not None:
            headers["ETag"] = etag
        if len(requests) == 1:
            stream = InterruptedStream(b"m") if interrupted else httpx.ByteStream(b"m")
            return httpx.Response(200, stream=stream, headers=headers)
        assert len(requests) == 2
        return httpx.Response(200, content=b"mp4", headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        path = await download_original(client, **download_args)
    assert len(requests) == 2
    assert path.suffix == ".mp4" and path.read_bytes() == b"mp4"


def connection_failure(request, cause):
    # AnyIO wraps address failures in OSError before httpcore and HTTPX map them.
    if isinstance(cause, (ConnectionRefusedError, ExceptionGroup)):
        try:
            raise OSError("Fixture address attempts failed") from cause
        except OSError as wrapped:
            cause = wrapped
    try:
        raise httpcore.ConnectError("Fixture connection failed") from cause
    except httpcore.ConnectError as core:
        raise httpx.ConnectError("Fixture connection failed", request=request) from core


@pytest.mark.parametrize("resume", [False, True], ids=["before-first-byte", "during-range-resume"])
@pytest.mark.asyncio
async def test_download_retries_connection_refusal_during_restart(download_args, monkeypatch, resume):
    calls, delays = [], []
    etag = '"library-version"'

    async def pause(seconds):
        delays.append(seconds)

    def respond(request):
        attempt = len(calls)
        calls.append(request)
        assert str(request.url) == f"{download_args['endpoint']}/artifacts/{download_args['artifact_id']}"
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        if resume and attempt:
            assert request.headers["Range"] == "bytes=1-" and request.headers["If-Range"] == etag
        else:
            assert "Range" not in request.headers and "If-Range" not in request.headers
        if resume and attempt == 0:
            return httpx.Response(
                200, stream=InterruptedStream(b"m"), headers={"ETag": etag, "Content-Type": "video/mp4"}
            )
        if attempt == int(resume):
            refused = ConnectionRefusedError(errno.ECONNREFUSED, "Fixture station restarting")
            cause = (
                ExceptionGroup(
                    "Fixture IPv6 and IPv4 attempts", [OSError(errno.ENETUNREACH, "Fixture route"), refused]
                )
                if resume
                else refused
            )
            connection_failure(request, cause)
        assert delays == [2 if resume else 1]
        if resume:
            return httpx.Response(206, content=b"p4", headers={"ETag": etag, "Content-Range": "bytes 1-2/3"})
        return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})

    monkeypatch.setattr(mcp_artifact_download.asyncio, "sleep", pause)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        path = await download_original(client, **download_args)
    assert len(calls) == 2 + int(resume)
    assert path.suffix == ".mp4" and path.read_bytes() == b"mp4"


@pytest.mark.parametrize(
    ("cause", "max_seconds", "expected_delays"),
    [
        (ConnectionRefusedError(errno.ECONNREFUSED, "Fixture offline"), 600, [1, 2]),
        (ConnectionRefusedError(errno.ECONNREFUSED, "Fixture offline"), 1, []),
        (ssl.SSLCertVerificationError(1, "Synthetic certificate verification failure"), 600, []),
        (PermissionError(errno.EACCES, "Synthetic network permission failure"), 600, []),
    ],
    ids=["retry-cap", "deadline", "tls-verification", "network-permission"],
)
@pytest.mark.asyncio
async def test_download_connection_retries_preserve_failures_and_limits(
    download_args, monkeypatch, cause, max_seconds, expected_delays
):
    calls, delays = [], []

    async def pause(seconds):
        delays.append(seconds)

    def respond(request):
        calls.append(request)
        connection_failure(request, cause)

    monkeypatch.setattr(mcp_artifact_download, "MAX_SECONDS", max_seconds)
    monkeypatch.setattr(mcp_artifact_download.asyncio, "sleep", pause)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(httpx.ConnectError, match="Fixture connection failed"):
            await download_original(client, **download_args)
    assert len(calls) == len(expected_delays) + 1 and delays == expected_delays
    assert not staged_entries(download_args["directory"])


@pytest.mark.parametrize("resume", [False, True], ids=["full", "resumed"])
@pytest.mark.parametrize("matches", [True, False], ids=["verified", "digest-mismatch"])
@pytest.mark.parametrize("stream", [InterruptedStream, CloseInterruptedStream], ids=["read", "close"])
@pytest.mark.asyncio
async def test_download_checks_bytes_after_a_disconnect_at_the_end(download_args, resume, matches, stream):
    original = b"Original notes\n"
    delivered = original if matches else b"Modified notes\n"
    download_args.update(size_bytes=len(original), sha256=hashlib.sha256(original).hexdigest())
    calls = []
    etag = '"library-version"'
    headers = {"ETag": etag, "Content-Type": "text/plain"}

    def respond(request):
        calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        if len(calls) == 1:
            assert "Range" not in request.headers and "If-Range" not in request.headers
            initial = delivered[:1] if resume else delivered
            return httpx.Response(200, stream=stream(initial), headers=headers)
        assert resume and len(calls) == 2
        assert request.headers["Range"] == "bytes=1-" and request.headers["If-Range"] == etag
        content_range = f"bytes 1-{len(original) - 1}/{len(original)}"
        return httpx.Response(
            206,
            stream=stream(delivered[1:]),
            headers={**headers, "Content-Range": content_range},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if matches:
            path = await download_original(client, **download_args)
            assert path.suffix == ".txt" and path.read_bytes() == original
        else:
            with pytest.raises(ValueError, match="SHA-256"):
                await download_original(client, **download_args)
            assert not staged_entries(download_args["directory"])
    assert len(calls) == 1 + int(resume)


@pytest.mark.parametrize(
    ("status", "resume", "retry_after", "delay", "close_error"),
    [
        (429, False, "2", 2, False),
        (503, True, "2", 2, False),
        (429, True, "Thu, 01 Jan 2026 00:00:02 GMT", 2, False),
        (502, False, None, 1, False),
        (503, True, None, 2, False),
        (504, True, "Thu, 01 Jan 2026 00:00:02 GMT", 2, False),
        (504, False, "Thu Jan  1 00:00:02 2026", 2, False),
        pytest.param(429, True, "2", 2, True, id="close-error-after-retry-hint"),
    ],
)
@pytest.mark.asyncio
async def test_download_retries_busy_and_gateway_responses(
    download_args, monkeypatch, status, resume, retry_after, delay, close_error
):
    calls, delays, closed = [], [], []
    etag = '"library-version"'

    class BusyBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("A busy response is not part of the original file")
            yield b""

        async def aclose(self):
            closed.append(True)
            if close_error:
                raise httpx.CloseError("Fixture busy response close interrupted")

    async def pause(seconds):
        assert closed == [True]
        delays.append(seconds)

    def respond(request):
        attempt = len(calls)
        calls.append(request)
        assert str(request.url) == f"{download_args['endpoint']}/artifacts/{download_args['artifact_id']}"
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        if resume and attempt:
            assert request.headers["Range"] == "bytes=1-" and request.headers["If-Range"] == etag
        else:
            assert "Range" not in request.headers and "If-Range" not in request.headers
        if resume and attempt == 0:
            return httpx.Response(
                200, stream=InterruptedStream(b"m"), headers={"ETag": etag, "Content-Type": "video/mp4"}
            )
        if attempt == int(resume):
            headers = {} if retry_after is None else {"Retry-After": retry_after}
            return httpx.Response(status, headers=headers, stream=BusyBody())
        assert delays == [delay]
        if resume:
            return httpx.Response(206, content=b"p4", headers={"ETag": etag, "Content-Range": "bytes 1-2/3"})
        return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})

    monkeypatch.setattr(mcp_artifact_download.asyncio, "sleep", pause)
    monkeypatch.setattr(mcp_artifact_download.time, "time", lambda: 1_767_225_600)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        path = await download_original(client, **download_args)
    assert len(calls) == 2 + int(resume)
    assert path.suffix == ".mp4" and path.read_bytes() == b"mp4"


@pytest.mark.parametrize(
    ("status", "retry_after", "attempts", "expected_delays"),
    [
        (429, None, 1, []),
        (429, "soon", 1, []),
        (502, "soon", 1, []),
        (503, "1000000", 1, []),
        (503, "Fri, 02 Jan 2026 00:00:00 GMT", 1, []),
        (401, "1", 1, []),
        (429, "0", 3, [0, 0]),
        (504, None, 3, [1, 2]),
    ],
)
@pytest.mark.asyncio
async def test_download_stops_when_retry_after_cannot_be_used(
    download_args, monkeypatch, status, retry_after, attempts, expected_delays
):
    calls, delays = [], []

    async def pause(seconds):
        delays.append(seconds)

    def respond(request):
        calls.append(request)
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return httpx.Response(status, headers=headers)

    monkeypatch.setattr(mcp_artifact_download.asyncio, "sleep", pause)
    monkeypatch.setattr(mcp_artifact_download.time, "time", lambda: 1_767_225_600)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match=f"HTTP {status}"):
            await download_original(client, **download_args)
    assert len(calls) == attempts and not staged_entries(download_args["directory"])
    assert delays == expected_delays


@pytest.mark.parametrize(
    ("status", "content", "response_headers", "error"),
    [
        (206, b"p4", {}, None),
        (206, b"p4", {"Content-Range": "bytes 0-1/3"}, "range or validator"),
        (206, b"p4", {"Content-Range": "bytes 1-2/4"}, "range or validator"),
        (206, b"p4", {"ETag": '"changed"'}, "range or validator"),
        (206, b"p4", {"Content-Encoding": "gzip"}, "length or encoding"),
        (206, b"XX", {}, "SHA-256"),
        (200, b"mp4", {"ETag": '"changed"'}, None),
        (200, b"mp5", {"ETag": '"changed"'}, "SHA-256"),
        (307, b"", {"Location": "https://another.example/redirect"}, "HTTP 307"),
    ],
)
@pytest.mark.asyncio
async def test_interrupted_download_validates_the_resumed_representation(
    download_args, status, content, response_headers, error
):
    root = download_args["directory"]
    etag = '"library-version"'
    requests = []

    def response(request):
        requests.append(request)
        assert str(request.url) == f"{download_args['endpoint']}/artifacts/{download_args['artifact_id']}"
        assert request.headers["Authorization"] == f"Bearer {download_args['token']}"
        assert request.headers["Accept-Encoding"] == "identity"
        assert not list(root.rglob("*.mp4"))
        if len(requests) == 1:
            assert "Range" not in request.headers
            return httpx.Response(
                200,
                stream=InterruptedStream(b"m"),
                headers={"Content-Type": "video/mp4", "Content-Length": "3", "ETag": etag},
            )
        assert len(requests) == 2
        assert request.headers["Range"] == "bytes=1-"
        assert request.headers["If-Range"] == etag
        headers = {"ETag": etag, "Content-Type": "video/mp4", "Content-Length": str(len(content))}
        if status == 206:
            headers["Content-Range"] = "bytes 1-2/3"
        return httpx.Response(status, stream=httpx.ByteStream(content), headers=headers | response_headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response), follow_redirects=True) as client:
        if error:
            with pytest.raises(ValueError, match=error):
                await download_original(client, **download_args)
            assert not staged_entries(root)
        else:
            path = await download_original(client, **download_args)
            assert path.suffix == ".mp4" and path.read_bytes() == b"mp4"
            assert list(root.rglob("*.mp4")) == [path]
    assert len(requests) == 2


@pytest.mark.parametrize("early_failure", [False, True], ids=["resumes-only", "restart-then-resume"])
@pytest.mark.asyncio
async def test_interrupted_download_has_a_bounded_number_of_resume_requests(download_args, early_failure):
    requests = []
    content = b"mp4-video"
    etag = '"library-version"'
    download_args.update(size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())

    def response(request):
        attempt = len(requests)
        requests.append(request)
        assert attempt < 3
        if early_failure and attempt == 0:
            assert "Range" not in request.headers
            raise httpx.ReadError("Fixture stream interrupted", request=request)
        offset = attempt - int(early_failure)
        headers = {"ETag": etag, "Content-Length": str(len(content) - offset)}
        if offset:
            assert request.headers["Range"] == f"bytes={offset}-"
            assert request.headers["If-Range"] == etag
            headers["Content-Range"] = f"bytes {offset}-{len(content) - 1}/{len(content)}"
        return httpx.Response(
            206 if offset else 200, stream=InterruptedStream(content[offset : offset + 1]), headers=headers
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        with pytest.raises(httpx.ReadError, match="Fixture stream interrupted"):
            await download_original(client, **download_args)
    assert len(requests) == 3
    assert not staged_entries(download_args["directory"])


@pytest.mark.asyncio
async def test_download_reuses_an_expired_slot_and_keeps_recent_attachments(download_args):
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        expired, *recent = [await download_original(client, **download_args) for _ in range(4)]
        yesterday = time.time() - 25 * 60 * 60
        os.utime(expired, (yesterday, yesterday))
        still_retained = time.time() - 23 * 60 * 60
        os.utime(recent[0], (still_retained, still_retained))
        replacement = await download_original(client, **download_args)
    assert replacement.parent == expired.parent and replacement != expired
    assert not expired.exists()
    assert all(path.read_bytes() == b"mp4" for path in [*recent, replacement])


@pytest.mark.parametrize("empty_slot", [False, True], ids=["partial", "empty"])
@pytest.mark.asyncio
async def test_download_reuses_an_expired_slot_after_the_transfer_process_exits(download_args, empty_slot):
    root = download_args["directory"]
    script = """
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import mcp_artifact_download
from mcp_artifact_download import download_original

class Interrupted(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"m"
        os._exit(17)

args = json.load(sys.stdin)
args["directory"] = Path(args["directory"])
if args.pop("empty_slot"):
    claim = mcp_artifact_download._claim_staging_slot

    def exit_after_reservation(directory):
        claim(directory)
        os._exit(17)

    mcp_artifact_download._claim_staging_slot = exit_after_reservation

async def transfer():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Interrupted()))
    async with httpx.AsyncClient(transport=transport) as client:
        await download_original(client, **args)

asyncio.run(transfer())
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", script],
        input=json.dumps({**download_args, "directory": str(root), "empty_slot": empty_slot}),
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert child.returncode == 17, child.stderr
    abandoned = root / "ai-station-download-1"
    staged = list(abandoned.iterdir())
    if empty_slot:
        assert not staged
    else:
        [partial] = staged
        assert partial.suffix == ".part"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"mp4"))
    ) as client:
        recent = [await download_original(client, **download_args) for _ in range(3)]
        with pytest.raises(ValueError, match="staging slots are full"):
            await download_original(client, **download_args)
        yesterday = time.time() - 25 * 60 * 60
        os.utime(abandoned if empty_slot else partial, (yesterday, yesterday))
        replacement = await download_original(client, **download_args)

    assert replacement.parent == abandoned
    assert list(abandoned.iterdir()) == [replacement]
    assert all(path.read_bytes() == b"mp4" for path in [*recent, replacement])


@pytest.mark.parametrize("unmanaged_suffix", [".mp4", ".part"])
@pytest.mark.asyncio
async def test_prune_command_preserves_unmanaged_staging_and_open_transfers(
    download_args, monkeypatch, capsys, unmanaged_suffix
):
    root = download_args["directory"]
    yesterday = time.time() - 25 * 60 * 60
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})
        )
    ) as client:
        expired = await download_original(client, **download_args)

    legacy = root / "ai-station-download-2" / f"{uuid4()}{unmanaged_suffix}"
    legacy.parent.mkdir(mode=0o700)
    legacy.write_bytes(b"unmanaged older attachment")
    os.utime(legacy, (yesterday, yesterday))
    outside = root.parent / "outside.mp4"
    outside.write_bytes(b"outside file")
    os.utime(outside, (yesterday, yesterday))
    third = root / "ai-station-download-3"
    third.mkdir(mode=0o700)
    linked = third / expired.name
    os.link(outside, linked)

    monkeypatch.setenv("AI_STATION_MCP_DOWNLOAD_DIR", str(root))
    monkeypatch.setattr(sys, "argv", ["mcp_artifact_download.py", "--prune-expired"])

    class VideoStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            [partial] = [path for path in root.rglob("*.part") if path != legacy]
            os.utime(partial, (yesterday, yesterday))
            mcp_artifact_download.main()
            assert partial.exists()
            yield b"mp4"

    def response(_request):
        # Age the completed file after the new download has reserved its slot.
        os.utime(expired, (yesterday, yesterday))
        return httpx.Response(200, stream=VideoStream(), headers={"Content-Type": "video/mp4"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        new = await download_original(client, **download_args)
    assert capsys.readouterr().out == "Reclaimed 1 expired staging slot(s).\n"
    assert not expired.exists() and not expired.parent.exists()
    assert new.read_bytes() == b"mp4"
    assert legacy.read_bytes() == b"unmanaged older attachment"
    assert linked.read_bytes() == outside.read_bytes() == b"outside file"


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks on Windows requires a configured privilege")
@pytest.mark.asyncio
async def test_prune_does_not_follow_symlinked_slots_or_remove_symlinked_files(download_args, tmp_path):
    root = download_args["directory"]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})
        )
    ) as client:
        valid = await download_original(client, **download_args)

    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    target = other / valid.name
    target.write_bytes(b"unmanaged file")
    yesterday = time.time() - 25 * 60 * 60
    os.utime(target, (yesterday, yesterday))

    linked_slot = root / "ai-station-download-2"
    linked_slot.symlink_to(other, target_is_directory=True)
    linked_file = root / "ai-station-download-3" / valid.name
    linked_file.parent.mkdir(mode=0o700)
    linked_file.symlink_to(target)
    os.utime(linked_file, (yesterday, yesterday), follow_symlinks=False)

    assert mcp_artifact_download.prune_expired(root) == 0
    assert linked_slot.is_symlink() and linked_file.is_symlink()
    assert target.read_bytes() == b"unmanaged file" and valid.read_bytes() == b"mp4"


@pytest.mark.parametrize("link_type", ["hardlink", "symlink"])
def test_prune_requires_an_owned_regular_staging_lock(download_args, tmp_path, link_type):
    if link_type == "symlink" and os.name == "nt":
        pytest.skip("Creating symlinks on Windows requires a configured privilege")
    root = download_args["directory"]
    separate = tmp_path / "ordinary-file.txt"
    separate.write_bytes(b"an unrelated synthetic file")
    lock = root / STAGING_LOCK_NAME
    if link_type == "hardlink":
        os.link(separate, lock)
    else:
        lock.symlink_to(separate)
    expired = root / "ai-station-download-1"
    expired.mkdir(mode=0o700)
    stamp = time.time() - 25 * 60 * 60
    os.utime(expired, (stamp, stamp))

    with pytest.raises((ValueError, OSError)):
        mcp_artifact_download.prune_expired(root)
    assert expired.is_dir()
    assert separate.read_bytes() == b"an unrelated synthetic file"


@pytest.mark.parametrize("expired_slots", ["none", "published", "empty"])
@pytest.mark.asyncio
async def test_concurrent_downloads_cannot_exceed_four_staging_slots(download_args, expired_slots):
    root = download_args["directory"]
    start = Barrier(6, timeout=5)
    request_count = 0
    count_lock = Lock()

    def response(_request):
        nonlocal request_count
        with count_lock:
            request_count += 1
        return httpx.Response(200, content=b"mp4", headers={"Content-Type": "video/mp4"})

    if expired_slots == "published":
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            paths = [await download_original(client, **download_args) for _ in range(4)]
        yesterday = time.time() - 25 * 60 * 60
        for path in paths:
            os.utime(path, (yesterday, yesterday))
        request_count = 0
    elif expired_slots == "empty":
        yesterday = time.time() - 25 * 60 * 60
        for slot in mcp_artifact_download._staging_slots(root):
            slot.mkdir(mode=0o700)
            os.utime(slot, (yesterday, yesterday))

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            try:
                return await download_original(client, **download_args)
            except ValueError as exc:
                assert "staging slots are full" in str(exc)
                return None

    def concurrent_fetch(_index):
        start.wait()
        return asyncio.run(fetch())

    with ThreadPoolExecutor(max_workers=6) as pool:
        paths = {path for path in pool.map(concurrent_fetch, range(6)) if path is not None}
    assert request_count == len(paths) == 4
    assert set(root.rglob("*.mp4")) == paths
