import asyncio
from types import SimpleNamespace

import pytest
from app import mcp_credentials
from app.db import control_session_factory
from app.mcp_local_inference import enforce
from app.mcp_operations import Chat, Preferences, enqueue_chat
from app.models import InferenceEndpoint, Run
from fastapi import HTTPException
from sqlalchemy import select
from test_inference_settings import create, model_id  # noqa: F401
from test_mcp_credentials import PASSWORD, SETTINGS, browser


def test_strict_local_mcp_credential_uses_only_the_bound_local_model(model_id):  # noqa: F811
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    endpoint = create(station, model_id, "hermes-local")
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    issued = (
        station.post(
            "/api/mcp/credentials",
            json={"name": "Strict Hermes", "profile": "strict-local", "local_endpoint_id": endpoint["id"]},
        )
        .raise_for_status()
        .json()
    )
    with control_session_factory()() as session:
        identity = mcp_credentials.authenticate(session, issued["token"], accounts_active=False)
        assert identity.local_endpoint_id == endpoint["id"]
        assert identity.capabilities == frozenset({"text", "images", "video", "audio", "artifacts"})
        selected = enforce(session, identity, Preferences())
        assert selected.model.startswith("llamacpp:")
        assert selected.web_search is False
        for preferences in [
            Preferences(web_search=True),
            Preferences(local_only=False),
            Preferences(provider="configured-other"),
            Preferences(model="ungranted-model"),
        ]:
            with pytest.raises(HTTPException) as error:
                enqueue_chat(
                    session, session, identity, Chat(message="Use this fixture", preferences=preferences)
                )
            assert error.value.status_code == 403
        assert session.scalar(select(Run.id)) is None
        row = session.get(InferenceEndpoint, endpoint["id"])
        row.enabled = False
        session.flush()
        with pytest.raises(HTTPException, match="alias is unavailable"):
            enforce(session, identity, Preferences())


def test_strict_scope_does_not_advertise_cloud_or_model_overrides():
    pytest.importorskip("mcp")
    from app.mcp_protocol import list_tools

    def chat_schema(local_endpoint_id):
        identity = SimpleNamespace(
            capabilities=frozenset({"text", "images", "artifacts"}),
            local_endpoint_id=local_endpoint_id,
            profile="strict-local" if local_endpoint_id else "chat-first",
        )
        ctx = SimpleNamespace(request=SimpleNamespace(state=SimpleNamespace(mcp_integration=identity)))
        tools = asyncio.run(list_tools(ctx, None)).tools
        return next(tool.input_schema for tool in tools if tool.name == "chat")

    assert "preferences" not in chat_schema("managed-endpoint")["properties"]
    assert "preferences" in chat_schema(None)["properties"]


def test_strict_local_image_discovery_lists_only_generation_models(session):
    from app.image_models import DefaultsWrite, change_default
    from app.mcp_operations import ToolArguments
    from app.mcp_tools import TOOLS

    change_default(DefaultsWrite(revision=0, mode="t2i", choice="juggernaut"), session)
    tool = TOOLS["list_image_generation_models"]
    identity = SimpleNamespace(
        profile="strict-local", capabilities=frozenset({"text", "images", "artifacts"})
    )
    assert tool.exposed(identity)
    result, _ = tool.handler(session, session, identity, ToolArguments(), None)
    assert result["default_model_id"] == "juggernaut"
    assert {"qwen", "juggernaut"}.issubset({entry["id"] for entry in result["models"]})
    assert "realesrgan" not in {entry["id"] for entry in result["models"]}
    assert all(set(entry) == {"id", "name"} for entry in result["models"])
    assert not tool.exposed(SimpleNamespace(profile="chat-first", capabilities=frozenset({"text"})))
