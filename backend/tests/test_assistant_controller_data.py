"""Actual data/Python contracts feed a disabled factory draft in the same turn."""

import json

import pytest
from app.api import app
from app.assistant_controller import decision_context, enqueue
from app.assistant_controller_tools import wrapper_parameters
from app.chat import MessageBody
from app.db import session_factory
from app.local_provider import LocalChatProvider
from app.mcp_turn_policy import ExternalTurn
from app.models import Agent, Artifact, Conversation, Run
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_agent_documents import upload_document
from test_assistant_controller import drain, finish, tool
from test_conversation_data import inspected
from test_conversation_data import start as start_analysis
from test_projects import owned_runner as owned_runner
from test_projects import repository as repository
from test_python_data_agents import data_environment as data_environment


def mcp_analysis_followup(session, conversation_id, *grants):
    return enqueue(
        session,
        session.get(Conversation, conversation_id),
        MessageBody(content="Prepare a recurring draft from the completed analysis"),
        external=ExternalTurn("synthetic-integration", frozenset(grants), (), True),
    )


def completed_analysis(api, environment):
    conversation_id, source = start_analysis(api, environment, mode="work")
    drain()
    with session_factory()() as db:
        runs = list(db.scalars(select(Run).where(Run.task_id == source["task_id"])))
        assert all(run.status == "succeeded" for run in runs), [
            (run.executor_type, run.status, run.error_message) for run in runs
        ]
    return conversation_id, source


@pytest.mark.parametrize("missing_grant", ["artifacts", "documents"])
def test_prior_analysis_requires_both_grants_for_context_and_binding(data_environment, missing_grant):
    with TestClient(app) as api:
        conversation_id, source = completed_analysis(api, data_environment)
        with session_factory()() as db:
            alias = f"analysis:{source['id']}"
            args = {"instruction": "Repeat the verified analysis", "analysis": alias}
            full = {"agents", "artifacts", "documents"}
            allowed = mcp_analysis_followup(db, conversation_id, *full)
            assert decision_context(db, allowed)["analysis_results"][0]["alias"] == alias
            assert wrapper_parameters(db, allowed, "agent.create", args)["controller_data_agent_source"]

            scoped = mcp_analysis_followup(db, conversation_id, *(full - {missing_grant}))
            assert decision_context(db, scoped)["analysis_results"] == []
            with pytest.raises(ValueError, match="verified analysis alias"):
                wrapper_parameters(db, scoped, "agent.create", args)


@pytest.mark.parametrize("withdrawn", ["data_input", "document", "report", "download"])
def test_prior_analysis_sources_must_still_be_library_eligible(data_environment, withdrawn):
    with TestClient(app) as api:
        aid = inspected(api)
        document = upload_document(api)
        conversation_id = api.post(
            "/api/chat/conversations", json={"model": data_environment["model"], "execution_mode": "work"}
        ).json()["id"]
        response = api.post(
            f"/api/chat/conversations/{conversation_id}/messages",
            json={
                "content": "Calculate the total using these inputs",
                "data": {
                    "input_artifact_ids": [aid],
                    "documents": {"artifact_ids": [document["id"]]},
                    "model": data_environment["model"],
                },
            },
        )
        assert response.status_code == 202, response.text
        drain()
        with session_factory()() as db:
            root = mcp_analysis_followup(db, conversation_id, "agents", "artifacts", "documents")
            alias = f"analysis:{response.json()['id']}"
            args = {"instruction": "Repeat the verified analysis", "analysis": alias}
            assert decision_context(db, root)["analysis_results"][0]["alias"] == alias
            bound = wrapper_parameters(db, root, "agent.create", args)["controller_data_agent_source"]
            report, download = bound["result_artifacts"]
            ids = {
                "data_input": aid,
                "document": document["id"],
                "report": report["id"],
                "download": download["id"],
            }
            row = db.get(Artifact, ids[withdrawn])
            # Keep bytes, ownership and original hashes unchanged. The MCP-only
            # Library filter must reject it even if the analysis receipt validates.
            row.metadata_json = {**row.metadata_json, "internal_data_output": True}
            db.commit()
            assert decision_context(db, root)["analysis_results"] == []
            with pytest.raises(ValueError, match="verified analysis alias"):
                wrapper_parameters(db, root, "agent.create", args)


