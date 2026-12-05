"""Inference-only grants reuse the station account and integration authority."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app import inference_endpoints
from app.db import utcnow
from app.mcp_credentials import (
    INFERENCE_PROFILE,
    INFERENCE_TOKEN_PATTERN,
    MAX_CREDENTIALS,
    TOKEN_PATTERN,
    active_count,
    audit,
    authority_matches,
    find_live,
    operator_binding,
    owner_credentials,
    public,
    rotate,
)
from app.models import InferenceAliasGrant, InferenceEndpoint, IntegrationCredential, User


class CredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    endpoint_ids: list[UUID] = Field(min_length=1, max_length=50)
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_label_and_scope(self):
        if TOKEN_PATTERN.search(self.name) or INFERENCE_TOKEN_PATTERN.search(self.name):
            raise ValueError("Use a label for the integration name")
        if len(set(self.endpoint_ids)) != len(self.endpoint_ids):
            raise ValueError("Choose distinct endpoint aliases")
        return self


@dataclass(frozen=True)
class InferenceIdentity:
    id: str
    owner_id: str | None
    credential_revision: datetime


def authenticate(session, token, *, accounts_active, now=None):
    if not inference_endpoints.enabled(session):
        return None
    row = find_live(session, token, now or utcnow(), inference=True)
    if row is None:
        return None
    owner = session.get(User, row.owner_id) if accounts_active and row.owner_id else None
    binding = None if accounts_active else operator_binding(session)
    if not authority_matches(row, owner, binding):
        return None
    return InferenceIdentity(row.id, row.owner_id, row.updated_at)


def authorized_endpoints(identity):
    return (
        select(InferenceEndpoint)
        .join(InferenceAliasGrant, InferenceAliasGrant.endpoint_id == InferenceEndpoint.id)
        .where(
            InferenceAliasGrant.credential_id == identity.id,
            InferenceEndpoint.enabled.is_(True),
            InferenceEndpoint.archived_at.is_(None),
        )
    )


def grant_ids(session, credential_id):
    return list(
        session.scalars(
            select(InferenceAliasGrant.endpoint_id)
            .where(InferenceAliasGrant.credential_id == credential_id)
            .order_by(InferenceAliasGrant.endpoint_id)
        )
    )


def credentials_for(owner_id):
    return owner_credentials(owner_id, inference=True).options(
        undefer(IntegrationCredential.operator_binding)
    )


def describe(session, row, *, owner, binding):
    result = public(row, requires_rotation=not authority_matches(row, owner, binding))
    return {**result, "endpoint_ids": grant_ids(session, row.id)}


def issue(session, body, *, owner, binding, actor_id=None):
    """Call only from an authenticated administrator after resolving the owner."""
    owner_id = owner.id if owner else None
    now = utcnow()
    if body.expires_at is not None and body.expires_at <= now:
        raise HTTPException(422, "Expiration must be in the future")
    if active_count(session, owner_id, now, inference=True) >= MAX_CREDENTIALS:
        raise HTTPException(409, "Revoke an existing inference credential before creating another")
    ids = {str(item) for item in body.endpoint_ids}
    if (
        set(
            session.scalars(
                select(InferenceEndpoint.id).where(
                    InferenceEndpoint.id.in_(ids), InferenceEndpoint.archived_at.is_(None)
                )
            )
        )
        != ids
    ):
        raise HTTPException(422, "Choose aliases registered on this station")
    row = IntegrationCredential(
        name=body.name,
        owner_id=owner_id,
        profile=INFERENCE_PROFILE,
        capabilities=[],
        expires_at=body.expires_at,
        created_at=now,
    )
    token = rotate(row, binding, now, password_changed_at=owner.password_changed_at if owner else None)
    session.add(row)
    session.flush()
    session.add_all(
        [InferenceAliasGrant(credential_id=row.id, endpoint_id=endpoint_id) for endpoint_id in sorted(ids)]
    )
    audit(session, "credential_created", owner_id, actor_id=actor_id, inference=True, integration_id=row.id)
    return row, token
