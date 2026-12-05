from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from app.api import app
from app.db import control_session_factory
from app.models import Conversation, Message, Run
from fastapi import HTTPException
from sqlalchemy import func, select
from test_account_private_api import accounts, private_app  # noqa: F401
from test_llama import load, tick_once
from test_llama import managed as managed
from test_mcp_credentials import PASSWORD, SETTINGS, browser, issue


@pytest.fixture
def integration(monkeypatch):
    from app.config import clear_settings_cache

    monkeypatch.setenv("AI_STATION_LLM_MODEL", "synthetic-local-planner")
    clear_settings_cache()
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    return issue(client, profile="custom", capabilities=["text", "images"]), client


def test_mcp_current_transcript_text_requires_audio_and_grants_no_prior_file_access(tmp_path, session):
    from app.artifacts import register_file
    from app.mcp_turn_policy import reply_sources_visible

    source = tmp_path / "transcript.txt"
    source.write_text("Synthetic recording transcript")
    artifact = register_file(
        session,
        source=source,
        artifact_type="text",
        mime_type="text/plain",
        original_filename=source.name,
        run_id=None,
    )
    session.flush()
    saved = {
        "transcript_sources": [
            {
                "available": True,
                "artifact_id": artifact.id,
                "sha256": artifact.sha256,
                "current_root_id": "current-operation",
            }
        ]
    }
    assert reply_sources_visible(session, None, {"audio"}, saved, current_root_id="current-operation")
    assert not reply_sources_visible(session, None, {"artifacts"}, saved, current_root_id="current-operation")
    assert not reply_sources_visible(session, None, {"audio"}, saved, current_root_id="other-operation")
    assert not reply_sources_visible(session, None, {"audio"}, saved)
    assert reply_sources_visible(session, None, {"audio", "artifacts"}, saved)


@pytest.mark.parametrize("state", ["partial", "replaced", "existing"])
def test_upload_cleanup_reclaims_only_the_created_inode(tmp_path, state):
    from app.artifacts import PendingArtifactFiles

    pending = PendingArtifactFiles()
    destination = tmp_path / "synthetic.txt"
    original = b"Pre-existing bytes from the isolated fixture."
    try:
        if state == "existing":
            destination.write_bytes(original)
            with pytest.raises(FileExistsError), pending.create("fixture", destination):
                pytest.fail("The upload opened an existing destination")
            assert not pending.artifact_ids
        else:
            with pytest.raises(OSError, match="Fixture write interrupted"):
                with pending.create("fixture", destination) as output:
                    output.write(b"Part of an unpublished file.")
                    raise OSError("Fixture write interrupted")
            assert pending.artifact_ids == {"fixture"}
            if state == "replaced":
                replacement = tmp_path / "replacement.txt"
                replacement.write_bytes(original)
                replacement.replace(destination)

        pending.discard_uncommitted(set())
        if state == "partial":
            assert not destination.exists()
        else:
            assert destination.read_bytes() == original
    finally:
        pending.close()


def test_chat_creates_one_durable_operation_and_uses_the_existing_conversation_controller(integration):
    from app.assistant_controller_tools import available_tools
    from app.mcp_operations import Chat, enqueue_chat, integration_session

    grant, client = integration
    token = grant["token"]
    body = Chat(message="Make a blue circle", idempotency_key="fixture-request")
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, body)
    with integration_session(app, token, write=True) as (session, control, identity):
        duplicate = enqueue_chat(session, control, identity, body.model_copy(update={"wait_seconds": 1}))
        assert duplicate.id == accepted.id
        with pytest.raises(HTTPException) as conflict:
            enqueue_chat(session, control, identity, body.model_copy(update={"message": "Different"}))
        assert conflict.value.status_code == 409

    with control_session_factory()() as session:
        run = session.get(Run, accepted.run_id)
        assert run.executor_type == "assistant_controller"
        assert run.parameters["controller_request"]["model"] == "synthetic-local-planner"
        assert "image.generate" in available_tools(run.parameters)
        assert "audio.music" not in available_tools(run.parameters)
        assert "studio.produce" not in available_tools(run.parameters)
        assert "web.search" not in available_tools(run.parameters)
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
        assert session.scalar(select(func.count()).select_from(Message).where(Message.role == "user")) == 1
        assert token not in str(run.parameters)

    response = client.get(f"/api/chat/conversations/{accepted.conversation_id}")
    assert response.status_code == 200
    assert response.json()["mcp_integration_id"] == grant["credential"]["id"]
    assert response.json()["mcp_integration_name"] == grant["credential"]["name"]


@pytest.mark.parametrize("event_has_reason", [True, False], ids=["current-reason", "prior-attempt-reason"])
def test_interrupted_chat_uses_the_current_run_diagnostic(accounts, event_has_reason):  # noqa: F811
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import get_operation
    from app.runs import transition
    from app.state import RunStatus

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(alice, profile="custom", capabilities=["text"])["token"]
    body = Chat(
        message="Keep this conversation available for inspection.",
        preferences={"model": "fixture"},
        idempotency_key="interrupted",
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, body)

    with control_session_factory()() as session:
        run = session.get(Run, accepted.run_id)
        transition(session, run, RunStatus.CLAIMED, event_type="run.claimed")
        if event_has_reason:
            transition(
                session,
                run,
                RunStatus.INTERRUPTED,
                event_type="run.interrupted",
                payload={"reason": "The fixture worker lost its execution state"},
            )
        else:
            transition(
                session,
                run,
                RunStatus.INTERRUPTED,
                event_type="run.interrupted",
                payload={"reason": "An earlier execution attempt was interrupted"},
            )
            transition(session, run, RunStatus.QUEUED, event_type="run.requeued")
            transition(session, run, RunStatus.CLAIMED, event_type="run.claimed")
            transition(session, run, RunStatus.INTERRUPTED, event_type="fixture.interrupted")
        assert not run.error_type and not run.error_message
        session.commit()

    with integration_session(app, token, write=True) as (session, control, identity):
        assert enqueue_chat(session, control, identity, body).id == accepted.id
        status = get_operation(session, control, identity, accepted.id)
    assert status["status"] == "interrupted" and status["terminal"]
    assert status["error"] == {
        "type": "Interrupted",
        "run_id": accepted.run_id,
        "message": (
            "The fixture worker lost its execution state"
            if event_has_reason
            else "The Run was interrupted. Inspect this Run in AI Station."
        ),
    }


