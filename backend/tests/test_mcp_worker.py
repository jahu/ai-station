import hashlib
import json
import re
from uuid import UUID

import pytest
from app.api import app
from app.mcp_operations import Chat, enqueue_chat, integration_session
from app.mcp_results import get_operation
from app.mcp_transfer import artifact_payload
from test_assistant_controller import drain, finish, submit, tool
from test_assistant_controller import model as model  # noqa: F401
from test_assistant_react_workflow import action as react_action
from test_assistant_react_workflow import react_model as react_model  # noqa: F401
from test_assistant_web_source_bindings import URL, web  # noqa: F401
from test_conversation_effects import film_bridge as film_bridge  # noqa: F401
from test_conversation_effects import mix_bridge as mix_bridge  # noqa: F401
from test_conversation_effects import sound_bridge as sound_bridge  # noqa: F401
from test_image_models import registered
from test_images import bridge as bridge  # noqa: F401
from test_mcp_credentials import PASSWORD, SETTINGS, browser, issue
from test_media_jobs import bridge as video_bridge  # noqa: F401
from test_verified_image_edit import drain as drain_edits
from test_verified_image_edit import edit_runtime as edit_runtime  # noqa: F401
from test_vision import vision_runtime as vision_runtime  # noqa: F401


@pytest.mark.parametrize("selection", ["catalog", "model-only", "disabled-after-queue"])
@pytest.mark.parametrize("collision", ["legacy-alias", "provider-uuid"])
def test_mcp_saved_provider_with_colliding_key_keeps_its_binding(model, monkeypatch, selection, collision):  # noqa: F811
    from app.chat_providers import BUILTIN_KEY
    from app.db import control_session_factory
    from app.mcp_tools import TOOLS
    from app.models import ChatProvider, Run
    from fastapi import HTTPException

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text"])["token"]
    key = "openai-compatible"
    if collision == "provider-uuid":
        key = "af3ab39d-c096-4bcf-af91-651eafbc1820"
        with control_session_factory()() as session:
            session.add(
                ChatProvider(
                    id=key,
                    key="fixture-other-provider",
                    name="Another configured local provider",
                    location="local",
                    endpoint="http://127.0.0.1:18819/v1",
                    default_model="fixture-other-model",
                )
            )
            session.commit()
    provider = (
        client.post(
            "/api/chat/providers",
            json={
                "key": key,
                "name": "Fixture named local provider",
                "location": "local",
                "endpoint": "http://127.0.0.1:18817/v1",
                "default_model": "fixture-collision-model",
            },
        )
        .raise_for_status()
        .json()
    )
    catalog = TOOLS["list_models"]
    with integration_session(app, token, write=True) as (session, control, identity):
        discovered, _ = catalog.handler(session, control, identity, catalog.arguments(category="llm"), None)
        entry = next(item for item in discovered["models"] if item["id"] == provider["default_model"])
        preferences = {"model": entry["id"]}
        if selection != "model-only":
            preferences["provider"] = entry["provider"]
        args = Chat(
            message="Reply using the selected model", preferences=preferences, idempotency_key="pick-provider"
        )
        operation = enqueue_chat(session, control, identity, args)
        accepted_id, conversation_id = operation.id, operation.conversation_id
        frozen = session.get(Run, operation.run_id).parameters["controller_provider"]
        assert frozen["provider_id"] == provider["id"]
        assert frozen["endpoint"] == provider["endpoint"]
        assert entry["provider"] == provider["id"]
        assert enqueue_chat(session, control, identity, args).id == accepted_id
        if collision == "provider-uuid" and selection != "model-only":
            different = args.model_copy(
                update={"preferences": args.preferences.model_copy(update={"provider": key})}
            )
            with pytest.raises(HTTPException) as conflict:
                enqueue_chat(session, control, identity, different)
            assert conflict.value.status_code == 409

    browser_detail = client.get(f"/api/chat/conversations/{conversation_id}").raise_for_status().json()
    assert provider["key"] == key and provider["reference"] == provider["id"]
    assert browser_detail["provider"] == provider["id"]
    assert browser_detail["provider_name"] == provider["name"]
    browser_catalog = client.get("/api/chat/model-catalog").raise_for_status().json()
    [choice] = [item for item in browser_catalog["models"] if item["model_key"] == provider["default_model"]]
    assert choice["provider_key"] == provider["id"]
    if collision == "provider-uuid" and selection == "catalog":
        endpoints = []
        monkeypatch.setattr(
            "app.chat_providers.discover_models", lambda endpoint, **_: endpoints.append(endpoint) or []
        )
        for reference in (key, provider["reference"]):
            client.get("/api/chat/model-catalog", params={"discover_provider": reference}).raise_for_status()
        assert endpoints == ["http://127.0.0.1:18819/v1", provider["endpoint"]]
    deleted = client.delete(f"/api/chat/providers/{provider['id']}")
    assert deleted.status_code == 409

    if selection == "disabled-after-queue":
        client.patch(f"/api/chat/providers/{provider['id']}", json={"enabled": False}).raise_for_status()
    model["outcomes"] = [{"kind": "text", "description": "A short reply"}]
    model["decisions"] = [tool("chat.reply", instruction="Reply to the user")]
    drain()
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, accepted_id)
    if selection == "disabled-after-queue":
        assert result["status"] == "failed" and result["error"]
        assert not model["intent_calls"] and not model["calls"]
    else:
        assert result["status"] == "succeeded", result["error"]
        assert result["assistant_message"] == model["reply"]
        assert {call["endpoint"] for call in model["intent_calls"] + model["calls"]} == {provider["endpoint"]}

    with integration_session(app, token, write=True) as (session, control, identity):
        legacy = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message="Use the legacy built-in alias",
                preferences={"provider": "openai-compatible", "model": "test-model"},
            ),
        )
        assert session.get(Run, legacy.run_id).parameters["controller_provider"]["provider"] == BUILTIN_KEY


def test_mcp_turn_persists_worker_results_and_follows_the_previous_image(model, bridge):  # noqa: F811
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    token = grant["token"]
    model["decisions"] = [tool("image.generate", instruction="A futuristic Warsaw at night"), finish(1)]
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Generate a futuristic Warsaw at night", preferences={"model": "test-model"}),
        )
        assert get_operation(session, control, identity, accepted.id)["status"] == "queued"
    drain()
    # Each poll and turn opens new authorization and database sessions. No
    # persisted result is recovered from an MCP connection or worker object.
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, accepted.id)
        assert result["status"] == "succeeded", result["error"]
        assert result["assistant_message"] == "The requested results are ready."
        [artifact] = result["artifacts"]
        _, payload = artifact_payload(
            session, control, identity, UUID(artifact["id"]), "http://127.0.0.1:8765"
        )
        assert payload.data.startswith(b"\x89PNG\r\n\x1a\n")
    model["outcomes"][0].update(reference_mode="provided", source_inputs=["previous:image:1"])
    model["decisions"] = [
        tool("image.recompose", instruction="Make it look like a watercolor", images=["previous:image:1"]),
        finish(1),
    ]
    with integration_session(app, token, write=True) as (session, control, identity):
        second = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message="Make the previous image look like a watercolor painting",
                conversation_id=UUID(accepted.conversation_id),
            ),
        )
        assert second.conversation_id == accepted.conversation_id
    drain()
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, second.id)
        assert result["status"] == "succeeded", result["error"]
        assert result["artifacts"][0]["id"] != artifact["id"]


@pytest.mark.parametrize("verdict", ["passed", "failed"])
def test_mcp_react_edit_only_delivers_the_verified_result(edit_runtime, monkeypatch, verdict):  # noqa: F811
    from app import assistant_decisions
    from app.db import control_session_factory
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.mcp_tools import TOOLS
    from app.models import Artifact, Run
    from fastapi import HTTPException
    from sqlalchemy import select

    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    edit_runtime.update(identical_first=True, verdict=verdict)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text", "images", "artifacts"])["token"]
    headers = {"Authorization": f"Bearer {token}"}
    origin = "http://127.0.0.1:8765"
    actions = [
        react_action("image_generate", instruction="A red rectangle", image_model="qwen"),
        "Thought: The image is ready.\nAnswer: Here is the original red rectangle.",
    ]
    intent = {"kind": "image", "description": "A red rectangle", "reference_mode": "independent"}
    original_infer = assistant_decisions.infer
    monkeypatch.setattr(LocalChatProvider, "models", lambda _: ["test-model"])

    async def infer(session, run, messages, *, json_output=True):
        if run.executor_type != "assistant_decision":
            return await original_infer(session, run, messages, json_output=json_output)
        if messages[0]["content"].startswith("Infer the user's requested outcomes"):
            return json.dumps({"reason": "Fulfil the request", "immediate": [intent]})
        return actions.pop(0)

    monkeypatch.setattr(assistant_decisions, "infer", infer)
    with integration_session(app, token, write=True) as (session, control, identity):
        first = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Make a red rectangle", preferences={"model": "test-model"}),
        )
    drain_edits(edit_runtime)
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, first.id, origin=origin)
        assert result["status"] == "succeeded", result["error"]
        [original] = result["artifacts"]

    intent.update(
        description="Make the same rectangle blue",
        reference_mode="provided",
        source_inputs=["previous:image:1"],
    )
    actions.extend(
        [
            react_action(
                "image_edit", instruction="Change red to blue; keep the shape", images=["previous:image:1"]
            ),
            "Thought: The edit was verified.\nAnswer: Your edited image is ready.",
        ]
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        second = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message="Change the previous image to blue and keep the shape",
                conversation_id=UUID(first.conversation_id),
            ),
        )
    assert second.conversation_id == first.conversation_id

    def access(artifact_id):
        listing = TOOLS["list_artifacts"]
        with integration_session(app, token) as (session, control, identity):
            page, _ = listing.handler(session, control, identity, listing.arguments(kind="image"), origin)
            listed = artifact_id in {item["id"] for item in page["artifacts"]}
            try:
                _, content = artifact_payload(session, control, identity, UUID(artifact_id), origin)
            except HTTPException as exc:
                inline = exc.status_code
            else:
                assert content is not None
                inline = 200
        download = client.get(f"/mcp/artifacts/{artifact_id}", headers=headers)
        return (listed, inline, download.status_code)

    pending_filter = Artifact.metadata_json["image_edit_review"]["status"].as_string() == "pending"
    for _ in range(45):
        with control_session_factory()() as session:
            assert tick(session, "mcp edit fixture", executors=edit_runtime["executors"]) is not None
            candidate_id = session.scalar(select(Artifact.id).where(pending_filter))
        if candidate_id:
            break
    else:
        pytest.fail("Verified edit never reached candidate review")
    before_review = access(candidate_id)
    drain_edits(edit_runtime)

    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, second.id, origin=origin)
        assert session.get(Run, second.run_id).parameters["controller_protocol"] == "llamaindex-react-v1"
        [edit] = list(session.scalars(select(Run).where(Run.executor_type == "image_edit")))
        [source] = edit.parameters["source_inputs"]
        assert (source["artifact_id"], source["sha256"]) == (original["id"], original["sha256"])
        assert session.get(Artifact, candidate_id).parent_artifact_ids == [original["id"]]
        review = session.get(Artifact, candidate_id).metadata_json["image_edit_review"]["status"]

    if verdict == "passed":
        assert review == "accepted"
        assert result["status"] == "succeeded", result["error"]
        assert result["assistant_message"] == "Your edited image is ready."
        [edited] = result["artifacts"]
        assert edited["id"] == candidate_id and edited["sha256"] != original["sha256"]
        download = client.get(edited["download_url"], headers=headers).raise_for_status()
        assert hashlib.sha256(download.content).hexdigest() == edited["sha256"]
        assert access(candidate_id) == (True, 200, 200)
    else:
        assert review == "rejected"
        assert result["status"] == "failed" and result["error"]["type"] == "ImageEditNotVerified"
        assert result["artifacts"] == []
        assert access(candidate_id) == (False, 404, 404)
        inspect = client.get(f"/api/artifacts/{candidate_id}").raise_for_status().json()
        assert inspect["metadata"]["image_edit_review"]["status"] == "rejected"
    assert before_review == (False, 404, 404)


