"""Ingress and lifecycle for the account-authenticated MCP surface."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from ipaddress import ip_address
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from anyio import CancelScope, create_task_group, move_on_after, sleep_forever
from anyio.lowlevel import checkpoint
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.routing import Route, compile_path
from starlette.types import Message, Receive, Send

from app.config import get_settings
from app.db import sqlite_busy
from app.mcp_credentials import TOKEN_PATTERN
from app.mcp_limits import Admission
from app.mcp_operations import integration_session
from app.mcp_transfer import ArtifactDeliveryInterrupted, download_artifact
from app.private_access import access_origins, canonical_origin, private_ipv4

log = logging.getLogger("uvicorn.error.mcp")
MAX_BODY = 2 * 1024 * 1024
REQUEST_BODY_TIMEOUT = 30.0
INGRESS_AUTH_TIMEOUT = 2.0
PROTOCOL_SEND_TIMEOUT = 30.0
ARTIFACT_PREPARE_TIMEOUT = 30.0
ARTIFACT_AUTH_TIMEOUT = 1.0
ARTIFACT_SEND_TIMEOUT = 30.0
MAX_ENVELOPE_ERROR_BYTES = 32 * 1024
ENVELOPE_ERRORS = {
    -32700: "Parse error",
    -32602: "Invalid request envelope",
    -32600: "Body must be a single JSON-RPC request or notification object",
}
PROTOCOL_PATHS = ("/mcp", "/mcp/")
DOWNLOAD_PATH = "/mcp/artifacts/{artifact_id:uuid}"
DOWNLOAD_PATTERN = compile_path(DOWNLOAD_PATH)[0]


def is_mcp_download(path):
    return DOWNLOAD_PATTERN.fullmatch(path) is not None


def is_mcp_surface(path):
    return path in PROTOCOL_PATHS or is_mcp_download(path)


def trusted_proxy_reports_https(request, settings):
    if not settings.mcp_proxy_peer or settings.lan_host or not request.client:
        return False
    try:
        peer = ip_address(settings.mcp_proxy_peer)
    except ValueError:
        return False
    return (
        (peer.is_loopback or private_ipv4(str(peer)))
        and request.client.host == str(peer)
        and request.headers.getlist("x-forwarded-proto") == ["https"]
    )


def origin_for(request, *, configured_origins=None, control=None):
    settings = get_settings()
    authorities = request.headers.getlist("host")
    if len(authorities) != 1 or not authorities[0].isascii():
        raise HTTPException(400, "Invalid MCP Host header")
    host = authorities[0].lower()
    local = {f"{name}:{settings.port}" for name in ("127.0.0.1", "localhost", "[::1]")}
    if settings.port == 80:
        local.update(("127.0.0.1", "localhost", "[::1]"))
    scheme = request.scope["scheme"]
    forwarded = request.headers.getlist("x-forwarded-proto")
    loopback = host in local and scheme == "http"
    if loopback:
        if settings.lan_host:
            raise HTTPException(403, "MCP requires private HTTPS while the plaintext LAN listener is active")
        if forwarded:
            raise HTTPException(403, "Use the configured private HTTPS endpoint for forwarded MCP requests")
    elif forwarded:
        if not trusted_proxy_reports_https(request, settings):
            raise HTTPException(403, "MCP HTTPS forwarding requires the configured proxy peer")
        scheme = "https"
    origin = canonical_origin(f"{scheme}://{host}")
    if not loopback:
        origins = access_origins(control) if configured_origins is None else configured_origins
        configured = {canonical_origin(value) for value in origins}
        if origin not in configured:
            if any(canonical_origin(f"{urlsplit(value).scheme}://{host}") == value for value in configured):
                raise HTTPException(403, "MCP requires an authorized HTTPS origin")
            raise HTTPException(400, "Invalid MCP Host header")
        if scheme != "https":
            raise HTTPException(403, "MCP requires an authorized HTTPS origin")
    supplied = request.headers.getlist("origin")
    if (supplied and [canonical_origin(value) for value in supplied] != [origin]) or (
        request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "Invalid MCP Origin header")
    return origin


def bearer(request):
    values = request.headers.getlist("authorization")
    scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(401, "An active integration credential is required")
    return token


def authorize(request):
    origin_for(request)
    token = bearer(request)
    with integration_session(request.app, token) as (_, _, identity):
        return identity


async def run_ingress_lookup(operation, request):
    try:
        return await run_in_threadpool(operation, request)
    except OperationalError as exc:
        if not sqlite_busy(exc):
            raise
        raise HTTPException(
            503, "AI Station is saving changes. Please try again in a moment.", headers={"Retry-After": "1"}
        ) from exc


async def read_authority(request, lookup):
    with request.app.state.mcp_admission.authorization_slot():
        return await run_ingress_lookup(lookup, request)


async def require_request_authority(request, *, timeout=None, lookup=None):
    admission = request.app.state.mcp_admission
    if timeout is None:
        timeout = INGRESS_AUTH_TIMEOUT
    check = admission.start_authorization(read_authority, request, lookup or authorize)
    # The lookup owns its slot until the worker exits, even after the response returns.
    done, _ = await asyncio.wait({check}, timeout=timeout)
    if not done:
        raise HTTPException(
            503, "MCP authorization did not complete. Retry the same request.", headers={"Retry-After": "1"}
        )
    return check.result()


def failure(exc, correlation, identity):
    headers = {"Cache-Control": "no-store", "X-Request-ID": correlation, "X-Content-Type-Options": "nosniff"}
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = 'Bearer realm="AI Station MCP"'
    if exc.headers and "Retry-After" in exc.headers:
        headers["Retry-After"] = exc.headers["Retry-After"]
    fields = {"correlation_id": correlation, "status_code": exc.status_code}
    if identity is not None:
        fields["integration_id"] = identity.id
    log.info("mcp_http_denied %s", json.dumps(fields))
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)


def observe_response(request, identity, correlation, surface, send):
    admission = request.app.state.mcp_admission
    started = monotonic()
    status = None

    async def respond(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
            if surface == "artifact":
                admission.record_response(identity, correlation, surface, status)
                log.info(
                    "mcp_artifact_response %s",
                    json.dumps(
                        {
                            "integration_id": identity.id,
                            "correlation_id": correlation,
                            "artifact_id": str(request.path_params["artifact_id"]),
                            "method": request.method,
                            "status_code": status,
                            "elapsed_ms": round((monotonic() - started) * 1000, 3),
                        },
                        separators=(",", ":"),
                    ),
                )
        await send(message)
        # SSE headers or progress can arrive before the tool result.
        if (
            surface == "protocol"
            and status is not None
            and message["type"] == "http.response.body"
            and not message.get("more_body")
            and not getattr(request.state, "mcp_client_disconnected", False)
        ):
            admission.record_response(
                identity,
                correlation,
                surface,
                status,
                tool_error=getattr(request.state, "mcp_tool_error", None),
            )

    return respond


def bound_response_send(send, exchange, timeout, event, details):
    async def respond(message):
        try:
            with move_on_after(timeout) as limit:
                await send(message)
        except OSError:
            reason = "disconnected"
        else:
            if not limit.cancelled_caught:
                return
            reason = "send_timeout"
        log.info(
            "%s %s",
            event,
            json.dumps({**details, "reason": reason}, separators=(",", ":")),
        )
        # Unwind the exchange so the outer delivery observer stops at the failed write.
        exchange.cancel()
        await checkpoint()

    return respond


async def send_bounded_failure(request, exc, correlation, identity, send, *, surface):
    details = {"correlation_id": correlation, "surface": surface}
    if identity is not None:
        details["integration_id"] = identity.id
    timeout = ARTIFACT_SEND_TIMEOUT if surface == "artifact" else PROTOCOL_SEND_TIMEOUT
    with CancelScope() as exchange:
        send = bound_response_send(send, exchange, timeout, "mcp_http_failure_interrupted", details)
        if surface == "protocol" and identity is not None and request.method == "POST":
            send = observe_response(request, identity, correlation, surface, send)
        await failure(exc, correlation, identity)(request.scope, request.receive, send)


def private_envelope_error(body: bytearray | None) -> tuple[int, str] | None:
    """Return a request-independent JSON-RPC error for a rejected envelope."""
    if body is None:
        return -32600, "Invalid request"
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("jsonrpc") != "2.0"
        or "id" not in value
        or value["id"] is not None
    ):
        return None
    error = value.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if type(code) is int and code in ENVELOPE_ERRORS:
        return code, ENVELOPE_ERRORS[code]
    return None


def protect_sdk_errors(send: Send, integration_id: str, correlation: str) -> Send:
    # The SDK owns validation. Its legacy envelope errors embed Pydantic input previews.
    start: Message | None = None
    body: bytearray | None = bytearray()

    async def respond(message: Message):
        nonlocal start, body
        if message["type"] == "http.response.start" and message["status"] == 400:
            content_type = Headers(raw=message.get("headers", [])).get("content-type", "")
            if content_type.partition(";")[0].strip().lower() == "application/json":
                start = message
                return
        if start is None or message["type"] != "http.response.body":
            await send(message)
            return
        chunk = message.get("body", b"")
        if body is not None:
            if len(body) + len(chunk) > MAX_ENVELOPE_ERROR_BYTES:
                body = None
            else:
                body.extend(chunk)
        if message.get("more_body", False):
            return

        error = private_envelope_error(body)
        if error is None:
            payload = bytes(body or b"")
        else:
            code, detail = error
            payload = JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": detail}}
            ).body
            start["headers"] = [
                *(pair for pair in start.get("headers", []) if pair[0].lower() != b"content-length"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ]
            log.info(
                "mcp_envelope_rejected %s",
                json.dumps(
                    {"correlation_id": correlation, "integration_id": integration_id, "error_code": code}
                ),
            )
        await send(start)
        await send({**message, "body": payload})
        start = None

    return respond


class RequestBodyTimeout(Exception):
    pass


class RequestBodyDisconnected(Exception):
    pass


def receive_with_body_deadline(request: Request, receive: Receive) -> Receive:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + REQUEST_BODY_TIMEOUT
    body_complete = False

    async def read() -> Message:
        nonlocal body_complete
        if body_complete:
            # After the SDK buffers the request, receive is used for disconnects.
            message = await receive()
            if message["type"] == "http.disconnect":
                # Uvicorn can return normally from a write after losing the connection.
                request.state.mcp_client_disconnected = True
            return message
        if loop.time() >= deadline:
            raise RequestBodyTimeout
        timer = asyncio.timeout_at(deadline)
        try:
            async with timer:
                message = await receive()
        except TimeoutError:
            if timer.expired():
                raise RequestBodyTimeout from None
            raise
        if message["type"] == "http.disconnect":
            raise RequestBodyDisconnected
        body_complete = message["type"] != "http.request" or not message.get("more_body", False)
        if body_complete and request.method == "POST":
            # The credential or endpoint policy can change while the body arrives.
            # Recheck before the SDK dispatches even initialization and discovery.
            request.state.mcp_integration = await require_request_authority(request)
        return message

    return read


class ProtocolEndpoint:
    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        correlation = str(uuid4())
        identity = None
        try:
            identity = await require_request_authority(request)
            request.state.mcp_correlation = correlation
            if request.method == "POST":
                length = request.headers.get("content-length")
                if length is not None:
                    if len(length) > 10 or not length.isascii() or not length.isdigit():
                        raise HTTPException(400, "Invalid MCP Content-Length header")
                    if int(length) > MAX_BODY:
                        raise HTTPException(413, "MCP request exceeds the body-size limit")
            manager = getattr(request.app.state, "mcp_manager", None)
            if manager is None:
                raise HTTPException(503, "The installed control plane is missing the MCP transport")
            active = request.app.state.mcp_admission.slot(identity.id)
            active.__enter__()
        except HTTPException as exc:
            await send_bounded_failure(request, exc, correlation, identity, send, surface="protocol")
            return

        async def respond(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *(pair for pair in message.get("headers", []) if pair[0].lower() != b"cache-control"),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-request-id", correlation.encode("ascii")),
                ]
            await protocol_send(message)

        with CancelScope() as exchange:
            try:
                bounded_send = bound_response_send(
                    send,
                    exchange,
                    PROTOCOL_SEND_TIMEOUT,
                    "mcp_protocol_interrupted",
                    {"integration_id": identity.id, "correlation_id": correlation},
                )
                protocol_send = (
                    observe_response(request, identity, correlation, "protocol", bounded_send)
                    if request.method == "POST"
                    else bounded_send
                )
                if request.method in {"GET", "HEAD"}:
                    # Progress travels on the POST response. A stateless GET stream has no sender.
                    await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, respond)
                else:
                    await manager.handle_request(
                        scope,
                        receive_with_body_deadline(request, receive),
                        protect_sdk_errors(respond, identity.id, correlation),
                    )
            except HTTPException as exc:
                await failure(exc, correlation, identity)(scope, receive, protocol_send)
            except RequestBodyTimeout:
                result = failure(
                    HTTPException(408, "MCP request body did not arrive in time"), correlation, identity
                )
                if scope.get("http_version") in {"1.0", "1.1"}:
                    result.headers["Connection"] = "close"
                if request.method != "POST":
                    protocol_send = observe_response(request, identity, correlation, "protocol", bounded_send)
                await result(scope, receive, protocol_send)
            except RequestBodyDisconnected:
                log.info(
                    "mcp_body_disconnected %s",
                    json.dumps({"correlation_id": correlation, "integration_id": identity.id}),
                )
                # Finish the ASGI response for middleware without recording a client reply.
                protocol_send = bounded_send
                await Response(status_code=400)(scope, receive, respond)
            finally:
                active.__exit__(None, None, None)


def original(request: Request):
    token = bearer(request)
    artifact_id = request.path_params["artifact_id"]
    with integration_session(request.app, token) as (session, _, identity):
        download = download_artifact(session, identity, artifact_id)
    response = download.response()
    return download, response, response.open_original()


def confirm_original(request, download):
    token = bearer(request)
    artifact_id = request.path_params["artifact_id"]
    with integration_session(request.app, token) as (session, control, identity):
        origin_for(request, control=control)
        if download_artifact(session, identity, artifact_id) != download:
            raise HTTPException(409, "The Library record changed while preparing the download")


@asynccontextmanager
async def prepare_original(request, identity, interruptible):
    admission = request.app.state.mcp_admission
    active = admission.slot(identity.id, download=True)
    active.__enter__()

    def abandon_preparation(finished):
        try:
            if not finished.cancelled() and finished.exception() is None:
                _, _, source = finished.result()
                source.close()
        finally:
            active.__exit__(None, None, None)

    preparation = None
    try:
        preparation = admission.start_download_preparation(run_ingress_lookup, original, request)
        with interruptible():
            done, _ = await asyncio.wait({preparation}, timeout=ARTIFACT_PREPARE_TIMEOUT)
        if not done:
            raise HTTPException(
                503,
                "AI Station is still verifying the original. Retry this download.",
                headers={"Retry-After": "1"},
            )
        download, response, source = preparation.result()
        preparation = None  # The request now owns the descriptor.
        with source:
            yield download, response, source
    finally:
        if preparation is None:
            active.__exit__(None, None, None)
        elif preparation.done():
            abandon_preparation(preparation)
        else:
            # The worker may still be opening the descriptor after the response stops waiting.
            preparation.add_done_callback(abandon_preparation)


async def deliver_original(request, send, correlation, identity):
    disconnected = False
    active_wait = None
    interruption = None
    rejection = None
    async with create_task_group() as transfer:

        async def watch_disconnect():
            nonlocal disconnected
            while (await request.receive())["type"] != "http.disconnect":
                pass
            disconnected = True
            if active_wait is not None:
                active_wait.cancel()

        @contextmanager
        def interruptible(timeout=None):
            nonlocal active_wait
            if disconnected:
                raise ArtifactDeliveryInterrupted("disconnected")
            # Keep cancellation inside the wait so FileResponse can close its
            # duplicate descriptor during ordinary exception unwinding.
            with move_on_after(timeout) as wait:
                active_wait = wait
                try:
                    yield
                finally:
                    active_wait = None
            if wait.cancelled_caught:
                raise ArtifactDeliveryInterrupted("disconnected" if disconnected else "send_timeout")

        async def send_with_deadline(message):
            try:
                # Bound a stalled write while allowing long transfers that are still making progress.
                with interruptible(ARTIFACT_SEND_TIMEOUT):
                    await send(message)
            except OSError as exc:
                raise ArtifactDeliveryInterrupted("disconnected") from exc

        transfer.start_soon(watch_disconnect)
        try:
            async with prepare_original(request, identity, interruptible) as (download, response, source):
                response.headers["X-Request-ID"] = correlation

                async def authorize():
                    with interruptible():
                        await require_request_authority(
                            request,
                            timeout=ARTIFACT_AUTH_TIMEOUT,
                            lookup=partial(confirm_original, download=download),
                        )

                # This exchange already owns the ASGI receive stream. FileResponse's
                # fallback watchdog must not race ours for the disconnect event.
                await response(
                    request.scope, sleep_forever, send_with_deadline, source=source, authorize=authorize
                )
        except HTTPException as exc:
            if disconnected:
                interruption = "disconnected"
            else:
                rejection = exc
        except ArtifactDeliveryInterrupted as exc:
            interruption = str(exc)
        finally:
            transfer.cancel_scope.cancel()
    if interruption:
        # Leave an incomplete HTTP response for the server to abort.
        log.info(
            "mcp_artifact_interrupted %s",
            json.dumps(
                {
                    "integration_id": identity.id,
                    "correlation_id": correlation,
                    "artifact_id": str(request.path_params["artifact_id"]),
                    "reason": interruption,
                },
                separators=(",", ":"),
            ),
        )
    elif rejection is not None:
        raise rejection


class DownloadEndpoint:
    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        correlation = str(uuid4())
        identity = None
        try:
            identity = await require_request_authority(request)
            send = observe_response(request, identity, correlation, "artifact", send)
            await deliver_original(request, send, correlation, identity)
        except HTTPException as exc:
            await send_bounded_failure(request, exc, correlation, identity, send, surface="artifact")


def install_routes(application):
    application.state.mcp_admission = Admission()
    protocol = ProtocolEndpoint()
    application.router.routes.extend(
        Route(path, protocol, methods=["GET", "POST", "DELETE"]) for path in PROTOCOL_PATHS
    )
    application.router.routes.append(Route(DOWNLOAD_PATH, DownloadEndpoint(), methods=["GET", "HEAD"]))


@asynccontextmanager
async def transport_lifespan(application):
    try:
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

        from app.mcp_protocol import build_server
    except ImportError as exc:
        log.warning("MCP transport unavailable. Could not import %s", exc.name or "an MCP dependency")
        manager = None
    else:
        manager = StreamableHTTPSessionManager(
            app=build_server(), stateless=True, json_response=False, max_request_body_size=MAX_BODY
        )
    if manager is None:
        yield
        return
    async with manager.run():
        application.state.mcp_manager = manager
        try:
            yield
        finally:
            application.state.mcp_manager = None