@pytest.mark.parametrize("legacy_attachments", [True, False], ids=["repeated-attachments", "deduplicated"])
def test_chat_replay_upgrades_legacy_provider_and_attachment_spelling(integration, legacy_attachments):
    import hashlib
    import json

    from app.chat_providers import BUILTIN_KEY
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from test_images import png

    _, client = integration
    grant = issue(client, profile="custom", capabilities=["text", "artifacts"])
    source = (
        client.post("/api/images/uploads", files={"file": ("fixture.png", png(), "image/png")})
        .raise_for_status()
        .json()
    )
    artifact_id = UUID(source["id"])
    original = Chat(
        message="Describe this attachment.",
        input_artifact_ids=[artifact_id, artifact_id],
        preferences={"provider": "openai-compatible"},
        idempotency_key="legacy-duplicate-attachments",
    )
    legacy_args = original.model_dump(mode="json", exclude={"wait_seconds", "idempotency_key"})
    if not legacy_attachments:
        legacy_args["input_artifact_ids"] = [str(artifact_id)]
    legacy_hash = hashlib.sha256(
        json.dumps(["chat", legacy_args], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, original)
        accepted.request_hash = legacy_hash
        accepted_id = accepted.id

    retry = original.model_copy(
        update={"preferences": original.preferences.model_copy(update={"provider": BUILTIN_KEY})}
    )
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        same = enqueue_chat(session, control, identity, retry)
        assert same.id == accepted_id and same.request_hash != legacy_hash

    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        assert enqueue_chat(session, control, identity, original).id == accepted_id
        unique = retry.model_copy(update={"input_artifact_ids": [artifact_id]})
        assert enqueue_chat(session, control, identity, unique).id == accepted_id


@pytest.mark.parametrize("saved_external", [False, True], ids=["default", "saved-external"])
def test_chat_discovery_and_default_select_the_same_configured_local_provider(
    integration, monkeypatch, saved_external
):
    from app.config import clear_settings_cache
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider
    from app.personal_settings import preference_row

    grant, _ = integration
    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    clear_settings_cache()
    with control_session_factory()() as session:
        session.add(
            ChatProvider(
                key="fixture-local",
                name="Fixture local model",
                kind="openai-compatible",
                location="local",
                endpoint="http://127.0.0.1:18817/v1",
                default_model="fixture-text",
                enabled=True,
            )
        )
        if saved_external:
            session.add(
                ChatProvider(
                    key="fixture-cloud",
                    name="Fixture external model",
                    kind="openai-compatible",
                    location="external",
                    endpoint="https://fixture.invalid/v1",
                    default_model="external-text",
                    enabled=True,
                )
            )
            preference_row(session, "conversation_preferences", default={}).value = {
                "provider": "fixture-cloud",
                "model": "external-text",
            }
        session.commit()

    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        tool = TOOLS["get_capabilities"]
        overview, _ = tool.handler(session, control, identity, tool.arguments(), None)
        assert overview["readiness"]["conversation_model_configured"]
        with pytest.raises(HTTPException) as explicit:
            enqueue_chat(
                session,
                control,
                identity,
                Chat(message="Keep this provider", preferences={"provider": "local-openai-compatible"}),
            )
        assert explicit.value.status_code == 409
        if saved_external:
            for local_only in (True, False):
                with pytest.raises(HTTPException) as blocked:
                    enqueue_chat(
                        session,
                        control,
                        identity,
                        Chat(
                            message="Use this provider",
                            preferences={"provider": "fixture-cloud", "local_only": local_only},
                        ),
                    )
                assert blocked.value.status_code == 403
        accepted = enqueue_chat(session, control, identity, Chat(message="Hello"))
        conversation = session.get(Conversation, accepted.conversation_id)
        assert (conversation.provider, conversation.model) == ("fixture-local", "fixture-text")


def test_continued_chat_requires_an_explicit_external_provider(integration, monkeypatch):
    from app.mcp_operations import Chat, Preferences, enqueue_chat, integration_session
    from app.mcp_results import cancel_operation
    from app.models import ChatProvider, McpOperation

    _, client = integration
    monkeypatch.setenv("AI_STATION_OPENAI_API_KEY", "synthetic-provider-authorization")
    with control_session_factory()() as session:
        external = ChatProvider(
            key="fixture-external",
            name="Fixture external provider",
            kind="openai-compatible",
            location="external",
            endpoint="https://fixture.invalid/v1",
            secret_ref="env:AI_STATION_OPENAI_API_KEY",
            default_model="fixture-external-model",
        )
        session.add(external)
        session.flush()
        provider_id = external.id
        session.commit()
    grant = issue(client, profile="custom", capabilities=["text", "external_ai"])
    selected = Preferences(provider="fixture-external", local_only=False)
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        first = enqueue_chat(session, control, identity, Chat(message="First turn", preferences=selected))
        assert cancel_operation(session, control, identity, first.id)["status"] == "canceled"

    def continue_chat(preferences):
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            return enqueue_chat(
                session,
                control,
                identity,
                Chat(
                    message="Follow-up", conversation_id=UUID(first.conversation_id), preferences=preferences
                ),
            )

    with pytest.raises(HTTPException) as missing:
        continue_chat(Preferences(local_only=False))
    assert missing.value.status_code == 403 and "preferences.provider" in missing.value.detail
    with control_session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(McpOperation)) == 1
    continued = continue_chat(selected)
    assert continued.conversation_id == first.conversation_id
    with control_session_factory()() as session:
        assert (
            session.get(Run, continued.run_id).parameters["controller_provider"]["provider_id"] == provider_id
        )