@pytest.mark.parametrize(
    ("capabilities", "outcome", "message", "capability", "missing"),
    [
        (["text"], {"kind": "image"}, "Generate an image", "image.generate", "images"),
        (
            ["text", "audio"],
            {"kind": "audio", "soundtrack": "effects"},
            "Mix rain sounds into my film",
            "audio.effects",
            "video",
        ),
    ],
)
def test_denied_media_intent_cannot_publish_a_worker_run(  # noqa: F811
    model, capabilities, outcome, message, capability, missing
):
    from app.db import control_session_factory
    from app.models import Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=capabilities)
    model["outcomes"] = [{**model["outcomes"][0], **outcome}]
    model["decisions"] = [tool(capability, instruction=message)] * 2
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session, control, identity, Chat(message=message, preferences={"model": "test-model"})
        )
    drain()
    with integration_session(app, grant["token"]) as (session, control, identity):
        result = get_operation(session, control, identity, accepted.id)
        assert result["status"] == "failed"
        assert f"{missing} capability" in result["error"]["message"]
    with control_session_factory()() as session:
        assert session.scalar(select(Run.id).where(Run.capability == capability)) is None


@pytest.mark.parametrize(
    ("artifact_scope", "hidden_at"),
    [(False, None), (True, "submission"), (True, "dispatch"), (True, "queued-plan"), (True, None)],
    ids=[
        "no-artifact-grant",
        "internal-before-submit",
        "internal-before-dispatch",
        "internal-after-plan-queued",
        "eligible-library-file",
    ],
)
def test_mcp_follow_up_applies_library_grants_to_browser_attachment_history(model, artifact_scope, hidden_at):
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Artifact, Run
    from test_images import png

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grants = ["text", "images", *(["artifacts"] if artifact_scope else [])]
    token = issue(client, profile="custom", capabilities=grants)["token"]
    model["outcomes"] = [{"kind": "text", "description": "A text response"}]
    model["decisions"] = [tool("chat.reply", instruction="Reply to the user")]
    with integration_session(app, token, write=True) as (session, control, identity):
        initial = enqueue_chat(
            session, control, identity, Chat(message="Hello", preferences={"model": "test-model"})
        )
        conversation_id = initial.conversation_id
    drain()

    uploaded = (
        client.post("/api/images/uploads", files={"file": ("fixture-photo.png", png(), "image/png")})
        .raise_for_status()
        .json()
    )
    source_id = uploaded["id"]
    model["decisions"] = [tool("chat.reply", instruction="Acknowledge the attachment")]
    owner_turn = (
        client.post(
            f"/api/chat/conversations/{conversation_id}/messages",
            json={
                "content": "I attached a photo.",
                "execution_mode": "assistant",
                "image_artifact_ids": [source_id],
            },
        )
        .raise_for_status()
        .json()
    )
    drain()

    def mark_internal():
        with control_session_factory()() as session:
            source = session.get(Artifact, source_id)
            source.metadata_json = {**source.metadata_json, "internal_media": True}
            session.commit()

    with control_session_factory()() as session:
        original = session.get(Run, owner_turn["id"])
        assert [entry["snapshot"]["id"] for entry in original.parameters["controller_inputs"]] == [source_id]
    if hidden_at == "submission":
        mark_internal()

    model["decisions"] = [tool("chat.reply", instruction="Acknowledge the follow-up")]
    with integration_session(app, token, write=True) as (session, control, identity):
        follow_up = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Continue our conversation.", conversation_id=UUID(conversation_id)),
        )
        run_id = follow_up.run_id
    if hidden_at == "dispatch":
        mark_internal()
    if hidden_at == "queued-plan":
        with control_session_factory()() as session:
            assert tick(session, "MCP history scope fixture") == run_id
            root = session.get(Run, run_id)
            planner = session.get(Run, root.metadata_json["decision_run_id"])
            assert planner.parameters["decision_context"]["inputs_and_results"]
        mark_internal()
    drain()

    expected = [source_id] if artifact_scope and hidden_at != "submission" else []
    with control_session_factory()() as session:
        root = session.get(Run, run_id)
        assert root.status == "succeeded", root.error_message
        assert [entry["snapshot"]["id"] for entry in root.parameters["controller_inputs"]] == expected
        assert {"role": "user", "content": "I attached a photo."} in root.parameters["planner_context"]
    planner_input = json.loads(model["intent_calls"][-1]["messages"][1]["content"])
    assert bool(planner_input["available_inputs"]) == (artifact_scope and hidden_at is None)

    history = TOOLS["get_conversation"]
    with integration_session(app, token) as (session, control, identity):
        result, _ = history.handler(
            session, control, identity, history.arguments(conversation_id=conversation_id), None
        )
    browser_note = next(row for row in result["messages"] if row["message"] == "I attached a photo.")
    assert "operation_id" not in browser_note
    if artifact_scope and hidden_at is None:
        assert browser_note["input_artifact_ids"] == [source_id]
    else:
        assert "input_artifact_ids" not in browser_note


@pytest.mark.parametrize(
    ("kind", "grants", "withdraw"),
    [
        ("transcript", ["audio"], None),
        ("transcript", ["artifacts"], None),
        ("transcript", ["audio", "artifacts"], "before-turn"),
        ("transcript", ["audio", "artifacts"], "before-provider"),
        ("transcript", ["audio", "artifacts"], None),
        ("transcript", ["audio", "artifacts"], "legacy-prompt"),
        ("transcript", ["audio"], "summary"),
        ("transcript", ["audio", "artifacts"], "summary"),
        ("transcript", ["audio", "artifacts"], "summary-before-provider"),
        ("transcript", ["audio"], "automatic-summary"),
        ("transcript", ["audio", "artifacts"], "automatic-summary"),
        ("agent", ["agents"], None),
        ("agent", ["artifacts"], None),
        ("agent", ["agents", "artifacts"], "before-turn"),
        ("agent", ["agents", "artifacts"], "before-provider"),
        ("agent", ["agents", "artifacts"], None),
    ],
)
def test_mcp_reply_scopes_prior_browser_results(model, monkeypatch, kind, grants, withdraw):
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Artifact, Run
    from sqlalchemy import select
    from test_agent_result_context import REPORT, completed
    from test_transcription import fake, wav

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text", *grants])["token"]
    model["outcomes"] = [{"kind": "text", "description": "Reply in this conversation"}]
    model["decisions"] = [tool("chat.reply", instruction="Acknowledge the user")]
    with integration_session(app, token, write=True) as (session, control, identity):
        initial = enqueue_chat(
            session, control, identity, Chat(message="Good morning", preferences={"model": "test-model"})
        )
    drain()
    cid = initial.conversation_id
    messages = f"/api/chat/conversations/{cid}/messages"
    if kind == "transcript":
        fake(monkeypatch)
        audio = (
            client.post("/api/audio/transcription/uploads", files={"file": ("line.wav", wav(), "audio/wav")})
            .raise_for_status()
            .json()
        )
        client.post(
            messages,
            json={
                "execution_mode": "work",
                "action": "audio.transcribe",
                "content": "Transcribe this recording",
                "audio_artifact_id": audio["id"],
            },
        ).raise_for_status()
        drain()
        with control_session_factory()() as session:
            source_run = session.scalar(
                select(Run).where(Run.conversation_id == cid, Run.executor_type == "whisper_transcribe")
            )
            assert source_run.status == "succeeded"
            artifact_id = source_run.metadata_json["transcription"]["artifacts"]["txt"]
        private_text = '"text": "Hello"'
        source_key = "transcript_sources"
    else:
        model["proposal"]["tools"] = []
        created = (
            client.post(
                messages,
                json={
                    "execution_mode": "work",
                    "action": "agent.create",
                    "content": "Create a daily observer",
                },
            )
            .raise_for_status()
            .json()
        )
        drain()
        detail = client.get(f"/api/chat/conversations/{cid}").raise_for_status().json()
        agent_message = next(
            message
            for message in detail["messages"]
            if message["role"] == "assistant" and message["run_id"] == created["id"]
        )
        # The shared browser fixture installs a scripted provider for the agent run.
        with monkeypatch.context() as patch:
            _, _, artifact_id = completed(
                (client, cid, agent_message["metadata"]["agent_id"], agent_message), patch
            )
        private_text = REPORT
        source_key = "agent_result_sources"

    def hide_result():
        with control_session_factory()() as session:
            artifact = session.get(Artifact, artifact_id)
            artifact.metadata_json = {**artifact.metadata_json, "internal_data_output": True}
            session.commit()

    if withdraw == "before-turn":
        hide_result()
    summarize_manually = withdraw in {"summary", "summary-before-provider"}
    summarize_automatically = withdraw == "automatic-summary"
    if summarize_manually or summarize_automatically:
        for index in range(6 if summarize_automatically else 4):
            client.post(
                messages,
                json={"execution_mode": "chat", "action": "chat", "content": f"Routine note {index}"},
            ).raise_for_status()
            drain()
    if summarize_manually:
        private_text = "The earlier recording said Hello and the summary retained it."
        model["reply"] = private_text
        summary_url = f"/api/chat/conversations/{cid}/summarize"
        client.post(summary_url).raise_for_status()
        drain()
        summary_prompt = json.loads(model["calls"][-1]["messages"][1]["content"])
        assert any('"text": "Hello"' in item["content"] for item in summary_prompt["messages"])
        model["reply"] = "Here is the follow-up."
        client.post(
            messages, json={"execution_mode": "chat", "action": "chat", "content": "One more routine note"}
        ).raise_for_status()
        drain()
        model["reply"] = private_text
        client.post(summary_url).raise_for_status()
        drain()
        summary_prompt = json.loads(model["calls"][-1]["messages"][1]["content"])
        assert private_text == summary_prompt["previous_summary"]
        assert all('"text": "Hello"' not in item["content"] for item in summary_prompt["messages"])
        model["reply"] = "Here is the follow-up."
    if summarize_automatically:
        client.patch(f"/api/chat/conversations/{cid}/context", json={"auto_summary": True}).raise_for_status()
    model["decisions"] = [tool("chat.reply", instruction="Answer the follow-up")]
    with integration_session(app, token, write=True) as (session, control, identity):
        follow_up = enqueue_chat(
            session, control, identity, Chat(message="What did it say?", conversation_id=UUID(cid))
        )
    reply_id = None
    for _ in range(12):
        with control_session_factory()() as session:
            reply = session.scalar(
                select(Run).where(
                    Run.conversation_id == cid, Run.executor_type == "chat", Run.status == "queued"
                )
            )
            if reply:
                reply_id = reply.id
                break
            assert tick(session, "MCP prior result fixture") is not None
    assert reply_id
    calls_before = len(model["calls"])
    withdrawn_after_queue = withdraw in {"before-provider", "summary-before-provider"}
    if withdrawn_after_queue:
        hide_result()
        model["decisions"] = [
            {"kind": "clarify", "reason": "The source is unavailable", "response": "Please try again."}
        ]
    if withdraw == "legacy-prompt":
        with control_session_factory()() as session:
            reply = session.get(Run, reply_id)
            parameters = dict(reply.parameters)
            parameters.pop("mcp_scoped_history", None)
            context = [dict(message) for message in parameters["messages"]]
            old_answer = next(message for message in context if message["role"] == "assistant")
            old_answer["content"] += (
                "\nRecorded task results: [{'error': 'Browser diagnostic stays internal'}]"
            )
            reply.parameters = {**parameters, "messages": context}
            session.commit()
    drain()

    with control_session_factory()() as session:
        reply = session.get(Run, reply_id)
        if withdrawn_after_queue:
            assert reply.status == "failed"
            assert "previous result is no longer available" in reply.error_message
            assert all(
                call["messages"][0]["content"].startswith("You operate AI Station")
                for call in model["calls"][calls_before:]
            )
        else:
            assert reply.status == "succeeded", reply.error_message
            calls = model["calls"][calls_before:]
            assert len(calls) == (2 if summarize_automatically else 1)
            prompt = "\n".join(item["content"] for item in calls[0]["messages"])
            expected = len(grants) == 2 and withdraw != "before-turn"
            assert (private_text in prompt) == expected
            assert "Recorded task results:" not in prompt
            assert "Browser diagnostic stays internal" not in prompt
            assert any(
                message["role"] == "user" and message["content"].split("\n\n")[-1] == "What did it say?"
                for message in calls[0]["messages"]
            )
            sources = reply.parameters.get(source_key, [])
            assert [source["artifact_id"] for source in sources if source["available"]] == (
                [artifact_id] if expected and not summarize_manually else []
            )
            if summarize_automatically:
                summary_prompt = json.loads(calls[1]["messages"][1]["content"])
                assert any(private_text in item["content"] for item in summary_prompt["messages"]) == expected
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, follow_up.id)
        assert private_text not in str(result)


