import pytest
from app import inference_credentials, mcp_credentials
from app.db import control_session_factory
from app.inference_endpoints import endpoint_config
from app.models import InferenceEndpoint, ModelDefinition, ModelFile, User
from sqlalchemy import select
from test_account_private_api import accounts, private_app  # noqa: F401
from test_mcp_credentials import PASSWORD, browser

SETTINGS = "/api/inference/settings"
ENDPOINTS = "/api/inference/endpoints"
CREDENTIALS = "/api/inference/credentials"


@pytest.fixture
def model_id():
    with control_session_factory()() as session:
        file = ModelFile(
            host_path="/models/catalog-test.gguf",
            filename="catalog-test.gguf",
            format="gguf",
            category="llm",
            availability="present",
            size_bytes=12345,
        )
        session.add(file)
        session.flush()
        model = ModelDefinition(name="Catalog test", file_id=file.id)
        session.add(model)
        session.commit()
        return model.id


def configuration(model_id, **fields):
    return {
        "name": "Fixture endpoint",
        "model_definition_id": model_id,
        "enabled": True,
        "profile": {"kind": "chat", "context_size": 4096, "device_identities": ["GPU-abc123"]},
        **fields,
    }


def create(client, model_id, alias="test-model"):
    return client.post(ENDPOINTS, json=configuration(model_id, alias=alias)).raise_for_status().json()


def test_version_and_alias_are_stable_across_edits_and_archive(model_id):
    station = browser()
    assert station.get(SETTINGS).json()["enabled"] is False
    assert station.post(ENDPOINTS, json=configuration(model_id, alias="test-model")).status_code == 403
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    first = create(station, model_id)
    path = f"{ENDPOINTS}/{first['id']}"
    updated = (
        station.put(path, json=configuration(model_id, expected_revision=first["revision"], name="Updated"))
        .raise_for_status()
        .json()
    )
    assert updated["revision"] == first["revision"] + 1 and updated["alias"] == first["alias"]
    assert station.put(path, json=configuration(model_id, expected_revision=1)).status_code == 409
    with control_session_factory()() as session:
        saved = session.get(InferenceEndpoint, first["id"])
        assert endpoint_config(saved).profile.device_identities == ("GPU-abc123",)
        assert endpoint_config(saved).name == "Updated"
    assert station.delete(path, params={"expected_revision": 1}).status_code == 409
    assert station.delete(path, params={"expected_revision": updated["revision"]}).status_code == 204
    assert station.get(SETTINGS).json()["endpoints"] == []
    assert station.post(ENDPOINTS, json=configuration(model_id, alias=first["alias"])).status_code == 409


@pytest.mark.parametrize(
    "profile",
    [
        {"kind": "chat", "max_output_tokens": 4096},
        {"kind": "chat", "execution": "cpu"},
        {"kind": "chat", "placement": "reserved"},
        {"kind": "chat", "vision": True},
        {"kind": "chat", "local_only": False},
        {"kind": "chat", "max_concurrent_requests": 2},
        {"kind": "chat", "device_identities": ["GPU-duplicate", "GPU-duplicate"]},
        {"kind": "chat", "runtime_url": "http://192.0.2.1"},
    ],
)
def test_invalid_or_unprepared_endpoint_cannot_be_enabled(model_id, profile):
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    response = station.post(ENDPOINTS, json=configuration(model_id, alias="invalid-model", profile=profile))
    assert response.status_code == 422, response.text
    assert station.get(SETTINGS).json()["endpoints"] == []


def test_inference_and_mcp_scopes_have_separate_switches_and_credential_lifecycles(model_id):
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    first = create(station, model_id)
    create(station, model_id, "other")
    mcp = station.post("/api/mcp/credentials", json={"name": "MCP grant"}).raise_for_status().json()
    granted = station.post(
        CREDENTIALS, json={"name": "Model only", "endpoint_ids": [first["id"]]}
    ).raise_for_status()
    assert granted.headers["cache-control"] == "no-store"
    inference = granted.json()
    token = inference["token"]
    assert token.startswith("ais_inf_")
    assert token not in station.get(SETTINGS).text
    assert mcp["token"] not in station.get(SETTINGS).text
    assert station.get("/api/mcp/settings").json()["credentials"] == [mcp["credential"]]
    credential_url = f"{CREDENTIALS}/{inference['credential']['id']}"
    assert station.delete(f"/api/mcp/credentials/{inference['credential']['id']}").status_code == 404
    assert station.delete(f"{CREDENTIALS}/{mcp['credential']['id']}").status_code == 404
    with control_session_factory()() as session:
        assert inference_credentials.authenticate(session, token, accounts_active=False) is None
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    station.put("/api/mcp/settings", json={"enabled": True}).raise_for_status()
    with control_session_factory()() as session:
        assert mcp_credentials.authenticate(session, token, accounts_active=False) is None
        assert inference_credentials.authenticate(session, mcp["token"], accounts_active=False) is None
        identity = inference_credentials.authenticate(session, token, accounts_active=False)
        assert [
            row.alias for row in session.scalars(inference_credentials.authorized_endpoints(identity))
        ] == ["test-model"]
    replacement = station.post(credential_url + "/rotate").raise_for_status().json()["token"]
    with control_session_factory()() as session:
        assert inference_credentials.authenticate(session, token, accounts_active=False) is None
        assert inference_credentials.authenticate(session, replacement, accounts_active=False)
    assert station.delete(credential_url).status_code == 204
    with control_session_factory()() as session:
        assert inference_credentials.authenticate(session, replacement, accounts_active=False) is None


