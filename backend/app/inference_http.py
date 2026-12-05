"""OpenAI-compatible ingress over AI Station's existing private access transport."""

import asyncio
from threading import BoundedSemaphore
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.db import control_session_factory, read_projection
from app.inference_credentials import authenticate, authorized_endpoints
from app.mcp_credentials import INFERENCE_TOKEN_PATTERN, INTEGRATION_SECRET
from app.mcp_http import origin_for, require_request_authority

router = APIRouter(prefix="/v1", tags=["Managed inference"])
# This is only an HTTP body memory limit. Machine-wide inference admission is durable.
BODY_READERS = BoundedSemaphore(8)
_PATHS = frozenset({"/v1/models", "/v1/chat/completions", "/v1/embeddings"})


def is_inference_surface(path):
    return path in _PATHS


def headers_for(request_id):
    return {
        "Cache-Control": "no-store",
        "X-Request-ID": request_id,
        "X-Content-Type-Options": "nosniff",
    }


def error_response(request_id, status, message, code, *, retry_after=None):
    kind = {
        401: "authentication_error",
        403: "permission_error",
        429: "rate_limit_error",
    }.get(status, "invalid_request_error" if status < 500 else "server_error")
    headers = headers_for(request_id)
    if status == 401:
        headers["WWW-Authenticate"] = 'Bearer realm="AI Station Inference"'
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return JSONResponse(
        {"error": {"message": message, "type": kind, "param": None, "code": code}},
        status_code=status,
        headers=headers,
    )


def bearer(request):
    values = request.headers.getlist("authorization")
    scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not INFERENCE_TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(401, "An active inference credential is required")
    return token


def account_mode(request):
    return getattr(request.app.state, "account_access_enabled", False)


def discover(request):
    token = bearer(request)
    with control_session_factory()() as session:
        read_projection(session)
        origin_for(request, control=session)
        identity = authenticate(session, token, accounts_active=account_mode(request))
        if identity is None:
            raise HTTPException(401, "An active inference credential is required")
        return {
            "object": "list",
            "data": [
                {
                    "object": "model",
                    "id": row.alias,
                    "created": int(row.created_at.timestamp()),
                    "owned_by": "ai-station",
                }
                for row in session.scalars(authorized_endpoints(identity).order_by("alias"))
            ],
        }


def ingress_failure(request_id, error):
    if error.status_code == 401:
        return error_response(
            request_id, 401, "An active inference credential is required", "invalid_api_key"
        )
    if error.status_code in {400, 403}:
        return error_response(
            request_id, error.status_code, "Use an authorized inference origin", "invalid_origin"
        )
    return error_response(
        request_id,
        error.status_code,
        "Inference authorization is temporarily busy. Retry shortly.",
        "authorization_busy",
        retry_after=(error.headers or {}).get("Retry-After", "1"),
    )


@router.get("/models")
async def models(request: Request):
    request_id = str(uuid4())
    try:
        # Discovery shares bounded private ingress authorization with MCP. The
        # integration token, switch and model grants are evaluated separately.
        data = await require_request_authority(request, lookup=discover)
    except HTTPException as error:
        return ingress_failure(request_id, error)
    return JSONResponse(data, headers=headers_for(request_id))


def authorize_inference(request):
    token = bearer(request)
    with control_session_factory()() as session:
        read_projection(session)
        origin_for(request, control=session)
        if authenticate(session, token, accounts_active=account_mode(request)) is None:
            raise HTTPException(401, "An active inference credential is required")
    return token


async def request_body(request, model, maximum):
    from app.inference_admission import AdmissionError

    if not BODY_READERS.acquire(blocking=False):
        raise AdmissionError(429, "ingress_busy", "Too many inference uploads. Retry shortly.")
    try:
        return await read_body(request, model, maximum)
    finally:
        BODY_READERS.release()


async def read_body(request, model, maximum):
    from pydantic import ValidationError
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import ClientDisconnect

    from app.inference_admission import AdmissionError

    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise AdmissionError(415, "unsupported_content_type", "Send an application/json body")
    length = request.headers.get("content-length")
    if length is not None and (len(length) > 10 or not length.isascii() or not length.isdecimal()):
        raise AdmissionError(400, "invalid_body_length", "Invalid request body size")
    if length is not None and int(length) > maximum:
        raise AdmissionError(413, "body_too_large", "The inference body exceeds its size limit")
    try:
        data = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(chunk) > maximum - len(data):
                    raise AdmissionError(413, "body_too_large", "The inference body exceeds its size limit")
                data.extend(chunk)
    except TimeoutError:
        raise AdmissionError(
            408, "body_timeout", "The inference request body did not arrive in time"
        ) from None
    except ClientDisconnect:
        raise AdmissionError(499, "request_canceled", "The inference client disconnected") from None
    try:
        validated = await run_in_threadpool(model.model_validate_json, data)
        if INTEGRATION_SECRET.search(validated.model_dump_json()):
            raise AdmissionError(
                400, "credentials_in_input", "Remove integration credentials from the inference input"
            )
        return validated
    except ValidationError as error:
        # Never include Pydantic's input/context, potentially entire private messages.
        problem = error.errors(include_url=False, include_context=False, include_input=False)[0]
        field = str(problem["loc"][0]) if problem["loc"] else "request"
        if field not in model.model_fields:
            field = "request"
        raise AdmissionError(
            400, "invalid_request", f"Unsupported or invalid {field}. Check the model request format."
        ) from None


@router.post("/chat/completions")
async def chat_completions(request: Request):
    from ai_station_runner.inference_contract import MAX_BODY_BYTES, ChatCompletion

    from app.inference_admission import AdmissionError
    from app.inference_service import complete

    request_id = str(uuid4())
    try:
        token = await require_request_authority(request, lookup=authorize_inference)
    except HTTPException as error:
        return ingress_failure(request_id, error)
    try:
        body = await request_body(request, ChatCompletion, MAX_BODY_BYTES)
        return await complete(
            request, body, token, accounts_active=account_mode(request), headers=headers_for(request_id)
        )
    except AdmissionError as error:
        return error_response(
            request_id,
            error.status,
            str(error),
            error.code,
            retry_after=1 if error.status in {429, 503} else None,
        )


@router.post("/embeddings")
async def embeddings(request: Request):
    from app.inference_admission import AdmissionError
    from app.inference_embedding import BODY_LIMIT, EmbeddingRequest, complete

    request_id = str(uuid4())
    try:
        token = await require_request_authority(request, lookup=authorize_inference)
    except HTTPException as error:
        return ingress_failure(request_id, error)
    try:
        body = await request_body(request, EmbeddingRequest, BODY_LIMIT)
        return await complete(
            request, body, token, accounts_active=account_mode(request), headers=headers_for(request_id)
        )
    except AdmissionError as error:
        return error_response(
            request_id,
            error.status,
            str(error),
            error.code,
            retry_after=1 if error.status in {429, 503} else None,
        )