@pytest.mark.parametrize("source_kind", ["transcript_sources", "agent_result_sources"])
@pytest.mark.parametrize(
    "stage",
    [
        "missing-grant",
        "before-planner",
        "before-action",
        "before-setup",
        "before-reply",
        "published",
        "published-through-summary",
    ],
)
def test_mcp_keeps_saved_source_scope_in_later_prompts(model, tmp_path, source_kind, stage):
    from app.artifacts import register_file
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Artifact, Conversation, Message, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    scope = "audio" if source_kind == "transcript_sources" else "agents"
    grants = ["text", "artifacts", *([] if stage == "missing-grant" else [scope])]
    token = issue(client, profile="custom", capabilities=grants)["token"]
    quote = "The synthetic survey reported thirty-seven trees."
    note = "Keep this ordinary text in the later prompt."
    path = tmp_path / "prior-result.txt"
    path.write_text(quote)
    model["outcomes"] = [{"kind": "text", "description": "Respond to the follow-up"}]
    model["decisions"] = [tool("chat.reply", instruction="Answer with the available context")]
    model["reply"] = quote if stage.startswith("published") else "I can answer using the available context."

    with integration_session(app, token, write=True) as (session, control, identity):
        conversation = Conversation(
            title="Fixture source history", model="test-model", mcp_integration_id=identity.id
        )
        session.add(conversation)
        source = register_file(
            session,
            source=path,
            artifact_type="text",
            mime_type="text/plain",
            original_filename=path.name,
            run_id=None,
        )
        session.flush()
        source_id = source.id
        reference = {"available": True, "artifact_id": source.id, "sha256": source.sha256}
        if source_kind == "agent_result_sources":
            reference["artifacts"] = [{"id": source.id, "sha256": source.sha256}]
        session.add_all(
            [
                Message(conversation_id=conversation.id, role="user", content=note),
                Message(
                    conversation_id=conversation.id,
                    role="assistant",
                    content=quote,
                    metadata_json={source_kind: [reference]},
                ),
            ]
        )
        session.flush()
        conversation_id = conversation.id
        if stage == "published-through-summary":
            session.add_all(
                Message(
                    conversation_id=conversation_id,
                    role="user" if index % 2 == 0 else "assistant",
                    content=f"Routine fixture history message {index}.",
                )
                for index in range(8)
            )

    if stage == "published-through-summary":
        client.post(f"/api/chat/conversations/{conversation_id}/summarize").raise_for_status()
        drain()
        assert quote in str(model["calls"][-1]["messages"])
        model["calls"].clear()
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session, control, identity, Chat(message="Continue.", conversation_id=UUID(conversation_id))
        )

    def withdraw():
        with control_session_factory()() as session:
            artifact = session.get(Artifact, source_id)
            artifact.metadata_json = {**artifact.metadata_json, "internal_data_output": True}
            session.commit()

    if stage.startswith("before-"):
        queued_type = {
            "before-reply": "chat",
            "before-setup": "assistant_tool_setup",
        }.get(stage, "assistant_decision")
        stage_status = "succeeded" if stage == "before-action" else "queued"
        for _ in range(12):
            with control_session_factory()() as session:
                if session.scalar(
                    select(Run.id).where(Run.executor_type == queued_type, Run.status == stage_status)
                ):
                    break
                assert tick(session, "MCP scoped saved reply fixture") is not None
        else:
            pytest.fail(f"The {queued_type} fixture did not reach the queue")
        calls_before_withdrawal = len(model["calls"]) + len(model["intent_calls"])
        if stage != "before-planner":
            assert calls_before_withdrawal
        withdraw()
    drain()

    prompts = [*model["calls"], *model["intent_calls"]]
    if stage == "missing-grant":
        assert prompts and any(note in str(call["messages"]) for call in prompts)
        assert all(quote not in str(call["messages"]) for call in prompts)
    elif stage.startswith("before-"):
        assert len(prompts) == calls_before_withdrawal
        if stage in {"before-action", "before-setup"}:
            forbidden_run = "assistant_tool_setup" if stage == "before-action" else "chat"
            with control_session_factory()() as session:
                assert session.scalar(select(Run.id).where(Run.executor_type == forbidden_run)) is None
        with integration_session(app, token) as (session, control, identity):
            result = get_operation(session, control, identity, accepted.id)
            assert result["terminal"] and result["status"] == "failed"
            assert "Submit the follow-up again" in result["error"]["message"]
    else:
        assert any(quote in str(call["messages"]) for call in prompts)
        with integration_session(app, token) as (session, control, identity):
            result = get_operation(session, control, identity, accepted.id)
            assert result["status"] == "succeeded" and result["assistant_message"] == quote
        withdraw()
        with integration_session(app, token) as (session, control, identity):
            result = get_operation(session, control, identity, accepted.id)
            assert result["status"] == "succeeded" and result["assistant_message"] is None


@pytest.mark.parametrize(
    "scenario", ["text-only", "authorized-read", "trashed", "summary", "automatic", "queued"]
)
def test_mcp_reply_keeps_browser_attachment_bodies_in_the_library(model, scenario):
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Message, Run
    from sqlalchemy import select

    document = "The vineyard fixture inventory is 512 bottles."
    note = "Here is the vineyard inventory."
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grants = ["text", "documents", "artifacts"] if scenario in {"authorized-read", "trashed"} else ["text"]
    token = issue(client, profile="custom", capabilities=grants)["token"]
    model["outcomes"] = [{"kind": "text", "description": "Answer the user"}]
    model["decisions"] = [tool("chat.reply", instruction="Reply")]
    with integration_session(app, token, write=True) as (session, control, identity):
        initial = enqueue_chat(
            session, control, identity, Chat(message="Good morning", preferences={"model": "test-model"})
        )
    drain()
    cid = initial.conversation_id
    path = f"/api/chat/conversations/{cid}"
    attached = (
        client.post(
            path + "/messages",
            json={
                "execution_mode": "chat",
                "action": "chat",
                "content": note,
                "attachments": [{"kind": "text", "name": "inventory.txt", "content": document}],
            },
        )
        .raise_for_status()
        .json()
    )
    drain()
    assert document in str(model["calls"][-1]["messages"])
    with control_session_factory()() as session:
        source = session.scalar(
            select(Message).where(Message.run_id == attached["id"], Message.role == "user")
        )
        rendered = source.content
        artifact_id = source.metadata_json["attachments"][0]["id"]
    assert document in rendered

    if scenario in {"summary", "automatic"}:
        for index in range(6 if scenario == "automatic" else 4):
            client.post(
                path + "/messages",
                json={"execution_mode": "chat", "action": "chat", "content": f"Routine note {index}"},
            ).raise_for_status()
            drain()
        if scenario == "summary":
            model["reply"] = "The browser summary retained: " + document
            client.post(path + "/summarize").raise_for_status()
            drain()
            assert document in str(model["calls"][-1]["messages"])
            model["reply"] = "I answered using the available material."
        else:
            client.patch(path + "/context", json={"auto_summary": True}).raise_for_status()
    if scenario == "trashed":
        artifact_path = f"/api/artifacts/{artifact_id}"
        record = client.get(artifact_path).raise_for_status().json()
        client.request(
            "DELETE", artifact_path, json={"expected_updated_at": record["library_updated_at"]}
        ).raise_for_status()
    model["decisions"] = [
        *([tool("artifact.read", artifacts=["previous:text:1"])] if scenario == "authorized-read" else []),
        tool("chat.reply", instruction="Answer using available context"),
    ]
    calls_before = len(model["calls"])
    with integration_session(app, token, write=True) as (session, control, identity):
        follow_up = enqueue_chat(
            session, control, identity, Chat(message="Continue with the vineyard.", conversation_id=UUID(cid))
        )
    if scenario == "queued":
        for _ in range(12):
            with control_session_factory()() as session:
                reply = session.scalar(
                    select(Run).where(
                        Run.conversation_id == cid, Run.executor_type == "chat", Run.status == "queued"
                    )
                )
                if reply is not None:
                    parameters = dict(reply.parameters)
                    parameters.pop("mcp_plain_history", None)
                    saved = [dict(message) for message in parameters["messages"]]
                    for message in saved:
                        if message["role"] == "user":
                            message["content"] = message["content"].replace(note, rendered)
                    reply.parameters = {**parameters, "messages": saved}
                    session.commit()
                    break
                assert tick(session, "MCP queued attachment fixture") is not None
        else:
            pytest.fail("Expected a queued Chat reply")
    drain()
    chats = [
        call["messages"]
        for call in model["calls"][calls_before:]
        if not call["messages"][0]["content"].startswith("You operate AI Station")
    ]
    assert len(chats) == (2 if scenario == "automatic" else 1)
    if scenario == "authorized-read":
        assert document in str(chats[0][-1]["content"])
        assert document not in str(chats[0][:-1])
    else:
        assert document not in str(chats)
    assert any(note in item["content"] for item in chats[0] if item["role"] == "user")
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, follow_up.id)
        assert result["status"] == "succeeded", result