def test_account_members_see_and_manage_only_their_own_grants(accounts, model_id):  # noqa: F811
    owner, alice, bob = accounts
    granted = create(owner, model_id)
    create(owner, model_id, "ungranted")
    with control_session_factory()() as session:
        alice_id = session.scalar(select(User.id).where(User.normalized_username == "alice"))
    grant = {"name": "Alice's credential", "owner_id": alice_id, "endpoint_ids": [granted["id"]]}
    assert bob.post(CREDENTIALS, json=grant).status_code == 403
    assert alice.put(SETTINGS, json={"enabled": True}).status_code == 403
    issued = owner.post(CREDENTIALS, json=grant).raise_for_status().json()
    assert owner.get(SETTINGS).json()["credentials"] == []
    assert alice.get(SETTINGS).json()["credentials"] == [issued["credential"]]
    assert [endpoint["alias"] for endpoint in alice.get(SETTINGS).json()["endpoints"]] == ["test-model"]
    assert bob.get(SETTINGS).json()["endpoints"] == []
    token = issued["token"]
    owner.put(SETTINGS, json={"enabled": True}).raise_for_status()
    with control_session_factory()() as session:
        assert inference_credentials.authenticate(session, token, accounts_active=True).owner_id == alice_id
        assert inference_credentials.authenticate(session, token, accounts_active=False) is None
    credential_url = f"{CREDENTIALS}/{issued['credential']['id']}"
    assert bob.post(credential_url + "/rotate").status_code == 404
    assert bob.delete(credential_url).status_code == 404
    assert alice.delete(credential_url).status_code == 204


def test_discovery_only_advertises_the_enabled_granted_alias_over_private_ingress(model_id, monkeypatch):
    from app.config import clear_settings_cache

    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    public = browser()
    first = create(station, model_id)
    archived = create(station, model_id, "archive-me")
    create(station, model_id, "ungranted")
    token = (
        station.post(CREDENTIALS, json={"name": "Discovery", "endpoint_ids": [first["id"], archived["id"]]})
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert public.get("/v1/models", headers=headers).status_code == 401
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    assert (
        station.delete(
            f"{ENDPOINTS}/{archived['id']}", params={"expected_revision": archived["revision"]}
        ).status_code
        == 204
    )
    assert station.get("/v1/models").json()["error"]["code"] == "invalid_api_key"
    response = public.get("/v1/models", headers=headers).raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "object": "list",
        "data": [
            {
                "id": first["alias"],
                "object": "model",
                "created": response.json()["data"][0]["created"],
                "owned_by": "ai-station",
            }
        ],
    }
    assert public.get("/v1/models", headers={**headers, "Origin": "https://example.test"}).status_code == 403
    assert public.get("/v1/models", headers={**headers, "Host": "example.test"}).status_code == 400
    monkeypatch.setenv("AI_STATION_LAN_HOST", "192.168.10.8")
    clear_settings_cache()
    assert public.get("/v1/models", headers=headers).status_code == 403


def test_reserved_device_groups_reject_overlap_and_filter_by_identity(model_id):
    from app.inference_resources import eligible_hardware

    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    profile = {"kind": "chat", "placement": "reserved", "device_identities": ["GPU-abc123"]}
    first = station.post(ENDPOINTS, json=configuration(model_id, alias="reserved-one", profile=profile))
    assert first.status_code == 201, first.text
    conflict = station.post(ENDPOINTS, json=configuration(model_id, alias="reserved-two", profile=profile))
    assert conflict.status_code == 409
    hardware = {
        "gpus": [{"index": 45, "uuid": "GPU-abc123"}, {"index": 2, "uuid": "GPU-other"}, {"index": 19}]
    }
    with control_session_factory()() as session:
        assert eligible_hardware(session, hardware) is hardware
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    with control_session_factory()() as session:
        assert eligible_hardware(session, hardware)["gpus"] == [{"index": 2, "uuid": "GPU-other"}]
        assert eligible_hardware(session, hardware, endpoint_id=first.json()["id"]) is hardware
