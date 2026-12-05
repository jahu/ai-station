from datetime import datetime, timedelta

import pytest
from app.api import app
from app.db import control_session_factory, utcnow
from fastapi.testclient import TestClient
from test_account_private_api import accounts, private_app  # noqa: F401

SETTINGS = "/api/mcp/settings"
CREDENTIALS = "/api/mcp/credentials"
PASSWORD = "synthetic mcp operator password"


def browser():
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def issue(client, **fields):
    response = client.post(CREDENTIALS, json={"name": "Fixture client", **fields})
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_operator_credentials_are_disabled_by_default_and_need_an_authenticated_operator():
    client = browser()
    response = client.get(SETTINGS)
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["credential_management_available"] is False
    assert client.put(SETTINGS, json={"enabled": True}).status_code == 403
    assert client.post(CREDENTIALS, json={"name": "Headless"}).status_code == 403

    assert client.put("/api/operator-auth", json={"password": PASSWORD}).status_code == 200
    assert client.put(SETTINGS, json={"enabled": True}).json()["enabled"] is True
    assert browser().get(SETTINGS).status_code == 401
    grant = issue(client)
    assert grant["credential"]["profile"] == "chat-first"
    assert grant["credential"]["owner_id"] is None
    assert grant["token"].startswith("ais_mcp_")
    listing = client.get(SETTINGS)
    assert listing.headers["cache-control"] == "no-store"
    assert listing.json()["credentials"] == [grant["credential"]]
    presets = listing.json()["profile_capabilities"]
    assert set(presets) == {"chat-first", "extended"}
    assert presets["chat-first"] == grant["credential"]["capabilities"]
    assert presets["extended"] == issue(client, profile="extended")["credential"]["capabilities"]
    assert grant["token"] not in listing.text
    assert browser().get(SETTINGS, headers={"Authorization": f"Bearer {grant['token']}"}).status_code == 401


@pytest.mark.parametrize(
    ("lan_host", "https_origin", "settings_origin", "forwarded", "operational"),
    [
        ("", "", "http://127.0.0.1:8765", False, True),
        ("192.168.251.10", "", "http://127.0.0.1:8765", False, False),
        ("192.168.251.10", "https://review.team.ts.net", "http://127.0.0.1:8765", False, False),
        ("192.168.251.10", "https://review.team.ts.net", "http://review.team.ts.net", True, False),
        ("192.168.251.10", "https://review.team.ts.net", "https://review.team.ts.net", False, True),
    ],
    ids=["loopback", "lan-only", "https-origin-only", "lan-forwarding", "direct-https"],
)
def test_enabled_mcp_settings_requires_an_available_endpoint(
    monkeypatch, lan_host, https_origin, settings_origin, forwarded, operational
):
    from app.config import clear_settings_cache
    from app.operator_auth import COOKIE

    setup = browser()
    setup.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    setup.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(setup)
    monkeypatch.setenv("AI_STATION_LAN_HOST", lan_host)
    monkeypatch.setenv("AI_STATION_ACCESS_ORIGINS", https_origin)
    monkeypatch.setenv("AI_STATION_MCP_PROXY_PEER", "127.0.0.1" if forwarded else "")
    clear_settings_cache()
    monkeypatch.setattr(app.state, "mcp_manager", object(), raising=False)
    client = TestClient(app, base_url=settings_origin, client=("127.0.0.1", 50000))

    headers = {"X-Forwarded-Proto": "https"} if forwarded else {}
    probe = client.get("/mcp", headers={**headers, "Authorization": f"Bearer {grant['token']}"})
    assert probe.status_code == (405 if operational else 403)
    status = (
        client.get(SETTINGS, headers={**headers, "Cookie": f"{COOKIE}={setup.cookies.get(COOKIE)}"})
        .raise_for_status()
        .json()
    )
    assert status["enabled"] is True
    assert status["loopback_endpoint_available"] is (not lan_host)
    assert status["loopback_operational"] is (not lan_host)
    assert status["private_https_endpoints"] == ([f"{https_origin}/mcp"] if https_origin else [])
    assert status["operational"] is operational