@pytest.mark.parametrize(
    "withdraw", [None, "before-plan", "queued-plan", "planned", "queued-wrapper", "queued-reply"]
)
@pytest.mark.parametrize("protocol", ["legacy", "react"])
def test_mcp_checks_document_observations_until_the_reply_is_sent(request, protocol, withdraw):
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Run
    from sqlalchemy import select

    document = "The synthetic vineyard uses 128 oak barrels."
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text", "documents", "artifacts"])["token"]
    create = TOOLS["create_document"]
    outcomes = [{"kind": "text", "description": "Answer from the document"}]
    original_question = f"{document} Is that the right file?"
    replacement_question = "Please attach a current copy."
    instruction = (
        f"Answer using this detail: {document}"
        if withdraw in {"queued-wrapper", "queued-reply"}
        else "Answer using the verified source"
    )
    if protocol == "react":
        model = request.getfixturevalue("react_model")
        model["immediate"] = outcomes
        action_key = "actions"
        opening = react_action("artifact_read", artifacts=["input:text:1"])
        answer = react_action("chat_reply", instruction=instruction)
        old_plan = react_action("ask_user", question=original_question)
        replacement = react_action("ask_user", question=replacement_question)
    else:
        model = request.getfixturevalue("model")
        model["outcomes"] = outcomes
        action_key = "decisions"
        opening = tool("artifact.read", artifacts=["input:text:1"])
        answer = tool("chat.reply", instruction=instruction)
        old_plan = {"kind": "clarify", "reason": "Check the document", "response": original_question}
        replacement = {
            "kind": "clarify",
            "reason": "The document is unavailable",
            "response": replacement_question,
        }
    model[action_key] = [opening, old_plan if withdraw == "planned" else answer]
    with integration_session(app, token, write=True) as (session, control, identity):
        saved, _ = create.handler(
            session, control, identity, create.arguments(filename="vineyard.txt", content=document), None
        )
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message="How many barrels does the document describe?",
                preferences={"model": "test-model"},
                input_artifact_ids=[UUID(saved["id"])],
            ),
        )
    queued_id = None
    if withdraw:
        for _ in range(24):
            with control_session_factory()() as session:
                root = session.get(Run, operation.run_id)
                steps = root.metadata_json.get("controller_steps", [])
                if steps:
                    read = session.get(Run, steps[0]["run_id"])
                    assert read.executor_type == "assistant_artifact"
                    if read.status == "succeeded":
                        [observed] = read.metadata_json["controller_tool_result"]["artifacts"]
                        assert observed["text"] == document
                        if withdraw == "before-plan":
                            assert steps[0].get("observation") is None
                            break
                        if withdraw == "queued-plan" and root.metadata_json["controller_phase"] == "decision":
                            queued = session.get(Run, root.metadata_json["decision_run_id"])
                            assert document in str(queued.parameters["decision_context"])
                            break
                        if withdraw == "planned" and root.metadata_json["controller_phase"] == "decision":
                            plan = session.get(Run, root.metadata_json["decision_run_id"])
                            if plan.status == "succeeded":
                                assert document in plan.metadata_json["decision"]["response"]
                                break
                        if withdraw == "queued-wrapper" and len(steps) == 2:
                            queued = session.get(Run, steps[1]["run_id"])
                            assert queued.status == "queued"
                            assert document in str(queued.parameters["controller_reply_context"])
                            queued_id = queued.id
                            break
                        if withdraw == "queued-reply":
                            queued = session.scalar(
                                select(Run).where(
                                    Run.conversation_id == root.conversation_id, Run.executor_type == "chat"
                                )
                            )
                            if queued:
                                assert queued.status == "queued"
                                assert document in str(queued.parameters["messages"])
                                queued_id = queued.id
                                break
                assert tick(session, "MCP document observation fixture") is not None
        else:
            pytest.fail("Expected the document read and next controller stage")
        path = f"/api/artifacts/{saved['id']}"
        record = client.get(path).raise_for_status().json()
        client.request(
            "DELETE", path, json={"expected_updated_at": record["library_updated_at"]}
        ).raise_for_status()
        model[action_key] = [replacement]

    calls_before = len(model["calls"])
    drain()
    sent = model["calls"][calls_before:]
    if withdraw:
        assert sent
        assert all(document not in str(call["messages"]) for call in sent)
        assert all(
            call["messages"][0]["content"].startswith("You operate AI Station")
            or "Action Input" in call["messages"][0]["content"]
            for call in sent
        )
    else:
        assert document in sent[-1]["messages"][-1]["content"]
    if queued_id:
        with control_session_factory()() as session:
            assert session.get(Run, queued_id).status == "failed"
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, operation.id)
        if withdraw:
            assert result["status"] == "waiting_for_clarification", result
            assert result["assistant_message"] == replacement_question
        else:
            assert result["status"] == "succeeded", result


SPORTS_CAR_REQUEST = (
    "Create an image of a futuristic sports car, animate it and add an atmospheric soundtrack."
)


@pytest.fixture
def sports_car_turn(react_model, film_bridge, monkeypatch):
    from app.artifacts import register_file
    from app.config import get_settings
    from app.executors import EXECUTORS
    from app.runs import transition
    from app.state import RunStatus
    from test_images import png

    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")

    class SyntheticPhoto:
        def execute(self, session, run):
            for status in (RunStatus.PREPARING, RunStatus.RUNNING):
                transition(session, run, status, event_type="synthetic")
            source = get_settings().data_dir / f"{run.id}.png"
            source.write_bytes(png())
            register_file(
                session,
                source=source,
                artifact_type="image",
                mime_type="image/png",
                original_filename=source.name,
                run_id=run.id,
                metadata={"width": 64, "height": 48},
            )
            transition(session, run, RunStatus.SUCCEEDED, event_type="synthetic")
            return "done"

    monkeypatch.setitem(EXECUTORS, "photo_pipe", SyntheticPhoto())
    react_model["immediate"] = [
        {"kind": "image", "description": "A futuristic sports car", "reference_mode": "independent"},
        {"kind": "video", "description": "The same car in motion"},
        {"kind": "audio", "description": "Atmospheric sounds mixed into the film", "soundtrack": "effects"},
    ]
    react_model["actions"] = [
        react_action("image_generate", instruction="A futuristic sports car on a rain-soaked street"),
        react_action(
            "video_generate",
            instruction="The same car drives out into the rain",
            images=["step:1:image:1"],
            duration_seconds=5,
        ),
        react_action(
            "audio_effects", instruction="Rain, road ambience and the car engine", video="step:2:video:1"
        ),
        "Thought: The mixed film and the source image are ready.\nAnswer: Your image and film with sound are ready.",
    ]
    return react_model


@pytest.mark.parametrize(
    ("sound_available", "artifact_grant"),
    [(True, True), (False, True), (True, False), (False, False)],
    ids=["with-soundtrack", "without-sound-runtime", "no-library-grant", "partial-without-library-grant"],
)
def test_mcp_turn_carries_the_generated_image_through_video_and_sound(
    sports_car_turn, monkeypatch, sound_available, artifact_grant
):
    from app.db import control_session_factory
    from app.models import Artifact, Run

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    if artifact_grant:
        grant = issue(client)
    else:
        grant = issue(client, profile="custom", capabilities=["text", "images", "video", "audio"])
    if not sound_available:
        fixture_token = "ais_mcp_" + "z" * 43
        monkeypatch.setattr(
            "app.effects.capabilities",
            lambda: {"available": False, "reason": f"Configure the sound effects runtime. {fixture_token}"},
        )
        # An early final answer must not mark the incomplete workflow successful.
        sports_car_turn["actions"].append(sports_car_turn["actions"][-1])
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=SPORTS_CAR_REQUEST,
                preferences={"model": "test-model"},
            ),
        )
    drain()
    with integration_session(app, grant["token"]) as (session, control, identity):
        result = get_operation(session, control, identity, accepted.id, origin="http://127.0.0.1:8765")
    assert result["terminal"] is True
    if not artifact_grant:
        assert result["status"] == ("succeeded" if sound_available else "partially_completed")
        assert result["artifacts"] == [] and "soundtrack_mixes" not in result
        with control_session_factory()() as session:
            steps = session.get(Run, accepted.run_id).metadata_json["controller_steps"]
            assert [step["tool"] for step in steps] == ["image.generate", "video.generate", "audio.effects"]
            assert [step["observation"]["status"] for step in steps] == [
                "succeeded",
                "succeeded",
                "succeeded" if sound_available else "failed",
            ]
        return
    [image] = [item for item in result["artifacts"] if item["type"] == "image"]
    silent, *videos = [item for item in result["artifacts"] if item["type"] == "video"]
    audio = [item for item in result["artifacts"] if item["type"] == "audio"]
    with control_session_factory()() as session:
        root = session.get(Run, accepted.run_id)
        assert root.parameters["controller_protocol"] == "llamaindex-react-v1"
        steps = root.metadata_json["controller_steps"]
        assert [item["tool"] for item in steps] == [
            "image.generate",
            "video.generate",
            "audio.effects",
        ]
        clip_id = session.get(Run, silent["run_id"]).parameters["stage_run_ids"][0]
        assert session.get(Run, clip_id).parameters["parent_artifact_ids"] == [image["id"]]
        if sound_available:
            [mixed], [sound] = videos, audio
            assert session.get(Run, sound["run_id"]).parameters["video_artifact_id"] == silent["id"]
            mix = session.get(Run, mixed["run_id"])
            assert mix.executor_type == "timeline_render" and mix.parent_run_id == sound["run_id"]
            assert set(session.get(Artifact, mixed["id"]).parent_artifact_ids) == {silent["id"], sound["id"]}
    if sound_available:
        assert result["status"] == "succeeded", result["error"]
        assert result["assistant_message"] == "Your image and film with sound are ready."
        assert "failed_steps" not in result and "remaining_outcomes" not in result
        assert result["soundtrack_mixes"] == [
            {
                "video_artifact_id": mixed["id"],
                "run_id": mixed["run_id"],
                "source_video_artifact_id": silent["id"],
                "soundtrack_artifact_id": sound["id"],
            }
        ]
        assert mixed["duration_seconds"] == silent["duration_seconds"]
    else:
        assert result["status"] == "partially_completed", result["error"]
        assert not audio and not videos and "soundtrack_mixes" not in result
        [failed] = result["failed_steps"]
        assert (failed["tool"], failed["run_id"]) == ("audio.effects", steps[-1]["run_id"])
        assert failed["errors"] == [
            {
                "capability": "audio.effects",
                "status": "unavailable",
                "message": "Local film sound needs setup. Open Audio → Sound effects to inspect its engine.",
            }
        ]
        assert fixture_token not in json.dumps(result)
    headers = {"Authorization": f"Bearer {grant['token']}"}
    for artifact in result["artifacts"]:
        downloaded = client.get(artifact["download_url"], headers=headers).raise_for_status()
        assert hashlib.sha256(downloaded.content).hexdigest() == artifact["sha256"]
    if not sound_available:
        for artifact in result["artifacts"]:
            row = client.get(f"/api/artifacts/{artifact['id']}").raise_for_status().json()
            client.request(
                "DELETE",
                f"/api/artifacts/{artifact['id']}",
                json={"expected_updated_at": row["library_updated_at"]},
            ).raise_for_status()
        with integration_session(app, grant["token"]) as (session, control, identity):
            refreshed = get_operation(session, control, identity, accepted.id, origin="http://127.0.0.1:8765")
        assert refreshed["status"] == result["status"] and refreshed["error"] == result["error"]
        assert refreshed["terminal"] and not refreshed["artifacts"]
        assert all(
            client.get(artifact["download_url"], headers=headers).status_code == 404
            for artifact in result["artifacts"]
        )