@pytest.mark.parametrize("context", ["new", "continued", "provider-removed"])
def test_chat_model_only_selects_the_discovered_configured_provider(integration, context):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import cancel_operation
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider, McpOperation

    grant, _ = integration
    provider_fields = {
        "name": "Fixture conversation provider",
        "kind": "openai-compatible",
        "endpoint": "http://127.0.0.1:18817/v1",
    }
    with control_session_factory()() as session:
        local = ChatProvider(
            key="fixture-discovered", location="local", default_model="fixture-only", **provider_fields
        )
        session.add_all(
            [
                local,
                ChatProvider(
                    key="fixture-external",
                    name="Fixture external",
                    kind="openai-compatible",
                    endpoint="https://fixture.invalid/v1",
                    location="external",
                    default_model="fixture-only",
                ),
            ]
        )
        if context == "provider-removed":
            previous_provider = ChatProvider(
                key="fixture-previous",
                location="local",
                default_model="fixture-previous-model",
                **provider_fields,
            )
            session.add(previous_provider)
        session.flush()
        local_id = local.id
        previous_id = previous_provider.id if context == "provider-removed" else None
        session.commit()
    conversation_id = None
    if context != "new":
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            initial = enqueue_chat(
                session,
                control,
                identity,
                Chat(message="Start a conversation", preferences={"provider": previous_id}),
            )
            conversation_id = UUID(initial.conversation_id)
            assert cancel_operation(session, control, identity, initial.id)["status"] == "canceled"
        if previous_id:
            with control_session_factory()() as session:
                session.get(ChatProvider, previous_id).key = "fixture-retired"
                session.commit()
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        discover = TOOLS["get_model_info"]
        discovered, _ = discover.handler(
            session, control, identity, discover.arguments(model_id="fixture-only"), None
        )
        [entry] = discovered["models"]
        assert entry["provider"] == "fixture-discovered"
        args = Chat(
            message="Use the discovered model",
            conversation_id=conversation_id,
            preferences={"model": entry["id"]},
            idempotency_key="discovered-chat-model",
        )
        queued = enqueue_chat(session, control, identity, args)
        conversation = session.get(Conversation, queued.conversation_id)
        if conversation_id is not None:
            assert conversation.id == str(conversation_id)
        assert (conversation.provider, conversation.model) == (entry["provider"], entry["id"])
        run = session.get(Run, queued.run_id)
        assert run.parameters["controller_provider"]["provider_id"] == local_id
        assert run.parameters["controller_request"]["model"] == "fixture-only"
        count = control.scalar(select(func.count()).select_from(McpOperation))
        if context == "new":
            session.add(
                ChatProvider(
                    key="fixture-later-match",
                    location="local",
                    default_model="fixture-only",
                    **provider_fields,
                )
            )
            session.flush()
        assert enqueue_chat(session, control, identity, args).id == queued.id
        assert control.scalar(select(func.count()).select_from(McpOperation)) == count


def test_chat_ambiguous_discovered_model_requires_a_provider_or_matches_the_current_one(integration):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import cancel_operation
    from app.models import ChatProvider

    grant, _ = integration
    with control_session_factory()() as session:
        for key in ("fixture-a", "fixture-b"):
            session.add(
                ChatProvider(
                    key=key,
                    name=key,
                    kind="openai-compatible",
                    endpoint="http://127.0.0.1:18817/v1",
                    location="local",
                    default_model="fixture-model",
                )
            )
        session.commit()
    message = Chat(message="Hello", preferences={"model": "fixture-model"})
    with (
        pytest.raises(HTTPException) as ambiguous,
        integration_session(app, grant["token"], write=True) as (session, control, identity),
    ):
        enqueue_chat(session, control, identity, message)
    assert ambiguous.value.status_code == 409 and "preferences.provider" in ambiguous.value.detail
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        assert session.scalar(select(func.count()).select_from(Run)) == 0
        explicit = message.model_copy(
            update={"preferences": message.preferences.model_copy(update={"provider": "fixture-b"})}
        )
        first = enqueue_chat(session, control, identity, explicit)
        assert cancel_operation(session, control, identity, first.id)["status"] == "canceled"
        continued = enqueue_chat(
            session,
            control,
            identity,
            message.model_copy(update={"conversation_id": UUID(first.conversation_id)}),
        )
        assert continued.conversation_id == first.conversation_id
        assert session.get(Conversation, continued.conversation_id).provider == "fixture-b"


def test_chat_discovery_recognizes_the_accounts_saved_local_model(integration, monkeypatch):
    from app.config import clear_settings_cache
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS
    from app.personal_settings import preference_row

    grant, _ = integration
    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    clear_settings_cache()
    with control_session_factory()() as session:
        preference_row(session, "conversation_preferences", default={}).value = {
            "provider": "local-openai-compatible",
            "model": "account-text-fixture",
        }
        session.commit()
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        tool = TOOLS["get_capabilities"]
        overview, _ = tool.handler(session, control, identity, tool.arguments(), None)
        assert overview["readiness"]["conversation_model_configured"]
        discover = TOOLS["list_models"]
        found, _ = discover.handler(session, control, identity, discover.arguments(category="llm"), None)
        assert [row["id"] for row in found["models"]] == ["account-text-fixture"]
        accepted = enqueue_chat(session, control, identity, Chat(message="Hello"))
        assert session.get(Conversation, accepted.conversation_id).model == "account-text-fixture"