def test_token_rotation_revocation_expiry_and_operator_password_change():
    from app.mcp_credentials import authenticate

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, expires_at=(utcnow() + timedelta(minutes=5)).isoformat())
    expired = client.post(CREDENTIALS, json={"name": "Expired", "expires_at": utcnow().isoformat()})
    assert expired.status_code == 422
    path = f"{CREDENTIALS}/{grant['credential']['id']}"
    rotation = client.post(f"{path}/rotate")
    assert rotation.status_code == 200
    replacement = rotation.json()
    assert replacement["credential"]["id"] == grant["credential"]["id"]
    assert replacement["token"] != grant["token"]
    with control_session_factory()() as session:
        assert authenticate(session, grant["token"], accounts_active=False) is None
        assert authenticate(session, replacement["token"], accounts_active=False) is not None
        assert (
            authenticate(
                session, replacement["token"], accounts_active=False, now=utcnow() + timedelta(minutes=6)
            )
            is None
        )
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 204
    assert client.post(f"{path}/rotate").status_code == 409
    rotated_password_grant = issue(client)
    client.put(
        "/api/operator-auth",
        json={"password": "different synthetic password", "current_password": PASSWORD},
    ).raise_for_status()
    with control_session_factory()() as session:
        assert authenticate(session, replacement["token"], accounts_active=False) is None
        assert authenticate(session, rotated_password_grant["token"], accounts_active=False) is None


def test_named_credentials_are_owned_and_station_switch_is_administrator_only(accounts):  # noqa: F811
    from app.mcp_credentials import authenticate

    owner, alice, bob = accounts
    assert alice.put(SETTINGS, json={"enabled": True}).status_code == 403
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    malformed = alice.post(CREDENTIALS, json={"name": "Bad scope", "owner_id": "another-user"})
    assert malformed.status_code == 422
    grant = issue(alice, profile="custom", capabilities=["text", "images"])
    credential = grant["credential"]
    assert credential["capabilities"] == ["text", "images"]
    assert credential["owner_id"] == alice.get("/api/auth").json()["user"]["id"]
    assert bob.get(SETTINGS).json()["credentials"] == []
    for client in (owner, bob):
        assert client.delete(f"{CREDENTIALS}/{credential['id']}").status_code == 404
    with control_session_factory()() as session:
        assert authenticate(session, grant["token"], accounts_active=False) is None
        assert authenticate(session, grant["token"], accounts_active=True).owner_id == credential["owner_id"]
    owner.put(SETTINGS, json={"enabled": False}).raise_for_status()
    with control_session_factory()() as session:
        assert authenticate(session, grant["token"], accounts_active=True) is None


@pytest.mark.parametrize("disable", [True, False], ids=["disabled", "role-changed"])
def test_account_authority_change_revokes_integration_credentials_durably(accounts, disable):  # noqa: F811
    from app.mcp_http import MAX_BODY
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.models import AccountEvent
    from sqlalchemy import select
    from test_account_private_api import PASSWORD as ACCOUNT_PASSWORD

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice)
    identity = grant["credential"]["id"]
    owner_id = grant["credential"]["owner_id"]
    bob_grant = issue(bob)

    def observe(token):
        return browser().post(
            "/mcp", content=b" " * (MAX_BODY + 1), headers={"Authorization": f"Bearer {token}"}
        )

    initial = observe(grant["token"])
    assert initial.status_code == 413
    with integration_session(app, grant["token"], write=True) as (session, control, integration):
        operation = enqueue_chat(
            session, control, integration, Chat(message="Fixture turn", preferences={"model": "fixture"})
        )

    actor_id = admin.get("/api/auth").raise_for_status().json()["user"]["id"]
    path = f"/api/admin/users/{owner_id}"
    admin.patch(path, json={"enabled": not disable, "is_admin": not disable}).raise_for_status()
    assert alice.get(SETTINGS).status_code == 401
    changed = observe(grant["token"])
    assert changed.status_code == 401
    admin.patch(path, json={"enabled": True, "is_admin": False}).raise_for_status()
    restored = observe(grant["token"])
    other = observe(bob_grant["token"])
    assert restored.status_code == 401 and other.status_code == 413

    alice.post("/api/auth/login", json={"username": "Alice", "password": ACCOUNT_PASSWORD}).raise_for_status()
    saved = alice.get(SETTINGS).raise_for_status().json()
    [credential] = saved["credentials"]
    assert credential["id"] == identity and credential["revoked_at"]
    assert saved["recent_requests"] == {}
    assert alice.post(f"{CREDENTIALS}/{identity}/rotate").status_code == 409
    assert alice.get(f"/api/runs/{operation.run_id}").raise_for_status().json()["status"] == "canceled"
    replacement = observe(issue(alice)["token"])
    assert replacement.status_code == 413
    with control_session_factory()() as session:
        audit = session.scalar(
            select(AccountEvent).where(
                AccountEvent.action == "mcp.credential_revoked",
                AccountEvent.subject_user_id == owner_id,
                AccountEvent.details["integration_id"].as_string() == identity,
            )
        )
        assert audit.actor_user_id == actor_id
        assert audit.details["reason"] == "account_authority_changed"