def test_queued_mcp_analysis_catalog_does_not_send_withdrawn_metadata(data_environment, monkeypatch):
    from app.engine import tick

    with TestClient(app) as api:
        conversation_id, source = completed_analysis(api, data_environment)
        with session_factory()() as db:
            root = mcp_analysis_followup(db, conversation_id, "agents", "artifacts", "documents")
            assert tick(db, "queue-analysis-decision")
            queued = db.get(Run, root.metadata_json["decision_run_id"])
            assert queued.parameters["decision_context"]["analysis_results"]
            row = db.get(Artifact, source["parameters"]["data"]["input_artifact_ids"][0])
            row.metadata_json = {**row.metadata_json, "internal_data_output": True}
            db.commit()
            decision_id = queued.id

        prompts = []

        async def stream(self, **params):
            prompts.extend(message["content"] for message in params["messages"])
            yield json.dumps(
                {
                    "kind": "clarify",
                    "reason": "Please select an available analysis",
                    "response": "Which analysis?",
                }
            )

        monkeypatch.setattr(LocalChatProvider, "stream", stream)
        drain()
        assert prompts
        assert all(
            "sales.csv" not in prompt and f"analysis:{source['id']}" not in prompt for prompt in prompts
        )
        with session_factory()() as db:
            assert db.get(Run, decision_id).parameters["decision_context"]["analysis_results"] == []


@pytest.mark.parametrize("withdraw_source", [False, True])
def test_mcp_bound_analysis_rechecks_library_before_publishing(
    data_environment, monkeypatch, withdraw_source
):
    with TestClient(app) as api:
        conversation_id, source = completed_analysis(api, data_environment)
        with session_factory()() as db:
            root = mcp_analysis_followup(db, conversation_id, "agents", "artifacts", "documents")
            identity = root.id
        draft_calls = []

        async def stream(self, **params):
            first = params["messages"][0]["content"]
            if first.startswith("Infer the user's requested outcomes"):
                value = {
                    "reason": "Create a recurring draft",
                    "outcomes": [{"kind": "agent_draft", "description": "Repeat the verified analysis"}],
                }
            elif first.startswith("You operate AI Station"):
                context = json.loads(params["messages"][1]["content"])
                if not context["observations"]:
                    value = tool(
                        "agent.create",
                        instruction="Repeat the verified analysis",
                        analysis=f"analysis:{source['id']}",
                    )
                elif withdraw_source:
                    value = {
                        "kind": "clarify",
                        "reason": "The file is unavailable",
                        "response": "Choose an available analysis.",
                    }
                else:
                    value = finish(1)
            else:
                assert "proposal_schema" in json.dumps(params["messages"])
                draft_calls.append(True)
                if withdraw_source:
                    with session_factory()() as db:
                        report = db.scalar(select(Run).where(Run.executor_type == "agent_draft"))
                        item = db.get(
                            Artifact, report.parameters["data_agent_source"]["result_artifacts"][0]["id"]
                        )
                        item.metadata_json = {**item.metadata_json, "internal_data_output": True}
                        db.commit()
                value = {"name": "Totals watcher"}
            yield json.dumps(value)

        monkeypatch.setattr(LocalChatProvider, "stream", stream)
        drain()
        with session_factory()() as db:
            assert draft_calls == [True], db.get(Run, identity).error_message
            draft = db.scalar(select(Run).where(Run.executor_type == "agent_draft"))
            agent = db.scalar(select(Agent))
            if withdraw_source:
                assert draft.status == "failed" and "available, unchanged sources" in draft.error_message
                assert agent is None
            else:
                assert draft.status == "succeeded", draft.error_message
                assert db.get(Run, identity).status == "succeeded"
                assert agent is not None and not agent.enabled