@pytest.mark.parametrize("continuing", [False, True], ids=["new", "continue"])
@pytest.mark.parametrize("legacy_receipt", [False, True], ids=["current-receipt", "legacy-receipt"])
def test_chat_selects_the_provider_for_a_discovered_managed_model(
    integration, managed, continuing, legacy_receipt
):
    from app.mcp_operations import Chat, _request_fingerprint, enqueue_chat, integration_session
    from app.mcp_results import cancel_operation
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider
    from app.personal_settings import preference_row

    grant, client = integration
    model_id, records = managed
    selected_id = f"llamacpp:{model_id}"
    with control_session_factory()() as session:
        session.add(
            ChatProvider(
                key="fixture-local",
                name="Fixture local model",
                kind="openai-compatible",
                location="local",
                endpoint="http://127.0.0.1:18817/v1",
                default_model="fixture-text",
                enabled=True,
            )
        )
        preference_row(session, "conversation_preferences", default={}).value = {
            "provider": "fixture-local",
            "model": "fixture-text",
        }
        session.commit()

    started = load(client, model_id)
    assert tick_once() == started["id"] and len(records) == 1
    with integration_session(app, grant["token"]) as (session, control, identity):
        details = TOOLS["get_model_info"]
        found, _ = details.handler(session, control, identity, details.arguments(model_id=selected_id), None)
        [entry] = found["models"]
        assert entry["availability"] == "ready" and entry["provider"] == "local-openai-compatible"

    conversation_id = None
    if continuing:
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            prior = enqueue_chat(session, control, identity, Chat(message="Start with my usual model"))
            conversation_id = UUID(prior.conversation_id)
            assert session.get(Conversation, prior.conversation_id).provider == "fixture-local"
            assert cancel_operation(session, control, identity, prior.id)["status"] == "canceled"

    with pytest.raises(HTTPException) as incompatible:
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            enqueue_chat(
                session,
                control,
                identity,
                Chat(
                    message="Use this model with the specified provider",
                    conversation_id=conversation_id,
                    preferences={"model": entry["id"], "provider": "fixture-local"},
                ),
            )
    assert incompatible.value.status_code == 409

    body = Chat(
        message="Use the discovered model",
        conversation_id=conversation_id,
        preferences={"model": entry["id"]},
        idempotency_key="managed-model-provider",
    )
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, body)
        if legacy_receipt:
            accepted.request_hash = _request_fingerprint(
                "chat", body.model_dump(mode="json", exclude={"wait_seconds", "idempotency_key"})
            )
        if conversation_id:
            assert accepted.conversation_id == str(conversation_id)
        conversation = session.get(Conversation, accepted.conversation_id)
        run = session.get(Run, accepted.run_id)
        assert (conversation.provider, conversation.model) == (entry["provider"], entry["id"])
        assert run.status == "queued" and run.parameters["controller_request"]["model"] == entry["id"]
        assert run.parameters["controller_provider"]["provider"] == entry["provider"]
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
    explicit = body.model_copy(
        update={"preferences": body.preferences.model_copy(update={"provider": entry["provider"]})}
    )
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        assert enqueue_chat(session, control, identity, explicit).id == accepted.id
    assert len(records) == 1


@pytest.mark.parametrize(
    ("source", "fallback"),
    [
        ("account", None),
        ("station", None),
        ("account", "builtin"),
        ("account", "provider"),
        ("station", "provider"),
        ("named", None),
        ("named", "builtin"),
    ],
)
def test_chat_rechecks_managed_default_before_selecting_a_local_fallback(
    integration, monkeypatch, source, fallback
):
    from uuid import uuid4

    from app.config import clear_settings_cache
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider
    from app.personal_settings import preference_row

    grant, _ = integration
    removed = f"llamacpp:{uuid4()}"
    station_default = "fixture-builtin" if fallback == "builtin" else ""
    monkeypatch.setenv("AI_STATION_LLM_MODEL", removed if source == "station" else station_default)
    clear_settings_cache()
    with control_session_factory()() as session:
        if source != "station":
            preference_row(session, "conversation_preferences", default={}).value = {
                "provider": "fixture-incompatible" if source == "named" else "local-openai-compatible",
                "model": removed,
            }
        if source == "named":
            session.add(
                ChatProvider(
                    key="fixture-incompatible",
                    name="Fixture incompatible provider",
                    kind="openai-compatible",
                    location="local",
                    endpoint="http://127.0.0.1:18815/v1",
                    default_model=removed,
                    enabled=True,
                )
            )
        if fallback == "provider":
            session.add(
                ChatProvider(
                    key="fixture-local",
                    name="Fixture local model",
                    kind="openai-compatible",
                    location="local",
                    endpoint="http://127.0.0.1:18817/v1",
                    default_model="fixture-text",
                    enabled=True,
                )
            )
        session.commit()

    with integration_session(app, grant["token"]) as (session, control, identity):
        tool = TOOLS["get_capabilities"]
        overview, _ = tool.handler(session, control, identity, tool.arguments(), None)
        assert overview["readiness"]["conversation_model_configured"] is (fallback is not None)
    with pytest.raises(HTTPException) as explicit:
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            enqueue_chat(session, control, identity, Chat(message="Hello", preferences={"model": removed}))
    assert explicit.value.status_code == 409

    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        assert session.scalar(select(func.count()).select_from(Conversation)) == 0
        assert session.scalar(select(func.count()).select_from(Run)) == 0
        if fallback is None:
            with pytest.raises(HTTPException) as unavailable:
                enqueue_chat(session, control, identity, Chat(message="Hello"))
            assert unavailable.value.status_code == 409
            return
        accepted = enqueue_chat(session, control, identity, Chat(message="Hello"))
        selected = session.get(Conversation, accepted.conversation_id)
        expected = {
            "builtin": ("local-openai-compatible", "fixture-builtin"),
            "provider": ("fixture-local", "fixture-text"),
        }
        assert (selected.provider, selected.model) == expected[fallback]
        assert session.get(Run, accepted.run_id).status == "queued"