@pytest.mark.parametrize("hide_before", ["decision", "tool"])
def test_mcp_withdraws_current_result_before_the_next_workflow_stage(sports_car_turn, hide_before):
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Artifact, Run
    from fastapi import HTTPException
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message=SPORTS_CAR_REQUEST, preferences={"model": "test-model"}),
        )

    for _ in range(20):
        with control_session_factory()() as session:
            assert tick(session, "MCP workflow artifact scope fixture") is not None
            root = session.get(Run, operation.run_id)
            steps = root.metadata_json.get("controller_steps", [])
            if not steps or not steps[0].get("artifacts"):
                continue
            if hide_before == "decision" and root.metadata_json.get("controller_phase") == "decision":
                next_run_id = root.metadata_json["decision_run_id"]
            elif hide_before == "tool" and len(steps) == 2:
                assert steps[1]["tool"] == "video.generate"
                next_run_id = steps[1]["run_id"]
            else:
                continue
            assert session.get(Run, next_run_id).status == "queued"
            [output] = steps[0]["artifacts"]
            photo_id = output["snapshot"]["id"]
            break
    else:
        pytest.fail("The controller did not queue the next workflow stage")

    with integration_session(app, token) as (session, control, identity):
        metadata, payload = artifact_payload(session, control, identity, UUID(photo_id), None)
        assert metadata["id"] == photo_id and payload.data.startswith(b"\x89PNG")
    with control_session_factory()() as session:
        photo = session.get(Artifact, photo_id)
        photo.metadata_json = {**photo.metadata_json, "internal_media": True}
        session.commit()

    question = "Could you provide a new reference image for the animation?"
    sports_car_turn["actions"] = [react_action("ask_user", question=question)]
    drain()

    with control_session_factory()() as session:
        queued = session.get(Run, next_run_id)
        if hide_before == "decision":
            assert queued.parameters["decision_context"]["inputs_and_results"] == []
        else:
            assert queued.status == "failed"
        assert session.scalar(select(Run.id).where(Run.executor_type == "wan_video")) is None
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, operation.id)
        assert result["status"] == "waiting_for_clarification", result["error"]
        assert result["assistant_message"] == question and result["artifacts"] == []
        listing = TOOLS["list_artifacts"]
        listed, _ = listing.handler(session, control, identity, listing.arguments(kind="image"), None)
        assert listed["artifacts"] == []
        with pytest.raises(HTTPException) as denied:
            artifact_payload(session, control, identity, UUID(photo_id), None)
        assert denied.value.status_code == 404
    response = browser().get(f"/mcp/artifacts/{photo_id}", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 404


def test_mcp_runs_the_current_react_controller_and_file_publisher(react_model, bridge, monkeypatch):  # noqa: F811
    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import Run
    from app.runner_client import RunnerClient
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client)
    react_model["immediate"] = [
        {"kind": "image", "description": "An image of Warsaw at night", "reference_mode": "independent"}
    ]
    react_model["actions"] = [
        react_action("image_generate", instruction="Warsaw at night", image_model="qwen"),
        "Thought: Summarize the observed result.\nAnswer: Your image is ready.",
    ]
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Create an image of Warsaw at night", preferences={"model": "test-model"}),
        )

    def poll():
        with integration_session(app, grant["token"]) as (session, control, identity):
            return get_operation(session, control, identity, operation.id)

    for _ in range(12):
        with control_session_factory()() as session:
            assert tick(session, "mcp chat status fixture") is not None
            stage_id = session.scalar(select(Run.id).where(Run.executor_type == "photo_pipe"))
            if stage_id:
                assert session.get(Run, stage_id).status == "queued"
                break
    else:
        pytest.fail("The controller did not queue the requested image")
    observations = {"queued": poll()}
    hardware, inspect = RunnerClient.hardware, RunnerClient.inspect_process

    def during_admission(runner):
        observations["preparing"] = poll()
        return hardware(runner)

    def during_execution(runner, run_id, **options):
        if run_id == stage_id and "running" not in observations:
            observations["running"] = poll()
        return inspect(runner, run_id, **options)

    monkeypatch.setattr(RunnerClient, "hardware", during_admission)
    monkeypatch.setattr(RunnerClient, "inspect_process", during_execution)
    for _ in range(12):
        with control_session_factory()() as session:
            advanced = tick(session, "mcp fixture publishes image")
            assert advanced is not None
            if advanced == stage_id:
                assert session.get(Run, stage_id).status == "succeeded"
                break
    else:
        pytest.fail("The image stage did not publish its result")
    handoff = poll()
    assert handoff["status"] == "queued"
    assert handoff["run_status"] == "waiting_for_tool" and not handoff["terminal"]
    assert handoff["next_action"]["tool"] == "get_status"
    drain()
    assert {phase: observed["status"] for phase, observed in observations.items()} == {
        "queued": "queued",
        "preparing": "preparing",
        "running": "running",
    }
    for observed in observations.values():
        assert observed["run_status"] == "waiting_for_tool" and not observed["terminal"]
        assert stage_id in observed["run_ids"] and observed["artifacts"] == []
        assert observed["next_action"]["tool"] == "get_status"
    with control_session_factory()() as session:
        assert session.get(Run, operation.run_id).parameters["controller_protocol"] == "llamaindex-react-v1"
    result = poll()
    assert result["status"] == "succeeded", result["error"]
    assert result["assistant_message"] == "Your image is ready."
    assert result["artifacts"][0]["mime_type"] == "image/png"


def test_mcp_clarification_keeps_question_and_follow_up_in_the_same_conversation(react_model, bridge):  # noqa: F811
    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    from app.mcp_tools import TOOLS

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text", "images", "artifacts"])["token"]
    first = Chat(
        message="Make a cabinet image, but ask me which setting to use first.",
        preferences={"model": "test-model"},
        idempotency_key="cabinet-question",
    )
    question = "Would you prefer a garden or a studio?"
    react_model["immediate"] = [
        {"kind": "image", "description": "A cabinet portrait", "reference_mode": "independent"}
    ]
    react_model["actions"] = [react_action("ask_user", question=question)]
    with integration_session(app, token, write=True) as (session, control, identity):
        original = enqueue_chat(session, control, identity, first)
    drain()
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, original.id)
        assert result["status"] == "waiting_for_clarification" and result["terminal"]
        assert result["assistant_message"] == question and result["artifacts"] == []
        assert result["next_action"] == {"tool": "chat", "conversation_id": original.conversation_id}

    reply = "The garden, please. Make it now."
    react_model["immediate"][0]["description"] = "A cabinet portrait in a garden"
    react_model["actions"] = [
        react_action("image_generate", instruction="A cabinet in a garden", image_model="qwen"),
        "Thought: Summarize.\nAnswer: The garden image is ready.",
    ]
    with integration_session(app, token, write=True) as (session, control, identity):
        assert enqueue_chat(session, control, identity, first).id == original.id
        continuation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message=reply, conversation_id=original.conversation_id, idempotency_key="cabinet-reply"),
        )
    assert continuation.id != original.id and continuation.conversation_id == original.conversation_id
    drain()
    with integration_session(app, token) as (session, control, identity):
        completed = get_operation(session, control, identity, continuation.id)
        assert completed["status"] == "succeeded" and completed["artifacts"][0]["mime_type"] == "image/png"
        history = TOOLS["get_conversation"]
        args = history.arguments(conversation_id=original.conversation_id)
        result, _ = history.handler(session, control, identity, args, None)
        assert [(row["role"], row["message"]) for row in result["messages"]] == [
            ("user", first.message),
            ("assistant", question),
            ("user", reply),
            ("assistant", "The garden image is ready."),
        ]


def test_mcp_research_chat_returns_sources_from_verified_controller_steps(react_model, web):  # noqa: F811
    pytest.importorskip("llama_index.core", reason="Requires the pinned station ReAct dependency")
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["text", "research"])["token"]
    react_model["immediate"] = [{"kind": "text", "description": "Explain the researched subject"}]
    react_model["actions"] = [
        react_action("web_search", query="public reference"),
        react_action("web_read", sources=[URL]),
        react_action("chat_reply", instruction="Answer with the verified reference"),
    ]
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message="Research and explain the subject",
                preferences={"model": "test-model", "web_search": True},
            ),
        )
    drain()
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, operation.id)
    assert result["status"] == "succeeded" and result["assistant_message"]
    assert result["artifacts"] == []
    browser_chat = (
        client.get(f"/api/chat/conversations/{operation.conversation_id}").raise_for_status().json()
    )
    steps = next(
        message["controller_steps"] for message in browser_chat["messages"] if message.get("controller_steps")
    )
    collected = [
        {key: step[key] for key in ("tool", "run_id", "sources")}
        for step in steps
        if step["tool"] in {"web.search", "web.read"}
    ]
    assert [step["sources"][0]["url"] for step in collected] == [URL, URL]
    assert result["research_steps"] == collected
    assert all(step["run_id"] in result["run_ids"] for step in collected)
    assert web == ([URL], ["public reference"])