def test_settings_shows_only_owned_authenticated_http_responses_for_the_current_token(accounts):  # noqa: F811
    from app.mcp_http import MAX_BODY

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice)
    identity = grant["credential"]["id"]
    assert alice.get(SETTINGS).raise_for_status().json()["recent_requests"] == {}

    def observe(token):
        return browser().post(
            "/mcp",
            content=b" " * (MAX_BODY + 1),
            headers={"Authorization": f"Bearer {token}"},
        )

    failure = observe(grant["token"])
    assert failure.status_code == 413
    request_id = failure.headers["x-request-id"]
    view = alice.get(SETTINGS).raise_for_status().json()["recent_requests"]
    assert set(view) == {identity}
    assert view[identity]["request_id"] == request_id
    assert view[identity]["http_status"] == 413
    assert view[identity]["surface"] == "protocol"
    assert view[identity]["responded_at"]
    assert grant["token"] not in str(view)
    for unrelated in (admin, bob):
        assert unrelated.get(SETTINGS).raise_for_status().json()["recent_requests"] == {}

    rotation = alice.post(f"{CREDENTIALS}/{identity}/rotate").raise_for_status().json()
    assert observe(grant["token"]).status_code == 401
    assert alice.get(SETTINGS).raise_for_status().json()["recent_requests"] == {}
    response = observe(rotation["token"])
    assert response.status_code == 413
    latest = alice.get(SETTINGS).raise_for_status().json()["recent_requests"][identity]
    assert latest["request_id"] == response.headers["x-request-id"] != request_id
    alice.delete(f"{CREDENTIALS}/{identity}").raise_for_status()
    assert alice.get(SETTINGS).raise_for_status().json()["recent_requests"] == {}


def _add_newer_retired_credentials(credential):
    from app.models import IntegrationCredential

    now = utcnow()
    with control_session_factory()() as session:
        session.get(IntegrationCredential, credential["id"]).created_at = now - timedelta(days=30)
        for index in range(105):
            session.add(
                IntegrationCredential(
                    owner_id=credential["owner_id"],
                    name=f"Retired fixture {index}",
                    profile="custom",
                    capabilities=["text"],
                    token_hash=f"{index:064x}",
                    created_at=now - timedelta(days=2, seconds=index),
                    revoked_at=now - timedelta(days=1) if index % 2 else None,
                    expires_at=now - timedelta(days=1) if index % 2 == 0 else None,
                )
            )
        session.commit()


