"""Long-lived account integrations, independent of browser device sessions."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import undefer

from app.db import utcnow
from app.models import AccountEvent, IntegrationCredential, McpLocalInferencePolicy, Setting, User
from app.operator_auth import stored_secret

ENABLED_KEY = "mcp.enabled"
TOKEN_PATTERN = re.compile(r"ais_mcp_[A-Za-z0-9_-]{43}")
INFERENCE_PROFILE = "inference"
INFERENCE_TOKEN_PATTERN = re.compile(r"ais_inf_[A-Za-z0-9_-]{43}")
INTEGRATION_SECRET = re.compile(r"ais_(?:mcp|inf)_[A-Za-z0-9_-]{43}")
MAX_CREDENTIALS = 25
Capability = Literal[
    "text",
    "images",
    "video",
    "audio",
    "artifacts",
    "research",
    "studio",
    "documents",
    "agents",
    "coding",
    "external_ai",
    "personal_memory",
]
CHAT_FIRST = ("text", "images", "video", "audio", "artifacts", "studio")
STRICT_LOCAL = ("text", "images", "video", "audio", "artifacts")
EXTENDED = (*CHAT_FIRST, "research", "documents", "agents", "coding")
CAPABILITIES = (*EXTENDED, "external_ai", "personal_memory")


class CredentialBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    profile: Literal["chat-first", "extended", "custom", "strict-local"] = "chat-first"
    local_endpoint_id: UUID | None = None
    capabilities: list[Capability] | None = Field(default=None, min_length=1, max_length=len(CAPABILITIES))
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def choose_capabilities(self):
        if (self.profile == "custom") != (self.capabilities is not None):
            raise ValueError("Select capabilities only for the custom profile")
        if (self.profile == "strict-local") != (self.local_endpoint_id is not None):
            raise ValueError("Select a managed endpoint for the strict local profile")
        if TOKEN_PATTERN.search(self.name) or INFERENCE_TOKEN_PATTERN.search(self.name):
            raise ValueError("Use a label for the integration name")
        return self


class SwitchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


@dataclass(frozen=True)
class Integration:
    id: str
    owner_id: str | None
    profile: str
    capabilities: frozenset[str]
    credential_revision: datetime
    name: str
    local_endpoint_id: str | None = None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def operator_binding(session) -> str | None:
    record = stored_secret(session)
    return _digest(f"mcp:{record['salt']}:{record['hash']}") if record else None


def enabled(session) -> bool:
    row = session.get(Setting, ENABLED_KEY)
    return row is not None and row.value.get("enabled") is True


def find_live(session, token: str, now: datetime, *, inference=False):
    pattern = INFERENCE_TOKEN_PATTERN if inference else TOKEN_PATTERN
    if not pattern.fullmatch(token):
        return None
    row = session.scalar(
        select(IntegrationCredential)
        .options(undefer(IntegrationCredential.operator_binding))
        .where(
            IntegrationCredential.token_hash == _digest(token),
            IntegrationCredential.profile == INFERENCE_PROFILE
            if inference
            else IntegrationCredential.profile != INFERENCE_PROFILE,
        )
    )
    if row is None or row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= now):
        return None
    return row


def authenticate(session, token: str, *, accounts_active: bool, now: datetime | None = None):
    row = find_live(session, token, now or utcnow()) if enabled(session) else None
    if row is None:
        return None
    owner = session.get(User, row.owner_id) if accounts_active and row.owner_id else None
    binding = None if accounts_active else operator_binding(session)
    if not authority_matches(row, owner, binding):
        return None
    policy = session.get(McpLocalInferencePolicy, row.id)
    if row.profile == "strict-local" and policy is None:
        return None
    caps = frozenset(STRICT_LOCAL) if policy is not None else frozenset(row.capabilities)
    return Integration(
        row.id,
        row.owner_id,
        row.profile,
        caps,
        row.updated_at,
        row.name,
        policy.endpoint_id if policy else None,
    )


def authority_matches(row, owner, binding):
    if row.owner_id is None:
        return binding is not None and row.operator_binding == binding
    return (
        owner is not None
        and owner.id == row.owner_id
        and row.operator_binding is None
        and owner.enabled
        and not owner.bootstrap_pending
        and (owner.password_changed_at is None or owner.password_changed_at <= row.updated_at)
    )


def public(row: IntegrationCredential, *, requires_rotation=False) -> dict:
    expired = row.expires_at is not None and row.expires_at <= utcnow()
    return {
        "id": row.id,
        "owner_id": row.owner_id,
        "name": row.name,
        "profile": row.profile,
        "capabilities": row.capabilities,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "expired": expired,
        "requires_rotation": requires_rotation and row.revoked_at is None and not expired,
    }


def audit(session, action, owner_id, *, actor_id=None, inference=False, **details):
    session.add(
        AccountEvent(
            action=f"{'inference' if inference else 'mcp'}.{action}",
            subject_user_id=owner_id,
            actor_user_id=actor_id if actor_id is not None else owner_id,
            details=details,
        )
    )


def owner_credentials(owner_id, *, inference=False):
    query = select(IntegrationCredential).where(IntegrationCredential.owner_id == owner_id)
    if inference is None:
        return query
    return query.where(
        IntegrationCredential.profile == INFERENCE_PROFILE
        if inference
        else IntegrationCredential.profile != INFERENCE_PROFILE
    )


def active_credential_filter(now):
    return and_(
        IntegrationCredential.revoked_at.is_(None),
        (IntegrationCredential.expires_at.is_(None) | (IntegrationCredential.expires_at > now)),
    )


def _active_credentials(owner_id, now, *, inference=False):
    return owner_credentials(owner_id, inference=inference).where(active_credential_filter(now))


def active_count(session, owner_id, now, *, inference=False):
    rows = _active_credentials(owner_id, now, inference=inference)
    return session.scalar(select(func.count()).select_from(rows.subquery()))


def revoke_account_credentials(session, owner_id, actor_id):
    now = utcnow()
    for row in session.scalars(_active_credentials(owner_id, now, inference=None)):
        row.revoked_at = row.updated_at = now
        audit(
            session,
            "credential_revoked",
            owner_id,
            actor_id=actor_id,
            inference=row.profile == INFERENCE_PROFILE,
            integration_id=row.id,
            reason="account_authority_changed",
        )


def require_account_credential_rotation(session, owner_id):
    # Named credentials with a non-null binding already require rotation (e.g.
    # after operator-to-account adoption). Set that state in the password
    # transaction without revoking the integration or changing its history.
    session.execute(
        update(IntegrationCredential)
        .where(
            IntegrationCredential.owner_id == owner_id,
            IntegrationCredential.operator_binding.is_(None),
            IntegrationCredential.revoked_at.is_(None),
        )
        .values(operator_binding="password-changed")
    )


def rotate(row, binding, now, *, password_changed_at=None):
    if row.owner_id is not None:
        # Keep the legacy timestamp fence for stored credentials. New account
        # tokens must clear it, and an in-flight reply may still carry the old
        # revision, so do not reuse that revision even if the clock rolls back.
        if password_changed_at is not None:
            now = max(now, password_changed_at)
        if row.updated_at is not None:
            now = max(now, row.updated_at + timedelta(microseconds=1))
    prefix = "ais_inf_" if row.profile == INFERENCE_PROFILE else "ais_mcp_"
    token = prefix + secrets.token_urlsafe(32)
    row.token_hash = _digest(token)
    row.operator_binding = binding
    row.updated_at = now
    return token