@pytest.mark.parametrize("surface", ["browser", "mcp"])
@pytest.mark.parametrize(
    "selection",
    [
        "automatic",
        "automatic-with-named-default",
        "delegate-words",
        "delegate-unsupported-width",
        "default-in-scene",
        "default-in-quoted-model-instruction",
        "negated-default",
        "negated-polish-default",
        "negated-model-instruction",
        "explicit-qwen",
        "explicit-default",
        "explicit-unknown",
        "explicit-ambiguous",
        "explicit-quoted-unknown",
        "explicit-polish-default",
        "explicit-polish-ambiguous",
        "explicit-polish-sentence-default",
        "explicit-english-sentence-unknown",
        "configured-unavailable",
    ],
)
def test_planner_default_image_model_uses_the_configured_profile(
    react_model, monkeypatch, surface, selection
):
    from app.artifacts import register_file
    from app.config import get_settings
    from app.db import control_session_factory
    from app.executors import EXECUTORS
    from app.image_models import DefaultsWrite, change_default
    from app.models import Artifact, ModelDefinition, Run
    from app.runs import transition
    from app.state import RunStatus
    from sqlalchemy import select
    from test_images import png

    executions = []

    class SyntheticPhoto:
        def execute(self, session, run):
            executions.append(run.id)
            for status in (RunStatus.PREPARING, RunStatus.RUNNING):
                transition(session, run, status, event_type="synthetic")
            source = get_settings().data_dir / f"{run.id}.png"
            source.write_bytes(png())
            register_file(
                session,
                source=source,
                artifact_type="image",
                mime_type="image/png",
                original_filename="fixture.png",
                run_id=run.id,
            )
            transition(session, run, RunStatus.SUCCEEDED, event_type="synthetic")
            return "done"

    monkeypatch.setitem(EXECUTORS, "photo_pipe", SyntheticPhoto())
    with control_session_factory()() as session:
        configured, checkpoint = registered(session)
        change_default(DefaultsWrite(revision=0, mode="t2i", choice=configured.id), session)
        if selection == "configured-unavailable":
            checkpoint.availability = "missing"
        requested_id = configured.id
        if selection in {
            "automatic-with-named-default",
            "delegate-words",
            "default-in-scene",
            "default-in-quoted-model-instruction",
            "negated-default",
            "negated-polish-default",
            "negated-model-instruction",
            "explicit-default",
            "explicit-ambiguous",
            "explicit-polish-default",
            "explicit-polish-ambiguous",
            "explicit-polish-sentence-default",
        }:
            named = ModelDefinition(
                name="Default",
                category="image",
                file_id=checkpoint.id,
                binding_key="fixture-named-default",
                status="registered",
                metadata_json=configured.metadata_json,
            )
            session.add(named)
            session.flush()
            if selection in {
                "explicit-default",
                "explicit-polish-default",
                "explicit-polish-sentence-default",
            }:
                requested_id = named.id
            if selection in {"explicit-ambiguous", "explicit-polish-ambiguous"}:
                session.add(ModelDefinition(name="Default", category="image", status="unverified"))
        session.commit()

    base = "Generate an image of a glass pavilion at dusk"
    polish = 'Wygeneruj obraz szklanego pawilonu o zmierzchu, używając modelu "Default".'
    prompt = {
        "delegate-words": f"{base} using the default model",
        "delegate-unsupported-width": f"{base} using the default model with 769x1024 and nine steps.",
        "default-in-scene": f'{base} using "Default" as the sign text.',
        "default-in-quoted-model-instruction": f"{base}. The sign reads “Welcome. Use the image model named 'Default'.”",
        "negated-default": f'{base} without using model "Default".',
        "negated-polish-default": 'Wygeneruj obraz szklanego pawilonu o zmierzchu, nie używając modelu "Default".',
        "negated-model-instruction": f'{base}. Do not use the image model named "Default".',
        "explicit-qwen": f"{base} using Qwen Image",
        "explicit-default": f"{base} using model Default",
        "explicit-unknown": f"{base} using model Default",
        "explicit-ambiguous": f"{base} using model Default",
        "explicit-quoted-unknown": f'{base} using "Default"',
        "explicit-polish-default": polish,
        "explicit-polish-ambiguous": polish,
        "explicit-polish-sentence-default": 'Wygeneruj obraz szklanego pawilonu o zmierzchu. Użyj modelu "Default".',
        "explicit-english-sentence-unknown": 'Generate an image of a glass pavilion at dusk. Use the image model named "Default".',
    }.get(selection, base)
    react_model["immediate"] = [
        {
            "kind": "image",
            "description": "A glass pavilion at dusk",
            "reference_mode": "independent",
            "render": {"model": "default", "steps": 9},
        }
    ]
    action = react_action("image_generate", instruction="A glass pavilion at dusk")
    react_model["actions"] = [
        action,
        action if selection == "configured-unavailable" else "Thought: Done.\nAnswer: The image is ready.",
    ]
    with browser() as client:
        if surface == "mcp":
            client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
            client.put(SETTINGS, json={"enabled": True}).raise_for_status()
            token = issue(client)["token"]
            with integration_session(app, token, write=True) as (session, control, identity):
                accepted = enqueue_chat(
                    session, control, identity, Chat(message=prompt, preferences={"model": "test-model"})
                )
                root_id, operation_id = accepted.run_id, accepted.id
        else:
            root_id = submit(client, prompt)["run"]["id"]
        drain()
        if surface == "mcp":
            with integration_session(app, token) as (session, control, identity):
                receipt = get_operation(session, control, identity, operation_id)

    with control_session_factory()() as session:
        root = session.get(Run, root_id)
        photos = list(session.scalars(select(Run).where(Run.executor_type == "photo_pipe")))
        if selection == "configured-unavailable":
            assert photos == executions == []
            decision = session.get(Run, root.metadata_json["decision_run_id"])
            attempts = decision.parameters.get("decision_attempts", [])
            assert len(attempts) == 2, root.error_message
            assert all(
                "Choose an available compatible image_model" in item["validation"] for item in attempts
            )
            return
        if selection == "delegate-unsupported-width":
            assert photos == executions == []
            assert root.status == "failed" and "Image width 769 is unsupported" in root.error_message
            if surface == "mcp":
                assert receipt["status"] == "failed" and receipt["media_models"] == []
            return
        if selection in {
            "explicit-unknown",
            "explicit-ambiguous",
            "explicit-quoted-unknown",
            "explicit-polish-ambiguous",
            "explicit-english-sentence-unknown",
        }:
            assert photos == executions == []
            assert root.status == "failed"
            assert "Image model 'Default'" in root.error_message and "exact" in root.error_message
            if surface == "mcp":
                assert receipt["status"] == "failed" and receipt["media_models"] == []
            return
        assert root.status == "succeeded", root.error_message
        [photo] = photos
        assert executions == [photo.id] and photo.status == "succeeded"
        [artifact] = session.scalars(select(Artifact).where(Artifact.run_id == photo.id))
        assert artifact.sha256 == hashlib.sha256(png()).hexdigest()
        expected_backend = "qwen" if selection == "explicit-qwen" else "krea2"
        assert photo.parameters["backend"] == expected_backend and photo.parameters["steps"] == 9
        binding = photo.parameters.get("image_model")
        if selection == "explicit-qwen":
            assert binding is None
        else:
            assert binding["definition_id"] == requested_id
        if surface == "mcp":
            assert receipt["status"] == "succeeded"
            assert [item["id"] for item in receipt["artifacts"]] == [artifact.id]


@pytest.mark.parametrize("surface", ["browser", "mcp"])
def test_scenario_c_preserves_the_named_image_model_when_the_planner_omits_render(react_model, surface):
    from app.db import control_session_factory
    from app.engine import tick
    from app.image_models import DefaultsWrite, change_default
    from app.mcp_tools import TOOLS
    from app.models import Run
    from sqlalchemy import select

    with control_session_factory()() as session:
        change_default(DefaultsWrite(revision=0, mode="t2i", choice="qwen"), session)
        lustify, _ = registered(session)
        lustify.name = "LUSTIFY v10"
        definition_id = lustify.id
        session.commit()

    prompt = "Generate an image of Warsaw. Use model lustify v10 with 768x1024 resolution and eight steps."
    react_model["immediate"] = [
        {"kind": "image", "description": "A picture of Warsaw", "reference_mode": "independent"}
    ]
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]

    client = browser()
    if surface == "mcp":
        client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
        client.put(SETTINGS, json={"enabled": True}).raise_for_status()
        token = issue(client)["token"]
        with integration_session(app, token, write=True) as (session, control, identity):
            receipt, _ = TOOLS["chat"].handler(
                session, control, identity, Chat(message=prompt, preferences={"model": "test-model"}), None
            )
        operation_id = receipt["operation_id"]
    else:
        submit(client, prompt)

    for _ in range(12):
        with control_session_factory()() as session:
            photos = list(session.scalars(select(Run).where(Run.executor_type == "photo_pipe")))
            if photos:
                assert len(photos) == 1
                [photo] = photos
                assert photo.status == "queued"
                photo_id = photo.id
                observed = {
                    "definition_id": (photo.parameters.get("image_model") or {}).get("definition_id"),
                    "backend": photo.parameters["backend"],
                    "settings": {key: photo.parameters[key] for key in ("width", "height", "steps")},
                }
                # Stop before the scheduler claims the photo Run.
                break
            assert tick(session, "scenario-c-fixture-worker") is not None
    else:
        pytest.fail("The controller did not queue a photo Run")

    settings = {"width": 768, "height": 1024, "steps": 8}
    expected = {"definition_id": definition_id, "backend": "krea2", "settings": settings}
    if surface == "mcp":
        with integration_session(app, token) as (session, control, identity):
            observed["media_models"] = get_operation(session, control, identity, operation_id)["media_models"]
        expected["media_models"] = [
            {
                "run_id": photo_id,
                "capability": "image.generate",
                "model_id": definition_id,
                "model": "LUSTIFY v10",
                "settings": settings,
            }
        ]
    assert observed == expected, f"Queued photo Run {photo_id}: {observed!r}"