@pytest.mark.parametrize("named_account", [False, True], ids=["operator", "named-account"])
def test_settings_keeps_active_credentials_actionable_beyond_the_history_limit(request, named_account):
    from app.mcp_credentials import authenticate
    from app.mcp_http import MAX_BODY

    if named_account:
        administrator, client, other = request.getfixturevalue("accounts")
        issue(other, name="Other account")
    else:
        client = administrator = browser()
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    older = issue(client, name="Long-running integration")
    older_id = older["credential"]["id"]
    owner_id = older["credential"]["owner_id"]
    _add_newer_retired_credentials(older["credential"])
    recent = issue(client, name="Recent integration")
    connection = browser().post(
        "/mcp",
        content=b" " * (MAX_BODY + 1),
        headers={"Authorization": f"Bearer {older['token']}"},
    )
    assert connection.status_code == 413

    response = client.get(SETTINGS).raise_for_status()
    state = response.json()
    credentials = state["credentials"]
    assert len(credentials) == 100
    assert [row["id"] for row in credentials[:2]] == [recent["credential"]["id"], older_id]
    assert all(row["owner_id"] == owner_id for row in credentials)
    assert all(row["revoked_at"] or row["expired"] for row in credentials[2:])
    assert state["recent_requests"][older_id]["request_id"] == connection.headers["x-request-id"]
    assert older["token"] not in response.text

    credential_url = f"{CREDENTIALS}/{credentials[1]['id']}"
    replacement = client.post(credential_url + "/rotate").raise_for_status().json()
    assert replacement["credential"]["id"] == older_id
    assert older_id not in client.get(SETTINGS).raise_for_status().json()["recent_requests"]
    with control_session_factory()() as session:
        assert authenticate(session, older["token"], accounts_active=named_account) is None
        assert authenticate(session, replacement["token"], accounts_active=named_account).id == older_id
    client.delete(credential_url).raise_for_status()
    with control_session_factory()() as session:
        assert authenticate(session, replacement["token"], accounts_active=named_account) is None


@pytest.mark.parametrize("named_account", [False, True], ids=["operator", "named-account"])
@pytest.mark.parametrize("retirement", ["revoked", "expired"])
def test_settings_shows_accepted_work_after_credential_retires(
    request, monkeypatch, named_account, retirement
):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.models import IntegrationCredential
    from fastapi import HTTPException

    if named_account:
        administrator, client, other = request.getfixturevalue("accounts")
    else:
        client = administrator = browser()
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    older = issue(client, name="Integration with accepted work")
    older_id = older["credential"]["id"]
    _add_newer_retired_credentials(older["credential"])

    def submit(grant, message):
        body = Chat(message=message, preferences={"model": "fixture-local"})
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            return enqueue_chat(session, control, identity, body)

    accepted = submit(older, "A synthetic request that stays queued")
    if retirement == "revoked":
        client.delete(f"{CREDENTIALS}/{older_id}").raise_for_status()
    else:
        with control_session_factory()() as session:
            session.get(IntegrationCredential, older_id).expires_at = utcnow() - timedelta(seconds=1)
            session.commit()
    current = issue(client, name="Current integration")
    current_id = current["credential"]["id"]
    response = browser().get("/mcp", headers={"Authorization": f"Bearer {older['token']}"})
    assert response.status_code == 401

    monkeypatch.setattr("app.mcp_operations.MAX_ACTIVE_PER_OWNER", 1)
    with pytest.raises(HTTPException) as limited:
        submit(current, "Another synthetic request")
    assert limited.value.status_code == 429
    if named_account:
        other_grant = issue(other)
        assert submit(other_grant, "An unrelated account can still submit").id != accepted.id
        unrelated = other.get(SETTINGS).raise_for_status().json()
        assert [row["id"] for row in unrelated["credentials"]] == [other_grant["credential"]["id"]]
        assert older_id not in unrelated["usage"]

    state = client.get(SETTINGS).raise_for_status().json()
    credentials = state["credentials"]
    assert len(credentials) == 100
    assert [row["id"] for row in credentials[:2]] == [current_id, older_id]
    retired = credentials[1]
    assert bool(retired["revoked_at"]) is (retirement == "revoked")
    assert retired["expired"] is (retirement == "expired")
    assert state["usage"][older_id]["active"] == state["usage"][older_id]["operations"] == 1
    assert older_id not in state["recent_requests"]

    path = f"/api/chat/conversations/{accepted.conversation_id}/tasks/{accepted.task_id}/cancel"
    assert accepted.run_id in client.post(path).raise_for_status().json()["run_ids"]
    state = client.get(SETTINGS).raise_for_status().json()
    assert older_id not in {row["id"] for row in state["credentials"]}
    assert older_id not in state["usage"]
    assert submit(current, "Capacity after Stop").id != accepted.id