@pytest.mark.parametrize("fallback", ["none", "ready_model", "local_provider", "configured_model"])
def test_chat_readiness_and_defaults_ignore_stale_managed_runtimes(
    integration, managed, monkeypatch, fallback
):
    from app.config import clear_settings_cache
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider, RuntimeInstance
    from app.runner_client import RunnerClient

    grant, client = integration
    model_id, records = managed
    monkeypatch.setenv(
        "AI_STATION_LLM_MODEL", f"llamacpp:{model_id}" if fallback == "configured_model" else ""
    )
    clear_settings_cache()
    with control_session_factory()() as session:
        for name, metadata in (
            ("Incomplete entry", {}),
            ("Missing model", {"model_file_id": "00000000-0000-4000-8000-000000000001"}),
            ("Wrong definition", {"model_file_id": model_id, "model_definition_id": "unbound-definition"}),
        ):
            session.add(
                RuntimeInstance(
                    runtime_key="llama.cpp",
                    name=name,
                    ownership="managed",
                    status="ready",
                    metadata_json=metadata,
                )
            )
        if fallback == "local_provider":
            session.add(
                ChatProvider(
                    key="fixture-local",
                    name="Fixture local model",
                    kind="openai-compatible",
                    location="local",
                    endpoint="http://127.0.0.1:18817/v1",
                    default_model="fixture-text",
                    enabled=True,
                )
            )
        session.commit()
    if fallback == "ready_model":
        started = load(client, model_id)
        assert tick_once() == started["id"]
        assert len(records) == 1

    def unexpected_probe(*args, **kwargs):
        pytest.fail("Inspecting the local default must not probe or start a runtime")

    monkeypatch.setattr(RunnerClient, "request", unexpected_probe)
    with integration_session(app, grant["token"]) as (session, control, identity):
        tool = TOOLS["get_capabilities"]
        overview, _ = tool.handler(session, control, identity, tool.arguments(), None)
        assert overview["readiness"]["conversation_model_configured"] is (fallback != "none")
        assert session.scalar(select(func.count()).select_from(Conversation)) == 0
    request = Chat(message="Hello")
    if fallback == "none":
        with pytest.raises(HTTPException) as unavailable:
            with integration_session(app, grant["token"], write=True) as (session, control, identity):
                enqueue_chat(session, control, identity, request)
        assert unavailable.value.status_code == 409
        return
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, request)
        selected = session.get(Conversation, accepted.conversation_id)
        expected = {
            "ready_model": ("local-openai-compatible", f"llamacpp:{model_id}"),
            "configured_model": ("local-openai-compatible", f"llamacpp:{model_id}"),
            "local_provider": ("fixture-local", "fixture-text"),
        }
        assert (selected.provider, selected.model) == expected[fallback]
        assert session.get(Run, accepted.run_id).status == "queued"


@pytest.mark.parametrize("saved_default", [False, True], ids=["configured-order", "saved-default"])
@pytest.mark.parametrize("fallback", [False, True], ids=["no-alternative", "working-alternative"])
def test_chat_automatic_selection_skips_local_provider_with_missing_credentials(
    integration, monkeypatch, saved_default, fallback
):
    from app.config import clear_settings_cache
    from app.mcp_operations import Chat, configured_text_models, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider
    from app.personal_settings import preference_row
    from app.runner_client import RunnerClient

    grant, _ = integration
    token = grant["token"]
    monkeypatch.setenv("AI_STATION_LLM_MODEL", "")
    monkeypatch.delenv("AI_STATION_TEST_MCP_UNSET_PROVIDER_SECRET", raising=False)
    clear_settings_cache()

    def reject_probe(*args, **kwargs):
        pytest.fail("Selecting a configured local provider must not probe or start a Runner")

    monkeypatch.setattr(RunnerClient, "request", reject_probe)
    with control_session_factory()() as session:
        session.add(
            ChatProvider(
                name="A fixture with missing credentials",
                key="fixture-missing-credentials",
                endpoint="http://127.0.0.1:18815/v1",
                location="local",
                kind="openai-compatible",
                secret_ref="env:AI_STATION_TEST_MCP_UNSET_PROVIDER_SECRET",
                default_model="fixture-missing-model",
            )
        )
        if fallback:
            session.add(
                ChatProvider(
                    name="B available fixture",
                    key="fixture-available",
                    endpoint="http://127.0.0.1:18817/v1",
                    location="local",
                    kind="openai-compatible",
                    default_model="fixture-available-model",
                )
            )
        if saved_default:
            preference_row(session, "conversation_preferences", default={}).value = {
                "provider": "fixture-missing-credentials",
                "model": "fixture-missing-model",
            }
        session.commit()

    for preferences in (
        {"provider": "fixture-missing-credentials"},
        {"model": "fixture-missing-model"},
    ):
        with pytest.raises(HTTPException) as unavailable:
            with integration_session(app, token, write=True) as (session, control, identity):
                enqueue_chat(session, control, identity, Chat(message="Hello", preferences=preferences))
        assert unavailable.value.status_code == 409 and "secret is missing" in unavailable.value.detail

    with integration_session(app, token) as (session, control, identity):
        assert session.scalar(select(func.count()).select_from(Run)) == 0
        assert ("fixture-missing-credentials", "fixture-missing-model") in configured_text_models(session)
        tool = TOOLS["get_capabilities"]
        overview, _ = tool.handler(session, control, identity, tool.arguments(), None)
        assert overview["readiness"]["conversation_model_configured"] is fallback

    if not fallback:
        with pytest.raises(HTTPException) as unavailable:
            with integration_session(app, token, write=True) as (session, control, identity):
                enqueue_chat(session, control, identity, Chat(message="Hello"))
        assert unavailable.value.status_code == 409
        assert "Choose a local conversation model" in unavailable.value.detail
        return

    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, Chat(message="Hello"))
        selected = session.get(Conversation, accepted.conversation_id)
        assert (selected.provider, selected.model) == ("fixture-available", "fixture-available-model")
        assert session.get(Run, accepted.run_id).status == "queued"