@pytest.mark.parametrize("surface", ["browser", "mcp"])
@pytest.mark.parametrize(
    ("prompt", "backend"),
    [
        pytest.param(
            "Generate an image of Warsaw. Use model LUSTIFY v10. "
            "Use image model Qwen Image with 768x1024 resolution and eight steps.",
            None,
            id="conflicting-selections",
        ),
        pytest.param(
            "Generate an image of Warsaw using the default model.",
            "juggernaut",
            id="delegated",
        ),
        pytest.param(
            "Generate an image of Warsaw. A sign reads “Use model LUSTIFY v10.”",
            "qwen",
            id="quoted-scene",
        ),
        pytest.param(
            "Generate an image of Warsaw. Do not use model LUSTIFY v10.",
            "qwen",
            id="negated-selection",
        ),
    ],
)
def test_scenario_c_requires_one_explicit_image_model(react_model, bridge, surface, prompt, backend):
    from app.db import control_session_factory
    from app.image_models import DefaultsWrite, change_default
    from app.mcp_tools import TOOLS
    from app.models import Run
    from sqlalchemy import select

    with control_session_factory()() as session:
        # A distinct configured default lets the delegation control distinguish it from the planner choice.
        change_default(DefaultsWrite(revision=0, mode="t2i", choice="juggernaut"), session)
        lustify, _ = registered(session)
        lustify.name = "LUSTIFY v10"
        session.commit()

    settings = {"width": 768, "height": 1024, "steps": 8}
    react_model["immediate"] = [
        {
            "kind": "image",
            "description": "A picture of Warsaw",
            "reference_mode": "independent",
            "render": {"model": "qwen", **settings},
        }
    ]
    react_model["actions"] = [
        react_action("image_generate", instruction="Warsaw at night"),
        "Thought: Done.\nAnswer: The image is ready.",
    ]

    with browser() as client:
        if surface == "mcp":
            client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
            client.put(SETTINGS, json={"enabled": True}).raise_for_status()
            token = issue(client)["token"]
            with integration_session(app, token, write=True) as (session, control, identity):
                accepted, _ = TOOLS["chat"].handler(
                    session,
                    control,
                    identity,
                    Chat(message=prompt, preferences={"model": "test-model"}),
                    None,
                )
        else:
            accepted = submit(client, prompt)
        drain()
        if surface == "mcp":
            with integration_session(app, token) as (session, control, identity):
                receipt = get_operation(session, control, identity, accepted["operation_id"])
            assert receipt["terminal"]
        else:
            receipt = client.get(f"/api/runs/{accepted['run']['id']}").raise_for_status().json()
            assert receipt["status"] in {"succeeded", "failed"}

        with control_session_factory()() as session:
            photos = [
                {
                    "id": run.id,
                    "status": run.status,
                    "backend": run.parameters["backend"],
                    "settings": {key: run.parameters[key] for key in settings},
                }
                for run in session.scalars(select(Run).where(Run.executor_type == "photo_pipe"))
            ]

        if backend is not None:
            assert receipt["status"] == "succeeded", receipt
            [photo] = photos
            assert photo["status"] == "succeeded" and photo["backend"] == backend
            assert photo["settings"] == settings
            return

        assert not photos, f"Conflicting selections queued photo Runs: {photos!r}"
        if surface == "mcp":
            assert receipt["status"] in {"failed", "waiting_for_clarification"}
            assert receipt["media_models"] == [] and receipt["artifacts"] == []
            instruction = (receipt["error"] or {}).get("message") or receipt["assistant_message"] or ""
        else:
            conversation = (
                client.get(f"/api/chat/conversations/{accepted['conversation_id']}").raise_for_status().json()
            )
            instruction = receipt["error_message"] or next(
                (row["content"] for row in reversed(conversation["messages"]) if row["role"] == "assistant"),
                "",
            )
        assert re.search(r"\b(?:choose|select|which)\b", instruction, re.IGNORECASE), instruction
        assert re.search(r"\binstalled (?:image )?model\b", instruction, re.IGNORECASE), instruction
        assert re.search(r"\b(?:name|id)\b", instruction, re.IGNORECASE), instruction


@pytest.mark.parametrize("surface", ["browser", "mcp"])
@pytest.mark.parametrize("reference", ["id", "name"], ids=["exact-id", "repeated-name"])
def test_scenario_c_accepts_repeated_references_to_the_same_image_model(react_model, surface, reference):
    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Run
    from sqlalchemy import select

    name = "LUSTIFY v10"
    with control_session_factory()() as session:
        lustify, _ = registered(session)
        lustify.name = name
        definition_id = lustify.id
        session.commit()

    second_reference = definition_id if reference == "id" else name
    prompt = (
        f"Generate an image of Warsaw. Use model {name}. "
        f"Use image model {second_reference} with 768x1024 resolution and eight steps."
    )
    settings = {"width": 768, "height": 1024, "steps": 8}
    react_model["immediate"] = [
        {
            "kind": "image",
            "description": "A picture of Warsaw",
            "reference_mode": "independent",
            "render": {"model": "qwen", **settings},
        }
    ]
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]

    with browser() as client:
        if surface == "mcp":
            client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
            client.put(SETTINGS, json={"enabled": True}).raise_for_status()
            token = issue(client)["token"]
            with integration_session(app, token, write=True) as (session, control, identity):
                accepted, _ = TOOLS["chat"].handler(
                    session,
                    control,
                    identity,
                    Chat(message=prompt, preferences={"model": "test-model"}),
                    None,
                )
        else:
            accepted = submit(client, prompt)

        for _ in range(12):
            with control_session_factory()() as session:
                photos = list(session.scalars(select(Run).where(Run.executor_type == "photo_pipe")))
                # Stop before the scheduler claims any photo Run.
                if photos or tick(session, "scenario-c-identity-fixture-worker") is None:
                    break
        else:
            pytest.fail("The controller did not settle or queue a photo Run")

        error = None
        if not photos:
            if surface == "mcp":
                with integration_session(app, token) as (session, control, identity):
                    error = get_operation(session, control, identity, accepted["operation_id"])["error"]
            else:
                result = client.get(f"/api/runs/{accepted['run']['id']}").raise_for_status().json()
                error = result["error_message"]

        assert len(photos) == 1, (
            f"Expected one photo Run for definition {definition_id}. Controller error: {error}"
        )
        [photo] = photos
        assert photo.status == "queued"
        assert (photo.parameters.get("image_model") or {}).get("definition_id") == definition_id
        assert {key: photo.parameters[key] for key in settings} == settings


@pytest.mark.parametrize(
    ("available", "width", "height", "steps", "step_words", "crowded", "planner"),
    [
        (True, 768, 1024, 8, "eight", False, "exact"),
        (True, 800, 1088, 11, "eleven", False, "exact"),
        (False, 768, 1024, 8, "eight", False, "exact"),
        (True, 768, 1024, 8, "eight", True, "exact"),
        (True, 768, 1024, 8, "eight", False, "omitted"),
        (True, 768, 1024, 8, "eight", False, "substituted"),
        (False, 768, 1024, 8, "eight", False, "omitted"),
        (True, 769, 1024, 8, "eight", False, "substituted"),
        (True, 768, 1024, 21, "twenty-one", False, "substituted"),
        (True, 768, 1024, 101, "one hundred and one", False, "substituted"),
    ],
)
def test_mcp_natural_image_request_preserves_named_model_and_render_settings(  # noqa: F811
    react_model, available, width, height, steps, step_words, crowded, planner
):
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import ModelDefinition, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    if available:
        with control_session_factory()() as session:
            image_model, _ = registered(session)
            image_model.name = "LUSTIFY v10"
            image_model_id = image_model.id
            if crowded:
                session.add_all(
                    [
                        ModelDefinition(
                            name=f"Archived fixture {index:02}", category="image", status="registered"
                        )
                        for index in range(35)
                    ]
                )
            session.commit()
    outcome = {"kind": "image", "description": "A picture of Warsaw", "reference_mode": "independent"}
    if planner == "exact":
        outcome["render"] = {"model": "LUSTIFY v10", "width": width, "height": height, "steps": steps}
    elif planner == "substituted":
        outcome["render"] = {"model": "qwen", "width": 832, "height": 1024, "steps": 10}
    react_model["immediate"] = [outcome]
    expected_error = f"Image width {width} is unsupported" if width % 32 else None
    if not available:
        expected_error = "installed model"
    elif steps > 100:
        expected_error = f"Image steps {steps} is unsupported. Krea supports at most 100 steps"
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]
    with integration_session(app, token, write=True) as (session, control, identity):
        size = f"{width}×{height}" if planner == "substituted" else f"{width}x{height}"
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=f"Generate an image of Warsaw using lustify v10 with {size} resolution and {step_words} steps",
                preferences={"model": "test-model"},
            ),
        )
        if crowded:
            root = session.get(Run, accepted.run_id)
            offered = root.parameters["controller_image_catalog"]["models"]
            assert image_model_id in offered and len(offered) <= 32
    for _ in range(12):
        with control_session_factory()() as session:
            photo = session.scalar(select(Run).where(Run.executor_type == "photo_pipe"))
            if photo is not None:
                assert expected_error is None, "A replacement model was queued"
                assert photo.parameters.get("image_model", {}).get("definition_id") == image_model_id
                assert [photo.parameters[key] for key in ("width", "height", "steps")] == [
                    width,
                    height,
                    steps,
                ]
                selection = {
                    "run_id": photo.id,
                    "capability": "image.generate",
                    "model_id": image_model_id,
                    "model": "LUSTIFY v10",
                    "settings": {"width": width, "height": height, "steps": steps},
                }
                with integration_session(app, token) as (scoped, control, identity):
                    status = get_operation(scoped, control, identity, accepted.id)
                assert status["model"] == "test-model"
                assert status["media_models"] == [selection]
                return
            if tick(session, "mcp named image model fixture") is None:
                break
    assert expected_error is not None, "The specified image model was never queued"
    with integration_session(app, token) as (session, control, identity):
        failed = get_operation(session, control, identity, accepted.id)
        assert failed["status"] == "failed"
        assert expected_error in failed["error"]["message"]
        if not available:
            assert "lustify v10" in failed["error"]["message"].lower()
        assert failed["media_models"] == []


@pytest.mark.parametrize(
    "state", ["missing-file", "unverified", "removed", "removed-id", "unavailable-id-display-collision"]
)
def test_mcp_does_not_substitute_an_unavailable_explicit_image_model(react_model, state):  # noqa: F811
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import ModelDefinition, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    with control_session_factory()() as session:
        model, file = registered(session)
        model.name = "Émeraude Studio"
        if state == "missing-file":
            file.availability = "missing"
        elif state.startswith("removed"):
            model.status = "removed"
        else:
            model.status = "unverified"
        reference = model.name.casefold()
        if state == "removed-id":
            reference = model.id
        elif state == "unavailable-id-display-collision":
            reference = model.id.upper()
            session.add(
                ModelDefinition(
                    name=model.id,
                    category="image",
                    file_id=file.id,
                    binding_key="fixture-alternate-definition",
                    status="registered",
                    metadata_json=model.metadata_json,
                )
            )
        session.commit()

    react_model["immediate"] = [
        {
            "kind": "image",
            "description": "A picture of Warsaw",
            "reference_mode": "independent",
            "render": {"model": "qwen", "width": 832, "height": 1024, "steps": 10},
        }
    ]
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=f"Generate an image of Warsaw using {reference}.",
                preferences={"model": "test-model"},
            ),
        )
    for _ in range(10):
        with control_session_factory()() as session:
            assert session.scalar(select(Run.id).where(Run.executor_type == "photo_pipe")) is None, (
                "A replacement image model was queued"
            )
            if tick(session, "mcp unavailable image model fixture") is None:
                break
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, accepted.id)
    assert result["status"] == "failed" and result["terminal"]
    assert reference in result["error"]["message"]
    assert "Choose an installed model by exact name or ID" in result["error"]["message"]
    assert result["media_models"] == []