@pytest.mark.parametrize(
    "change, clock_shift",
    [("operator", None), ("self", None), ("self", 0), ("self", -1), ("admin", 0), ("admin", -1)],
    ids=["operator", "self", "self-equal", "self-backward", "admin-equal", "admin-backward"],
)
def test_password_change_updates_settings_and_allows_rotating_the_same_integration(
    request, monkeypatch, change, clock_shift
):
    from app.mcp_http import MAX_BODY
    from app.mcp_operations import Chat, Preferences, enqueue_chat, integration_session
    from app.mcp_results import get_operation
    from test_account_private_api import PASSWORD as ACCOUNT_PASSWORD

    other = None
    if change == "operator":
        client = administrator = browser()
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    else:
        administrator, client, other = request.getfixturevalue("accounts")
    administrator.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    identity = grant["credential"]["id"]
    other_grant = issue(other) if other is not None else None

    def observe(token):
        return browser().post(
            "/mcp", content=b" " * (MAX_BODY + 1), headers={"Authorization": f"Bearer {token}"}
        )

    before = observe(grant["token"])
    assert before.status_code == 413
    assert identity in client.get(SETTINGS).raise_for_status().json()["recent_requests"]
    with integration_session(app, grant["token"], write=True) as (session, control, prior_identity):
        operation = enqueue_chat(
            session,
            control,
            prior_identity,
            Chat(message="Fixture turn", preferences=Preferences(model="fixture")),
        )
    new_password = "different synthetic password"
    changed_at = None
    if clock_shift is not None:
        original_time = datetime.fromisoformat(grant["credential"]["updated_at"])
        changed_at = original_time + timedelta(seconds=clock_shift)
        monkeypatch.setattr("app.accounts.utcnow", lambda: changed_at)
        monkeypatch.setattr("app.mcp_settings.utcnow", lambda: changed_at)
    if change == "self":
        client.post(
            "/api/account/password", json={"password": ACCOUNT_PASSWORD, "new_password": new_password}
        ).raise_for_status()
    elif change == "admin":
        administrator.post(
            f"/api/admin/users/{grant['credential']['owner_id']}/credentials",
            json={"password": ACCOUNT_PASSWORD, "new_password": new_password},
        ).raise_for_status()
    else:
        client.put(
            "/api/operator-auth", json={"password": new_password, "current_password": PASSWORD}
        ).raise_for_status()
    if change != "operator":
        client.post(
            "/api/auth/login", json={"username": "Alice", "password": new_password}
        ).raise_for_status()
        assert other_grant and observe(other_grant["token"]).status_code == 413

    obsolete = observe(grant["token"])
    assert obsolete.status_code == 401
    settings = client.get(SETTINGS).raise_for_status().json()
    [credential] = settings["credentials"]
    assert credential["requires_rotation"] and settings["recent_requests"] == {}
    assert credential["revoked_at"] is None
    replacement = client.post(f"{CREDENTIALS}/{identity}/rotate").raise_for_status().json()
    assert replacement["credential"]["id"] == identity and not replacement["credential"]["requires_rotation"]
    # A request authenticated before the password change may finish logging after rotation.
    app.state.mcp_admission.record_response(prior_identity, before.headers["X-Request-ID"], "protocol", 413)
    assert client.get(SETTINGS).raise_for_status().json()["recent_requests"] == {}
    after = observe(replacement["token"])
    assert after.status_code == 413
    recent = client.get(SETTINGS).raise_for_status().json()["recent_requests"]
    assert recent[identity]["request_id"] == after.headers["X-Request-ID"]
    with integration_session(app, replacement["token"]) as (session, control, integration):
        saved = get_operation(session, control, integration, operation.id)
        assert saved["conversation_id"] == operation.conversation_id and saved["status"] == "queued"
    if changed_at is not None:
        monkeypatch.setattr("app.mcp_settings.utcnow", lambda: changed_at - timedelta(seconds=1))
        assert observe(issue(client)["token"]).status_code == 413