def test_another_integration_cannot_reuse_the_conversation_and_revocation_is_rechecked(integration):
    from app.mcp_operations import Chat, enqueue_chat, integration_session

    first, client = integration
    second = issue(client, profile="custom", capabilities=["text"])
    with integration_session(app, first["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, Chat(message="Start here"))
    with pytest.raises(HTTPException) as missing:
        with integration_session(app, second["token"], write=True) as (session, control, identity):
            enqueue_chat(
                session,
                control,
                identity,
                Chat(message="Continue", conversation_id=UUID(accepted.conversation_id)),
            )
    assert missing.value.status_code == 404
    client.delete(f"/api/mcp/credentials/{first['credential']['id']}").raise_for_status()
    conversation = client.get(f"/api/chat/conversations/{accepted.conversation_id}").raise_for_status().json()
    assert conversation["mcp_integration_name"] == first["credential"]["name"]
    with pytest.raises(HTTPException) as unauthorized:
        with integration_session(app, first["token"]):
            pytest.fail("Revoked credential reached a scoped session")
    assert unauthorized.value.status_code == 401


@pytest.mark.parametrize("grant_memory", [False, True], ids=["chat-first", "custom-memory"])
def test_account_memory_requires_an_explicit_mcp_grant(integration, grant_memory):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.memory import upsert_memory
    from app.personal_memory import recalled, schedule_capture
    from test_personal_memory import consent, execute

    _, client = integration
    profile = {"profile": "custom", "capabilities": ["text", "personal_memory"]} if grant_memory else {}
    grant = issue(client, **profile)
    with control_session_factory()() as session:
        consent(session, use=True, learn=True)
        stored = upsert_memory(session, scope="global", content="My name is Casey", pinned=True)
        session.commit()
        stored_id = stored.id

    token = grant["token"]
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(session, control, identity, Chat(message="My name is Casey"))

    with control_session_factory()() as session:
        run = session.get(Run, operation.run_id)
        recall_id = run.parameters.get("personal_memory_recall_id")
        assert bool(recall_id) is grant_memory
        if grant_memory:
            execute(session, session.get(Run, recall_id))
            assert [source["id"] for source in recalled(session, run)["sources"]] == [stored_id]
        run.status = "succeeded"
        assert (schedule_capture(session, run) is not None) is grant_memory
        session.commit()

    context = f"/api/chat/conversations/{operation.conversation_id}/context"
    requested = client.patch(context, json={"auto_summary": True, "personal_memory": True})
    assert requested.status_code == (200 if grant_memory else 403)
    if grant_memory:
        client.patch(context, json={"auto_summary": True, "personal_memory": False}).raise_for_status()
        with control_session_factory()() as session:
            assert recalled(session, session.get(Run, operation.run_id)) is None
        client.patch(context, json={"auto_summary": True, "personal_memory": True}).raise_for_status()
        with control_session_factory()() as session:
            consent(session, use=False, learn=False, revision=1)
            assert recalled(session, session.get(Run, operation.run_id)) is None
        with integration_session(app, token, write=True) as (session, control, identity):
            continued = enqueue_chat(
                session,
                control,
                identity,
                Chat(message="What is my name?", conversation_id=operation.conversation_id),
            )
            assert "personal_memory_recall_id" not in session.get(Run, continued.run_id).parameters
    else:
        summary = client.patch(context, json={"auto_summary": True}).raise_for_status().json()
        assert summary["auto_summary"]
        assert summary["personal_memory"] is False


def test_operation_status_cancellation_and_library_bytes_are_scoped(integration, tmp_path):
    from app.artifacts import register_file
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import cancel_operation, get_operation
    from app.mcp_tools import TOOLS
    from app.mcp_transfer import artifact_payload
    from PIL import Image

    original, client = integration
    grant = issue(client, profile="custom", capabilities=["text", "images", "artifacts"])
    library = TOOLS["list_artifacts"]
    origin = "http://127.0.0.1:8765"
    image_path = tmp_path / "fixture.png"
    Image.new("RGB", (5, 7), "blue").save(image_path)
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(session, control, identity, Chat(message="Create an image"))
        artifact = register_file(
            session,
            source=image_path,
            artifact_type="image",
            mime_type="image/png",
            original_filename="fixture.png",
            run_id=accepted.run_id,
        )
        artifact_id = artifact.id
    with integration_session(app, original["token"]) as (session, control, identity):
        with pytest.raises(HTTPException) as denied:
            get_operation(session, control, identity, UUID(accepted.id))
        assert denied.value.status_code == 404
        with pytest.raises(HTTPException) as denied:
            artifact_payload(session, control, identity, UUID(artifact_id), origin)
        assert denied.value.status_code == 403
    with integration_session(app, grant["token"]) as (session, control, identity):
        result = get_operation(session, control, identity, UUID(accepted.id))
        assert result["status"] == "queued"
        assert result["next_action"]["tool"] == "get_status"
        details, content = artifact_payload(session, control, identity, UUID(artifact_id), origin)
        assert details["operation_id"] == accepted.id
        assert details["conversation_id"] == accepted.conversation_id
        assert details["dimensions"] == {"width": 5, "height": 7}
        assert details["download_url"].endswith(f"/mcp/artifacts/{artifact_id}")
        assert content.data == image_path.read_bytes()
        assert content.mime_type == "image/png"
        listing, _ = library.handler(session, control, identity, library.arguments(kind="image"), origin)
        [listed] = listing["artifacts"]
        assert listed == {key: value for key, value in details.items() if key != "embedded"}
    library_client = issue(client, profile="custom", capabilities=["artifacts"])
    with integration_session(app, library_client["token"]) as (session, control, identity):
        details, content = artifact_payload(session, control, identity, UUID(artifact_id), origin)
        assert details["operation_id"] is None and details["conversation_id"] is None
        assert content.data == image_path.read_bytes()
        listing, _ = library.handler(session, control, identity, library.arguments(kind="image"), origin)
        assert listing["artifacts"] == [{key: value for key, value in details.items() if key != "embedded"}]
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        assert cancel_operation(session, control, identity, UUID(accepted.id))["status"] == "canceled"
    with integration_session(app, grant["token"]) as (session, control, identity):
        result = get_operation(session, control, identity, UUID(accepted.id))
        assert result["status"] == "canceled"
        assert result["next_action"] is None


@pytest.mark.parametrize("stopped_first", [False, True])
def test_mcp_image_retry_preserves_the_original_operation_and_stop_boundary(
    integration, monkeypatch, stopped_first
):
    from uuid import uuid4

    from app.mcp_operations import active_operation, integration_session
    from app.mcp_results import cancel_operation, get_operation
    from app.mcp_tools import TOOLS
    from app.models import McpOperation
    from app.runner_client import RunnerClient
    from app.runs import mark_failed, transition
    from app.state import RunStatus

    grant, client = integration
    tool = TOOLS["generate_image"]
    token = grant["token"]
    with integration_session(app, token, write=True) as (session, control, identity):
        receipt = tool.mutate_operation(session, control, identity, tool.arguments(prompt="A blue rectangle"))
        operation_id, run_id, task_id = receipt.id, receipt.run_id, receipt.task_id
        if stopped_first:
            assert cancel_operation(session, control, identity, operation_id)["status"] == "canceled"
        else:
            run = session.get(Run, run_id)
            transition(session, run, RunStatus.CLAIMED, event_type="fixture.claimed")
            mark_failed(session, run, "FixtureRenderFailure", "Synthetic image failure")

    monkeypatch.setattr(RunnerClient, "inspect_process", lambda self, identity: {"alive": False})
    response = client.post(f"/api/images/runs/{run_id}/retry", json={"client_request_id": str(uuid4())})
    retry = response.raise_for_status().json()
    assert (retry["task_id"] != task_id) is stopped_first
    with integration_session(app, token, write=True) as (session, control, identity):
        pending = get_operation(session, control, identity, operation_id)
        assert pending["operation_id"] == operation_id and pending["task_id"] == task_id
        assert (retry["id"] in pending["run_ids"]) is not stopped_first
        assert pending["status"] == ("canceled" if stopped_first else "queued")
        assert pending["terminal"] is stopped_first
        active = control.scalar(select(active_operation()).where(McpOperation.id == operation_id))
        assert bool(active) is not stopped_first
        stopped = cancel_operation(session, control, identity, operation_id)
        assert stopped["status"] == "canceled"
        assert session.get(Run, retry["id"]).status == ("queued" if stopped_first else "canceled")
        assert control.get(McpOperation, operation_id).run_id == run_id


@pytest.mark.parametrize("provider_key", ["alice-provider", "openai-compatible"])
def test_named_integration_uses_existing_account_ownership(accounts, tmp_path, provider_key):  # noqa: F811
    from app.artifacts import register_file
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import get_operation
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider
    from PIL import Image

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["text", "artifacts"])
    other = issue(bob, profile="custom", capabilities=["text", "artifacts"])
    body = Chat(message="An Alice-only turn", preferences={"model": "test-model"})
    private_file = tmp_path / "alice.png"
    Image.new("RGB", (6, 4), "blue").save(private_file)
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        provider = ChatProvider(
            key=provider_key,
            name="Alice fixture provider",
            location="local",
            endpoint="http://127.0.0.1:18200/v1",
            default_model="alice-fixture",
        )
        session.add(provider)
        session.flush()
        provider_id = provider.id
        operation = enqueue_chat(session, control, identity, body)
        assert session.get(Conversation, operation.conversation_id).owner_id == identity.owner_id
        artifact_id = register_file(
            session,
            source=private_file,
            artifact_type="image",
            mime_type="image/png",
            original_filename=private_file.name,
            run_id=operation.run_id,
        ).id
    library = TOOLS["list_artifacts"]
    catalog = TOOLS["list_models"]
    detail = TOOLS["get_model_info"]
    local_model = detail.arguments(model_id="alice-fixture")
    with integration_session(app, grant["token"]) as (session, control, identity):
        assert get_operation(session, control, identity, operation.id)["status"] == "queued"
        listed, _ = library.handler(session, control, identity, library.arguments(), None)
        [artifact] = listed["artifacts"]
        assert (artifact["id"], artifact["operation_id"], artifact["conversation_id"]) == (
            artifact_id,
            operation.id,
            operation.conversation_id,
        )
        results, _ = catalog.handler(session, control, identity, catalog.arguments(category="llm"), None)
        assert "alice-fixture" in {item["id"] for item in results["models"]}
        results, _ = detail.handler(session, control, identity, local_model, None)
        assert results["models"][0]["provider"] == (
            provider_id if provider_key == "openai-compatible" else provider_key
        )
    with integration_session(app, other["token"]) as (session, control, identity):
        with pytest.raises(HTTPException) as denied:
            get_operation(session, control, identity, operation.id)
        assert denied.value.status_code == 404
        listed, _ = library.handler(session, control, identity, library.arguments(), None)
        assert listed == {"artifacts": [], "next_offset": None}
        cursor = library.arguments(before="2100-01-01T00:00:00Z", before_id=artifact_id)
        listed, _ = library.handler(session, control, identity, cursor, None)
        assert listed == {"artifacts": [], "next_offset": None, "next_before": None}
        results, _ = catalog.handler(session, control, identity, catalog.arguments(category="llm"), None)
        assert "alice-fixture" not in {item["id"] for item in results["models"]}
        with pytest.raises(HTTPException) as denied:
            detail.handler(session, control, identity, local_model, None)
        assert denied.value.status_code == 404
    with pytest.raises(HTTPException) as denied:
        with integration_session(app, other["token"], write=True) as (session, control, identity):
            enqueue_chat(
                session,
                control,
                identity,
                Chat(message="Try another account's provider", preferences={"provider": provider_id}),
            )
    assert denied.value.status_code == 404
    assert alice.get(f"/api/chat/conversations/{operation.conversation_id}").status_code == 200
    assert bob.get(f"/api/chat/conversations/{operation.conversation_id}").status_code == 404
    assert (
        browser()
        .get(f"/mcp/artifacts/{artifact_id}", headers={"Authorization": f"Bearer {other['token']}"})
        .status_code
        == 404
    )


@pytest.mark.parametrize("named_account", [False, True], ids=["operator", "admin-account"])
def test_artifact_grant_excludes_station_backup_reports(request, tmp_path, named_account):
    from app.artifacts import register_file
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS

    if named_account:
        client, _, _ = request.getfixturevalue("accounts")
    else:
        client = browser()
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["text", "artifacts"])
    run_id = client.post("/api/maintenance/backups", json={}).raise_for_status().json()["id"]
    source = tmp_path / "fixture.json"
    source.write_text('{"fixture": true}')
    with integration_session(app, grant["token"], write=True) as (session, _, _):
        artifact_ids = [
            register_file(
                session,
                source=source,
                artifact_type="json",
                mime_type="application/json",
                original_filename=filename,
                run_id=producing_run,
            ).id
            for filename, producing_run in [("backup-report.json", run_id), ("fixture.json", None)]
        ]
    backup_id, library_id = artifact_ids
    assert client.get(f"/api/artifacts/{backup_id}/file").content == source.read_bytes()

    library = TOOLS["list_artifacts"]
    retrieve = TOOLS["get_artifact"]
    with integration_session(app, grant["token"]) as (session, control, identity):
        listed, _ = library.handler(session, control, identity, library.arguments(), None)
        assert [artifact["id"] for artifact in listed["artifacts"]] == [library_id]
        with pytest.raises(HTTPException) as denied:
            retrieve.handler(session, control, identity, retrieve.arguments(artifact_id=backup_id), None)
        assert denied.value.status_code == 404
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        with pytest.raises(HTTPException) as denied:
            enqueue_chat(
                session,
                control,
                identity,
                Chat(message="Summarize the fixture", input_artifact_ids=[backup_id]),
            )
        assert denied.value.status_code == 404
    headers = {"Authorization": f"Bearer {grant['token']}"}
    mcp = browser()
    assert mcp.get(f"/mcp/artifacts/{backup_id}", headers=headers).status_code == 404
    assert mcp.get(f"/mcp/artifacts/{library_id}", headers=headers).content == source.read_bytes()