@pytest.mark.parametrize("react_protocol", [False, True])
def test_data_then_source_bound_agent_chain_preserves_verified_inputs_without_model_generated_ids(
    data_environment, monkeypatch, react_protocol
):
    if react_protocol:
        monkeypatch.setattr("app.assistant_controller.PROTOCOL", "llamaindex-react-v1")
    original = LocalChatProvider.stream

    async def stream(self, **params):
        if params["messages"][0]["content"].startswith("Infer the user's requested outcomes"):
            if react_protocol:
                yield json.dumps(
                    {
                        "reason": "Analyze and prepare an agent",
                        "immediate": [{"kind": "text", "description": "The verified total"}],
                        "automations": [
                            {
                                "goal": "Repeat the verified analysis",
                                "schedule": {"trigger": "interval", "interval_seconds": 300},
                            }
                        ],
                    }
                )
                return
            yield json.dumps(
                {
                    "reason": "Analyze and prepare an agent",
                    "outcomes": [
                        {"kind": "text", "count": 1, "description": "The verified total"},
                        {
                            "kind": "agent_draft",
                            "count": 1,
                            "description": "A disabled agent repeating that analysis",
                        },
                    ],
                }
            )
            return
        if react_protocol and "Action Input" in params["messages"][0]["content"]:
            from test_assistant_react_workflow import action

            state = next(
                json.loads(message["content"].split("\n", 1)[1])
                for message in params["messages"]
                if message["content"].startswith("CURRENT REQUEST AND AVAILABLE STATE:")
            )
            if not state["analysis_results"]:
                yield action("data_analyze", instruction="Calculate the total in the selected file.")
            elif any(item["kind"] == "agent_draft" for item in state["missing_outcomes"]):
                yield action(
                    "agent_create",
                    instruction="Repeat the verified analysis every five minutes",
                    analysis=state["analysis_results"][0]["alias"],
                    interval_seconds=300,
                )
            else:
                yield action("chat_reply", instruction="Explain the total and the disabled recurring draft")
        elif params["messages"][0]["content"].startswith("You operate AI Station"):
            context = json.loads(params["messages"][1]["content"])
            if not context["observations"]:
                value = {
                    **tool("data.analyze", instruction="Calculate the total in the selected file."),
                    "outcomes": [
                        {"kind": "text", "count": 1, "description": "The verified total"},
                        {
                            "kind": "agent_draft",
                            "count": 1,
                            "description": "A disabled agent repeating that analysis",
                        },
                    ],
                }
            elif len(context["observations"]) == 1:
                assert context["analysis_results"]
                value = tool(
                    "agent.create",
                    instruction="Repeat the verified analysis every five minutes",
                    analysis=context["analysis_results"][0]["alias"],
                )
            else:
                value = tool("chat.reply", instruction="Explain the total and the disabled recurring draft")
            value.pop("outcomes", None)  # Intent is independently frozen before tool selection.
            yield json.dumps(value)
        elif "proposal_schema" in json.dumps(params["messages"]):
            yield json.dumps({"name": "Totals watcher", "trigger": "interval", "interval_seconds": 300})
        else:
            async for value in original(self, **params):
                yield value

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as api:
        aid = inspected(api)
        response = api.post(
            "/api/chat/turns",
            json={
                "client_request_id": "6b048313-1e90-4a22-85bd-cb9d7a29468f",
                "selection": {"execution_mode": "assistant", "model": data_environment["model"]},
                "content": "Calculate the total in this file, then prepare an agent to repeat the analysis every five minutes",
                "data": {"input_artifact_ids": [aid], "model": data_environment["model"]},
                "web_search": {"enabled": False},
            },
        )
        assert response.status_code == 202, response.text
        drain()
        with session_factory()() as db:
            root = db.get(Run, response.json()["run"]["id"])
            assert root.status == "succeeded", root.error_message
            assert [step["tool"] for step in root.metadata_json["controller_steps"]] == [
                "data.analyze",
                "agent.create",
                "chat.reply",
            ]
            agent = db.scalar(select(Agent))
            assert agent and not agent.enabled and agent.tools == ["python_data"]
            assert agent.data["input_artifact_ids"] == [aid]
            assert agent.goal == "Calculate the total in the selected file."
            assert data_environment["calls"] == 1


# Preserve regression coverage for queued/history JSON-controller Runs.
pytestmark = pytest.mark.usefixtures("legacy_controller_protocol")
