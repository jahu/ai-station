"""OpenAI-compatible ingress over AI Station's existing private access transport."""

from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.db import control_session_factory, read_projection
from app.inference_credentials import authenticate, authorized_endpoints
from app.mcp_credentials import INFERENCE_TOKEN_PATTERN
from app.mcp_http import origin_for, require_request_authority

router = APIRouter(prefix="/v1", tags=["Managed inference"])
_PATHS = frozenset({"/v1/models"})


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