def test_concurrent_retries_and_durable_queue_limit(integration):
    from app.mcp_operations import MAX_ACTIVE_OPERATIONS, Chat, enqueue_chat, integration_session

    grant, _ = integration

    def submit(message, key):
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            return enqueue_chat(session, control, identity, Chat(message=message, idempotency_key=key)).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, "The same concurrent message", "concurrent-key")
        second = pool.submit(submit, "The same concurrent message", "concurrent-key")
        assert first.result() == second.result()
    for attempt in range(MAX_ACTIVE_OPERATIONS - 1):
        submit(f"New operation {attempt}", f"quota-{attempt}")
    with pytest.raises(HTTPException) as throttled:
        submit("One operation over the quota", "quota-extra")
    assert throttled.value.status_code == 429


def test_concurrent_clients_keep_separate_histories_and_hide_pending_replies(accounts):  # noqa: F811
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_tools import TOOLS

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    tokens = [issue(alice, profile="custom", capabilities=["text"])["token"] for _ in range(2)]
    prompts = ["First independent conversation", "Second independent conversation"]

    def submit(token, prompt):
        with integration_session(app, token, write=True) as (session, control, identity):
            return enqueue_chat(
                session,
                control,
                identity,
                Chat(message=prompt, preferences={"model": "fixture"}, idempotency_key="first"),
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, token, prompt) for token, prompt in zip(tokens, prompts, strict=True)]
        first, second = [future.result() for future in futures]
    assert first.id != second.id and first.conversation_id != second.conversation_id

    listing = TOOLS["list_conversations"]
    details = TOOLS["get_conversation"]
    for token, prompt, own, foreign in zip(tokens, prompts, (first, second), (second, first), strict=True):
        with integration_session(app, token) as (session, control, identity):
            result, _ = listing.handler(session, control, identity, listing.arguments(), None)
            assert [row["id"] for row in result["conversations"]] == [own.conversation_id]
            with pytest.raises(HTTPException) as denied:
                foreign_id = details.arguments(conversation_id=foreign.conversation_id)
                details.handler(session, control, identity, foreign_id, None)
            assert denied.value.status_code == 404
            args = details.arguments(conversation_id=own.conversation_id)
            result, _ = details.handler(session, control, identity, args, None)
            assert [(row["role"], row["message"]) for row in result["messages"]] == [("user", prompt)]