@pytest.mark.parametrize(
    "selection", ["ambiguous-name", "exact-id", "name-with-removed-duplicate", "crowded-name", "crowded-id"]
)
def test_mcp_natural_image_model_name_checks_unavailable_registry_entries(react_model, selection):  # noqa: F811
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import ModelDefinition, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    with control_session_factory()() as session:
        model, file = registered(session)
        model.name = "Émeraude Straße v10"
        model_id = model.id
        reference = model_id if selection.endswith("-id") else model.name.casefold()
        if selection.startswith("crowded-"):
            session.add_all(
                ModelDefinition(
                    name=model_id if selection == "crowded-id" else "Warsaw",
                    category="image",
                    file_id=file.id,
                    binding_key=f"fixture-alternate-{index}",
                    status="registered",
                    metadata_json=model.metadata_json,
                )
                for index in range(35)
            )
        else:
            session.add(
                ModelDefinition(
                    name=model.name.upper(),
                    category="image",
                    status="removed" if selection == "name-with-removed-duplicate" else "unverified",
                )
            )
        session.commit()

    react_model["immediate"] = [
        {
            "kind": "image",
            "description": "A picture of Warsaw",
            "reference_mode": "independent",
            "render": {"model": "qwen", "width": 832, "height": 1024, "steps": 10},
        }
    ]
    react_model["actions"] = [react_action("image_generate", instruction="Warsaw at night")]
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=f"Generate an image of Warsaw using {reference} with 768x1024 and eight steps.",
                preferences={"model": "test-model"},
            ),
        )
        if selection.startswith("crowded-"):
            offered = session.get(Run, accepted.run_id).parameters["controller_image_catalog"]["models"]
            assert len(offered) == 32 and model_id in offered

    for _ in range(12):
        with control_session_factory()() as session:
            photo = session.scalar(select(Run).where(Run.executor_type == "photo_pipe"))
            if photo is not None:
                assert selection != "ambiguous-name", "An ambiguous name unexpectedly queued a model"
                assert photo.parameters["image_model"]["definition_id"] == model_id
                assert [photo.parameters[field] for field in ("width", "height", "steps")] == [768, 1024, 8]
                return
            if tick(session, "mcp ambiguous image model fixture") is None:
                break

    assert selection == "ambiguous-name", "The selected model was never queued"
    with integration_session(app, token) as (session, control, identity):
        failed = get_operation(session, control, identity, accepted.id)
    assert failed["status"] == "failed" and failed["terminal"]
    assert reference in failed["error"]["message"]
    assert "ambiguous" in failed["error"]["message"] and "exact ID" in failed["error"]["message"]
    assert failed["media_models"] == []


@pytest.mark.parametrize("state", ["missing-file", "removed", "removed-id", "avatar-only"])
def test_mcp_does_not_substitute_an_unavailable_explicit_video_model(react_model, state):  # noqa: F811
    from app.db import control_session_factory
    from app.engine import tick
    from app.models import ModelDefinition, Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    with control_session_factory()() as session:
        model = ModelDefinition(
            name="Émeraude Motion",
            category="video",
            status="removed" if state.startswith("removed") else "registered",
            metadata_json={"avatar": {}} if state == "avatar-only" else {},
        )
        session.add(model)
        session.flush()
        reference = model.id if state == "removed-id" else model.name.casefold()
        session.commit()

    react_model["immediate"] = [{"kind": "video", "description": "A five-second film of Warsaw"}]
    react_model["actions"] = [
        react_action("video_generate", instruction="Warsaw at night", duration_seconds=5)
    ]
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=f"Generate a five-second video of Warsaw using {reference}.",
                preferences={"model": "test-model"},
            ),
        )
    for _ in range(10):
        with control_session_factory()() as session:
            assert (
                session.scalar(select(Run.id).where(Run.executor_type == "assistant_tool_setup")) is None
            ), "A replacement video model was queued"
            if tick(session, "mcp unavailable video model fixture") is None:
                break
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, accepted.id)
    assert result["status"] == "failed" and result["terminal"]
    assert reference in result["error"]["message"]
    assert "Choose an installed model by exact name or ID" in result["error"]["message"]
    assert result["media_models"] == []


@pytest.mark.parametrize(
    ("field", "requested", "replacement", "message"),
    [
        ("width", 769, 768, "Image width 769 is unsupported. Input should be a multiple of 32"),
        (
            "height",
            2080,
            1024,
            "Image height 2080 is unsupported. Input should be less than or equal to 2048",
        ),
        ("steps", 151, 8, "Image steps 151 is unsupported. Input should be less than or equal to 150"),
        ("steps", 101, 8, "Image steps 101 is unsupported. Krea supports at most 100 steps"),
        ("width", 2048, 768, "Image dimensions 2048×1152 are unsupported. Krea output must be at most"),
    ],
)
def test_mcp_rejects_an_unsupported_explicit_image_setting_without_repair(
    react_model, monkeypatch, field, requested, replacement, message
):
    from app.db import control_session_factory
    from app.engine import tick
    from app.local_provider import LocalChatProvider
    from app.models import Run
    from sqlalchemy import select

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    with control_session_factory()() as session:
        image_model, _ = registered(session)
        image_model.name = "LUSTIFY v10"
        session.commit()

    render = {"model": "LUSTIFY v10", "width": 768, "height": 1152, "steps": 8, field: requested}
    react_model["immediate"] = [
        {"kind": "image", "description": "Warsaw at night", "reference_mode": "independent", "render": render}
    ]
    react_model["actions"] = [
        react_action("image_generate", instruction="Warsaw at night"),
        "Thought: No image was produced.\nAnswer: The image request could not be completed.",
        "Thought: No image was produced.\nAnswer: The image request could not be completed.",
    ]
    original_stream = LocalChatProvider.stream
    planning_calls = 0

    async def stream(self, **params):
        nonlocal planning_calls
        is_planning = params["messages"][0]["content"].startswith("Infer the user's requested outcomes")
        if is_planning:
            planning_calls += 1
            if planning_calls > 1:
                render[field] = replacement
        async for chunk in original_stream(self, **params):
            yield chunk

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted = enqueue_chat(
            session,
            control,
            identity,
            Chat(
                message=(
                    f"Generate an image of Warsaw using LUSTIFY v10 with "
                    f"{render['width']}x{render['height']} resolution and {render['steps']} steps"
                ),
                preferences={"model": "test-model"},
            ),
        )
    for _ in range(12):
        with control_session_factory()() as session:
            assert session.scalar(select(Run.id).where(Run.executor_type == "photo_pipe")) is None
            if tick(session, "mcp unsupported image setting fixture") is None:
                break
    with integration_session(app, token) as (session, control, identity):
        failed = get_operation(session, control, identity, accepted.id)
    assert failed["status"] == "failed" and failed["terminal"]
    assert failed["media_models"] == [] and failed["artifacts"] == []
    assert message in failed["error"]["message"]
    assert planning_calls == 1
    assert len(react_model["actions"]) == 3


def test_cancel_during_dispatch_and_runtime_failure_use_the_canonical_cleanup(bridge, monkeypatch):  # noqa: F811
    from app.db import control_session_factory
    from app.engine import tick
    from app.events import list_events
    from app.mcp_results import cancel_operation
    from app.mcp_tools import TOOLS
    from app.models import Task
    from app.resources import active_locks
    from app.runner_client import RunnerClient

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    token = grant["token"]
    generate = TOOLS["generate_image"]

    def submit(prompt):
        with integration_session(app, token, write=True) as (session, control, identity):
            queued, _ = generate.handler(
                session, control, identity, generate.arguments(prompt=prompt), "http://127.0.0.1:8765"
            )
            return queued["operation_id"]

    canceled = submit("Forest")
    original = RunnerClient.start_photo
    stops = []

    def stop_during_dispatch(runner, arguments):
        for _ in range(2):
            with integration_session(app, token, write=True) as (session, control, identity):
                current = cancel_operation(session, control, identity, canceled)
                [run_id] = current["run_ids"]
                task = session.get(Task, current["task_id"])
                event_count = sum(
                    event.event_type == "task.stop_requested" for event in list_events(session, run_id)
                )
                stops.append((current, task.metadata_json["stop_requested_at"], event_count))
        return original(runner, arguments)

    with monkeypatch.context() as patch:
        patch.setattr(RunnerClient, "start_photo", stop_during_dispatch)
        with control_session_factory()() as session:
            tick(session, "mcp-stop-fixture")
            assert not active_locks(session)
    [first_stop, repeated_stop] = stops
    assert first_stop[0]["status"] == "cancel_requested"
    assert (first_stop[2], repeated_stop[2]) == (1, 1)
    assert repeated_stop == first_stop
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, canceled)
        assert result["status"] == "canceled" and result["artifacts"] == []

    failed = submit("fail")
    with control_session_factory()() as session:
        tick(session, "mcp-failure-fixture")
        assert not active_locks(session)
    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, failed)
        assert result["status"] == "failed" and result["error"]["message"]


def test_mcp_video_observes_resource_wait_and_never_dispatches_early(video_bridge, monkeypatch):  # noqa: F811
    from datetime import datetime, timedelta

    from app.db import control_session_factory
    from app.engine import tick
    from app.mcp_tools import TOOLS
    from app.models import Run
    from app.runner_client import RunnerClient

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="custom", capabilities=["video"])["token"]
    video = TOOLS["generate_video"]
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = video.handler(
            session,
            control,
            identity,
            video.arguments(prompt="A forest", duration_seconds=1, width=128, height=128),
            "http://127.0.0.1:8765",
        )
        stage = next(
            run_id for run_id in accepted["run_ids"] if session.get(Run, run_id).executor_type == "wan_video"
        )
        session.get(Run, stage).requested_resources = {"ram_mib": 16384}
    available = 12272
    during_admission = []

    def observe_admission(_):
        with integration_session(app, token) as (session, control, identity):
            operation = get_operation(session, control, identity, accepted["operation_id"])
            during_admission.append((operation["status"], operation["run_status"]))
        return {"gpus": [{"index": 7}], "memory": {"available_mib": available}}

    monkeypatch.setattr(RunnerClient, "hardware", observe_admission)
    with control_session_factory()() as session:
        assert tick(session, "mcp resource fixture") == stage
        deadline = datetime.fromisoformat(session.get(Run, stage).metadata_json["resource_wait_until"])
    with integration_session(app, token) as (session, control, identity):
        waiting = get_operation(session, control, identity, accepted["operation_id"])
        assert waiting["status"] == "waiting_for_resources"
        assert waiting["resource_wait"]["available_mib"] == available
    assert video_bridge == []

    available = 64000
    monkeypatch.setattr("app.runs.utcnow", lambda: deadline + timedelta(microseconds=1))
    with control_session_factory()() as session:
        assert tick(session, "mcp resource fixture") == stage
    drain()
    with integration_session(app, token) as (session, control, identity):
        finished = get_operation(session, control, identity, accepted["operation_id"])
        assert finished["status"] == "succeeded", finished["error"]
        assert finished["resource_wait"] is None
        [job] = finished["media_jobs"]
        assert job["completed_segments"] == job["total_segments"] == 1
        assert finished["artifacts"] == [] and "final_artifact_id" not in job
    assert video_bridge == [stage]
    assert during_admission[:2] == [("preparing", "queued"), ("preparing", "queued")]
