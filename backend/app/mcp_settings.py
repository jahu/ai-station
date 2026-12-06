"""Browser-authenticated integration management under the regular Settings API."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, undefer

from app.accounts import authenticate_cookies
from app.config import get_settings
from app.db import control_session_scope, read_projection, utcnow
from app.mcp_credentials import (
    CAPABILITIES,
    CHAT_FIRST,
    ENABLED_KEY,
    EXTENDED,
    MAX_CREDENTIALS,
    STRICT_LOCAL,
    CredentialBody,
    IntegrationCredential,
    SwitchBody,
    active_count,
    active_credential_filter,
    audit,
    authority_matches,
    enabled,
    operator_binding,
    owner_credentials,
    public,
    rotate,
)
from app.mcp_http import origin_for
from app.mcp_operations import active_operation
from app.models import InferenceEndpoint, McpLocalInferencePolicy, McpOperation, Setting, User
from app.operator_auth import COOKIE, session_valid
from app.private_access import access_origins, canonical_origin

router = APIRouter(prefix="/api/mcp", tags=["MCP settings"])
DB = Annotated[Session, Depends(control_session_scope, scope="function")]
PROFILE_CAPABILITIES = {"chat-first": CHAT_FIRST, "extended": EXTENDED}


def actor(session, request, *, mutate=False):
    if getattr(request.app.state, "account_access_enabled", False):
        current = authenticate_cookies(session, dict(request.cookies), refresh_activity=False)
        if current is None:
            raise HTTPException(401, "Account login required")
        return current.user_id, current.is_admin, None
    binding = operator_binding(session)
    if mutate and not binding:
        raise HTTPException(403, "Set an operator password in Settings before managing MCP access")
    if binding and not session_valid(session, request.cookies.get(COOKIE)):
        raise HTTPException(401, "Operator login required")
    return None, binding is not None, binding


@router.get("/settings")
def settings(request: Request, response: Response, session: DB):
    read_projection(session)
    owner_id, administrator, binding = actor(session, request)
    response.headers["Cache-Control"] = "no-store"
    management = owner_id is not None or binding is not None
    operation_is_active = active_operation()
    has_active_work = (
        select(McpOperation.id)
        .where(McpOperation.integration_id == IntegrationCredential.id, operation_is_active)
        .correlate(IntegrationCredential)
        .exists()
    )
    query = (
        owner_credentials(owner_id)
        .options(undefer(IntegrationCredential.operator_binding))
        .order_by(
            case((active_credential_filter(utcnow()), 0), (has_active_work, 1), else_=2),
            IntegrationCredential.created_at.desc(),
            IntegrationCredential.id,
        )
        .limit(100)
    )
    rows = list(session.scalars(query)) if management else []
    owner = session.get(User, owner_id) if owner_id else None
    credentials = [public(row, requires_rotation=not authority_matches(row, owner, binding)) for row in rows]
    usage = (
        session.execute(
            select(
                McpOperation.integration_id,
                func.count().label("operations"),
                func.sum(case((operation_is_active, 1), else_=0)).label("active"),
                func.max(McpOperation.created_at).label("last_submission"),
            )
            .where(McpOperation.integration_id.in_([row.id for row in rows]))
            .group_by(McpOperation.integration_id)
        )
        if rows
        else ()
    )
    active = management and enabled(session)
    current_credentials = [
        (row["id"], row["updated_at"])
        for row in credentials
        if not (row["revoked_at"] or row["expired"] or row["requires_rotation"])
    ]
    loopback_available = not get_settings().lan_host
    origins = access_origins(session)
    https_origins = sorted({canonical_origin(origin) for origin in origins if origin.startswith("https://")})
    viewed_authority = canonical_origin(f"https://{request.headers.get('host', '')}")
    viewing_private_endpoint = viewed_authority in https_origins
    transport_available = loopback_available and not viewing_private_endpoint
    if not transport_available:
        # Use the same ingress decision as the endpoint selected from a private page.
        try:
            origin_for(request, configured_origins=origins)
        except HTTPException:
            pass
        else:
            transport_available = True
    ready = active and getattr(request.app.state, "mcp_manager", None) is not None
    return {
        "enabled": active,
        "operational": ready and transport_available,
        "can_set_enabled": administrator,
        "credential_management_available": management,
        "endpoint": f"http://127.0.0.1:{get_settings().port}/mcp",
        "loopback_endpoint_available": loopback_available,
        "loopback_operational": ready and loopback_available,
        "private_https_endpoints": [f"{origin}/mcp" for origin in https_origins],
        "transport": "streamable-http",
        "capabilities": CAPABILITIES,
        "profile_capabilities": PROFILE_CAPABILITIES,
        "credentials": credentials,
        "recent_requests": request.app.state.mcp_admission.recent_requests(current_credentials),
        "usage": {
            item.integration_id: {
                "operations": item.operations,
                "active": item.active,
                "last_submission": item.last_submission,
            }
            for item in usage
        },
    }


@router.put("/settings")
def set_enabled(body: SwitchBody, request: Request, response: Response, session: DB):
    owner_id, administrator, _ = actor(session, request, mutate=True)
    if not administrator:
        raise HTTPException(403, "Administrator access required")
    row = session.get(Setting, ENABLED_KEY)
    value = {"enabled": body.enabled}
    if row is None:
        session.add(Setting(key=ENABLED_KEY, value=value))
    else:
        row.value = value
    audit(session, "server_enabled" if body.enabled else "server_disabled", owner_id)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return value


@router.post("/credentials", status_code=201)
def issue(body: CredentialBody, request: Request, response: Response, session: DB):
    owner_id, admin, binding = actor(session, request, mutate=True)
    local_endpoint = None
    if body.profile == "strict-local":
        if not admin:
            raise HTTPException(403, "Administrator access is required to bind MCP to a managed model")
        local_endpoint = session.get(InferenceEndpoint, str(body.local_endpoint_id))
        if (
            local_endpoint is None
            or local_endpoint.archived_at is not None
            or not local_endpoint.enabled
            or local_endpoint.configuration.get("profile", {}).get("kind") != "chat"
        ):
            raise HTTPException(422, "Choose an enabled managed chat endpoint")
    now = utcnow()
    if body.expires_at is not None and body.expires_at <= now:
        raise HTTPException(422, "The expiration must be in the future")
    if active_count(session, owner_id, now) >= MAX_CREDENTIALS:
        raise HTTPException(409, "Revoke an existing integration before adding another")
    chosen = body.capabilities or (
        STRICT_LOCAL if local_endpoint is not None else PROFILE_CAPABILITIES[body.profile]
    )
    row = IntegrationCredential(
        owner_id=owner_id,
        name=body.name,
        profile=body.profile,
        capabilities=[capability for capability in CAPABILITIES if capability in chosen],
        created_at=now,
        expires_at=body.expires_at,
    )
    owner = session.get(User, owner_id) if owner_id else None
    token = rotate(row, binding, now, password_changed_at=owner.password_changed_at if owner else None)
    session.add(row)
    session.flush()
    if local_endpoint is not None:
        session.add(McpLocalInferencePolicy(credential_id=row.id, endpoint_id=local_endpoint.id))
    audit(session, "credential_created", owner_id, integration_id=row.id, profile=row.profile)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"credential": public(row), "token": token}


def owned_credential(session, request, credential_id):
    owner_id, _, binding = actor(session, request, mutate=True)
    row = session.scalar(owner_credentials(owner_id).where(IntegrationCredential.id == str(credential_id)))
    if row is None:
        raise HTTPException(404, "Integration credential not found")
    return row, binding


@router.post("/credentials/{credential_id}/rotate")
def rotate_credential(credential_id: UUID, request: Request, response: Response, session: DB):
    row, binding = owned_credential(session, request, credential_id)
    now = utcnow()
    if row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= now):
        raise HTTPException(409, "Create a new credential to replace this revoked or expired integration")
    owner = session.get(User, row.owner_id) if row.owner_id else None
    token = rotate(row, binding, now, password_changed_at=owner.password_changed_at if owner else None)
    audit(session, "credential_rotated", row.owner_id, integration_id=row.id)
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"credential": public(row), "token": token}


@router.delete("/credentials/{credential_id}", status_code=204)
def revoke_credential(credential_id: UUID, request: Request, response: Response, session: DB):
    row, _ = owned_credential(session, request, credential_id)
    if row.revoked_at is None:
        row.revoked_at = row.updated_at = utcnow()
        audit(session, "credential_revoked", row.owner_id, integration_id=row.id)
        session.commit()
    response.headers["Cache-Control"] = "no-store"