def test_mcp_upgrade_preserves_an_existing_conversation():
    from alembic import command
    from app.db import alembic_config, migrate
    from app.models import Conversation, IntegrationCredential
    from sqlalchemy import func, select

    with control_session_factory()() as session:
        older = Conversation(title="Existing conversation", model="fixture")
        session.add(older)
        session.commit()
        conversation_id = older.id
    command.downgrade(alembic_config(), "0048")
    migrate()
    with control_session_factory()() as session:
        row = session.get(Conversation, conversation_id)
        assert row.title == "Existing conversation"
        assert row.mcp_integration_id is None
        assert session.scalar(select(func.count()).select_from(IntegrationCredential)) == 0


def test_upgrade_requires_grant_for_existing_mcp_conversation_memory():
    from alembic import command
    from app.db import alembic_config, migrate
    from app.models import Conversation
    from app.personal_memory import allowed
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    grant = issue(client)
    with control_session_factory()() as session:
        browser_chat = Conversation(title="Browser", model="fixture", personal_memory=True)
        integration_chat = Conversation(
            title="Integration",
            model="fixture",
            personal_memory=True,
            mcp_integration_id=grant["credential"]["id"],
        )
        session.add_all([browser_chat, integration_chat])
        session.commit()
        browser_id, integration_id = browser_chat.id, integration_chat.id
    command.downgrade(alembic_config(), "0050")
    migrate()
    with control_session_factory()() as session:
        assert allowed(session, session.get(Conversation, browser_id))
        assert not allowed(session, session.get(Conversation, integration_id))
        assert list(
            session.scalars(select(Conversation.id).where(Conversation.personal_memory_available))
        ) == [browser_id]
    response = client.get(f"/api/chat/conversations/{integration_id}").raise_for_status().json()
    assert response["personal_memory_available"] is False
    assert response["personal_memory"] is False
    assert response["mcp_integration_id"] == grant["credential"]["id"]
    assert response["mcp_integration_name"] == grant["credential"]["name"]


def test_upgrade_backfills_conversation_labels_only_for_the_credential_owner(accounts):  # noqa: F811
    from alembic import command
    from app.db import alembic_config, migrate, reset_engine
    from app.models import Conversation

    _, alice, bob = accounts
    alice_key = issue(alice, name="Alice's Hermes")["credential"]
    bob_key = issue(bob, name="Bob's external client")["credential"]
    with control_session_factory()() as session:
        owned = Conversation(owner_id=alice_key["owner_id"], mcp_integration_id=alice_key["id"])
        mismatched = Conversation(owner_id=alice_key["owner_id"], mcp_integration_id=bob_key["id"])
        browser_only = Conversation(owner_id=alice_key["owner_id"])
        session.add_all([owned, mismatched, browser_only])
        session.commit()
        owned_id, mismatched_id, browser_id = owned.id, mismatched.id, browser_only.id

    reset_engine()
    command.downgrade(alembic_config(), "0051")
    migrate()
    with control_session_factory()() as session:
        assert session.get(Conversation, owned_id).mcp_integration_name == "Alice's Hermes"
        assert session.get(Conversation, mismatched_id).mcp_integration_name is None
        assert session.get(Conversation, browser_id).mcp_integration_name is None
    url = f"/api/chat/conversations/{owned_id}"
    assert alice.get(url).raise_for_status().json()["mcp_integration_name"] == "Alice's Hermes"
    assert bob.get(url).status_code == 404
    assert (
        "mcp_integration_name"
        not in alice.get(f"/api/chat/conversations/{browser_id}").raise_for_status().json()
    )
