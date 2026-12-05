import asyncio

import pytest
from app.api import app
from app.db import control_session_factory
from app.models import Conversation, Message, Run
from sqlalchemy import select
from test_assistant_controller import drain, tool
from test_assistant_controller import model as model
from test_mcp_credentials import PASSWORD, SETTINGS, browser, issue


@pytest.mark.parametrize(
    "scope", ["text-only", "no-documents", "no-artifacts", "allowed", "trashed", "legacy"]
)
@pytest.mark.parametrize("reply_mode", ["chat", "assistant"])
async def test_mcp_browser_inline_reply_history_is_scoped(model, scope, reply_mode):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    capabilities = ["text"]
    if scope not in {"text-only", "no-artifacts"}:
        capabilities.append("artifacts")
    if scope in {"no-artifacts", "allowed", "trashed", "legacy"}:
        capabilities.append("documents")
    grant = issue(client, profile="custom", capabilities=capabilities)
    with control_session_factory()() as session:
        conversation = Conversation(
            model="test-model", execution_mode="chat", mcp_integration_id=grant["credential"]["id"]
        )
        session.add(conversation)
        session.flush()
        query = {"conversation_id": conversation.id}
        session.commit()
    path = f"/api/chat/conversations/{query['conversation_id']}"
    plain = "A plain browser reply fixture."
    raw = "An inline fixture note with content ALMOND-WINDOW."
    quoted = "The synthetic browser reply paraphrases ALMOND-WINDOW."
    followup = "The synthetic browser follow-up paraphrases ALMOND-WINDOW."
    prompt = "What does my browser note say?"

    async def send_browser(question, reply, *, mode="chat", **extra):
        model["reply"] = reply
        if mode == "assistant":
            model["outcomes"] = [{"kind": "text", "description": "A short reply"}]
            model["decisions"] = [{"kind": "clarify", "reason": "Ask for detail", "response": reply}]
        run = (
            client.post(
                path + "/messages",
                json={"content": question, "execution_mode": mode, "web_search": {"enabled": False}, **extra},
            )
            .raise_for_status()
            .json()
        )
        assert run["executor_type"] == ("assistant_controller" if mode == "assistant" else "chat")
        await asyncio.to_thread(drain)
        return run["id"]

    await send_browser("A plain browser question.", plain)
    reply_run_id = await send_browser(
        prompt,
        quoted,
        mode=reply_mode,
        attachments=[
            {"name": "fixture.txt", "content": raw},
            {"name": "second.txt", "content": "More notes."},
        ],
    )
    assert raw in str(model["calls"][-1]["messages"])
    if scope == "legacy":
        with control_session_factory()() as session:
            run = session.get(Run, reply_run_id)
            if reply_mode == "assistant":
                # One surviving input receipt is not a complete source record.
                run.parameters = {
                    **run.parameters,
                    "controller_inputs": run.parameters["controller_inputs"][:1],
                }
            run.parameters = {
                key: value
                for key, value in run.parameters.items()
                if key not in {"inline_attachment_sources", "reply_history_sources_version"}
            }
            message = session.scalar(
                select(Message).where(Message.run_id == run.id, Message.role == "assistant")
            )
            message.metadata_json = {
                key: value
                for key, value in message.metadata_json.items()
                if key != "inline_attachment_sources"
            }
            session.commit()
    await send_browser("Keep discussing my note.", followup)
    assert quoted in str(model["calls"][-1]["messages"])
    browser_history = client.get(path).raise_for_status().json()["messages"]
    browser_replies = {row["content"]: row["id"] for row in browser_history if row["role"] == "assistant"}
    assert set(browser_replies) == {plain, quoted, followup}
    [aid] = [
        row["metadata"]["attachments"][0]["id"]
        for row in browser_history
        if row["metadata"].get("user_text") == prompt
    ]

    def trash_attachment():
        file_path = f"/api/artifacts/{aid}"
        file_record = client.get(file_path).raise_for_status().json()
        client.request(
            "DELETE", file_path, json={"expected_updated_at": file_record["library_updated_at"]}
        ).raise_for_status()

    if scope == "trashed":
        trash_attachment()

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {grant['token']}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=8) as sdk,
    ):
        await sdk.initialize()
        history = await sdk.call_tool("get_conversation", query)
        assert not history.is_error
        entries = {row["id"]: row for row in history.structured_content["messages"]}
        assert entries[browser_replies[plain]]["message"] == plain
        assert raw not in history.model_dump_json()
        for reply in (quoted, followup):
            mid = browser_replies[reply]
            exact = await sdk.call_tool("get_conversation", {**query, "message_id": mid})
            assert not exact.is_error
            [entry] = exact.structured_content["messages"]
            if scope == "allowed":
                assert entries[mid]["message"] == entry["message"] == reply
            else:
                assert entries[mid]["message"] == entry["message"] == ""
                assert entries[mid]["source_unavailable"] and entry["source_unavailable"]

        model["outcomes"] = [{"kind": "text", "description": "A short reply"}]
        model["decisions"] = [tool("chat.reply", instruction="Write a short reply")]
        model["reply"] = "A new MCP reply."
        accepted = await sdk.call_tool("chat", {**query, "message": "Continue with what you can read."})
        assert not accepted.is_error
        slot = len(model["calls"])
        await asyncio.to_thread(drain)
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        status = await sdk.call_tool("get_status", operation)
        assert status.structured_content["assistant_message"] == model["reply"]
        prompts = str(model["calls"][slot:])
        assert plain in prompts and raw not in prompts
        assert (quoted in prompts) == (followup in prompts) == (scope == "allowed")
        if scope == "allowed":
            trash_attachment()
            status = await sdk.call_tool("get_status", operation)
            assert status.structured_content["assistant_message"] is None
            assert status.structured_content["assistant_message_source_unavailable"]
            assert quoted in client.get(path).raise_for_status().text
