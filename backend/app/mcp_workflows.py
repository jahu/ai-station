"""Reviewed agent, research and Studio entry points for integration callers."""

import json
from datetime import UTC, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import AwareDatetime, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import and_, or_, select

from app.agent_lifecycle import pause_agent
from app.agent_media_schema import input_artifact_ids as media_input_ids
from app.agent_schema import AgentSettings
from app.agents_api import DraftBody, active_run, get_agent, version
from app.config import get_settings
from app.creative_projects import Definition, create_project_record, get_project, project_dict
from app.db import utcnow
from app.factory import draft_agent
from app.mcp_catalog import Page
from app.mcp_operations import (
    Mutation,
    ToolArguments,
    entity_mutation,
    library_artifact,
    library_artifacts_by_id,
    next_page_offset,
    require,
)
from app.models import Agent, Approval, Run
from app.providers import ProviderError
from app.redact import redact, redact_obj
from app.runs import create_run, create_task
from app.schedule import execution_settings, launch_agent
from app.serialize import iso
from app.studio_production import Produce, create_production

AGENT_TOOL_SCOPES = {
    "web_search": {"research"},
    "search_pages": {"research"},
    "http_fetch": {"research"},
    "browser": {"research"},
    "read_documents": {"documents", "artifacts"},
    "python_data": {"documents"},
    "coding_local": {"coding"},
    "project_memory": {"coding", "text"},
    "memory_search": {"text"},
    "remember_report": {"text"},
    "remember_workflow": {"text"},
}
MEDIA_SCOPES = {
    "image": {"images"},
    "video": {"video"},
    "avatar": {"video", "audio"},
    "music": {"audio"},
    "speech": {"audio"},
    "effects": {"video", "audio"},
}
# The SDK event includes two copies of the page, one of them JSON text.
MAX_AGENT_PAGE_BYTES = 256 * 1024


class Research(Mutation):
    query: str = Field(min_length=1, max_length=500)


class CreateProject(Definition, ToolArguments):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


class StudioWorkflow(Mutation):
    material_id: UUID
    revision_id: UUID
    image_model: str | None = Field(default=None, min_length=1, max_length=100)
    video_model_id: UUID | None = None
    music_model_id: UUID | None = None


class AgentDraft(DraftBody, ToolArguments):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


class AgentDetail(ToolArguments):
    agent_id: UUID


class AgentList(Page):
    model_config = ConfigDict(str_strip_whitespace=False)
    after_name: str | None = Field(default=None, max_length=200)
    after_id: UUID | None = None

    @model_validator(mode="after")
    def validate_cursor(self):
        if self.after_name is not None and self.after_id is None:
            raise ValueError("Supply after_id with after_name from the agent cursor")
        if self.after_id is not None and self.offset:
            raise ValueError("Use the agent cursor or an offset")
        return self


class AgentChange(AgentDetail, Mutation):
    expected_updated_at: AwareDatetime

    def idempotency_fields(self):
        try:
            expected = self.expected_updated_at.astimezone(UTC)
        except OverflowError as exc:
            raise HTTPException(422, "Agent version timestamp is outside the supported range") from exc
        return {"expected_updated_at": expected.isoformat().removesuffix("+00:00") + "Z"}


class AgentEdit(AgentChange):
    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=16_000)


def research_job(session, identity, args):
    require(identity, "research")
    if not get_settings().web_search_url:
        raise HTTPException(409, "Configure AI Station's web search service first")
    task = create_task(session, title="Public web research", prompt=args.query, capability="web.search")
    return create_run(
        session,
        task,
        run_type="tool",
        capability="web.search",
        executor_type="assistant_web",
        execution_target="container",
        permissions=["network_read"],
        retry_class="safe",
        parameters={
            "tool": "web.search",
            "arguments": {"query": args.query},
            "execution_deadline_at": (utcnow() + timedelta(minutes=2)).isoformat(),
        },
    )


def create_creative_project(session, control, identity, args, _origin):
    require(identity, "studio")
    if args.logo_artifact_id:
        require(identity, "artifacts")
    body = Definition.model_validate(args.model_dump(mode="json", exclude={"idempotency_key"}))

    def create():
        if body.logo_artifact_id:
            library_artifact(session, identity, body.logo_artifact_id)
        return create_project_record(session, body).id

    project_id = entity_mutation(
        control,
        identity,
        "create_creative_project",
        args.idempotency_key,
        body.model_dump(mode="json"),
        create,
    )
    project = project_dict(get_project(session, project_id))
    logo_id = project["logo_artifact_id"]
    if logo_id and (
        "artifacts" not in identity.capabilities
        or logo_id not in library_artifacts_by_id(session, identity.owner_id, [logo_id])
    ):
        project["logo_artifact_id"] = None
    return {"project": project}, None


def studio_job(session, identity, args):
    require(identity, "studio", "images", "video", "audio", "artifacts")
    body = Produce(
        client_request_id=uuid4(),
        revision_id=args.revision_id,
        image_model=args.image_model,
        video_model_id=args.video_model_id,
        music_model_id=args.music_model_id,
    )
    try:
        return create_production(session, args.material_id, body)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "Review the selected Studio material and runtime settings") from exc


def _agent(agent):
    return {
        "id": agent.id,
        "name": redact(agent.name),
        "goal": redact(agent.goal),
        "tools": agent.tools,
        "enabled": agent.enabled,
        "trigger": agent.trigger,
        "next_run_at": iso(agent.next_run_at),
        "last_status": agent.last_status,
        "updated_at": iso(agent.updated_at),
    }


def _owned_agent(session, identity, agent_id):
    row = get_agent(session, agent_id)
    if row.owner_id != identity.owner_id:
        raise HTTPException(404, "Agent not found")
    return row


def create_agent(session, control, identity, args, _origin):
    require(identity, "agents")

    def create():
        row = draft_agent(args.instruction, model=args.model, schedule_timezone=args.schedule_timezone)
        row.enabled = False
        session.add(row)
        session.flush()
        return row.id

    payload = args.model_dump(mode="json", exclude={"idempotency_key"})
    agent_id = entity_mutation(control, identity, "create_agent", args.idempotency_key, payload, create)
    return {"agent": _agent(_owned_agent(session, identity, agent_id))}, None


def list_agents(session, _control, identity, args: AgentList, _origin):
    require(identity, "agents")
    statement = select(Agent).where(Agent.owner_id == identity.owner_id, Agent.deleted_at.is_(None))
    if args.after_id is not None:
        anchor_name = args.after_name
        if anchor_name is None:
            # The last agent can serve as an anchor without disclosing its saved name.
            anchor_name = session.scalar(
                select(Agent.name).where(Agent.owner_id == identity.owner_id, Agent.id == str(args.after_id))
            )
            if anchor_name is None:
                raise HTTPException(409, "The agent list changed. Restart listing without a cursor.")
        statement = statement.where(
            or_(
                Agent.name > anchor_name,
                and_(Agent.name == anchor_name, Agent.id > str(args.after_id)),
            )
        )
    rows = list(
        session.scalars(statement.order_by(Agent.name, Agent.id).offset(args.offset).limit(args.limit + 1))
    )
    agents = []
    remaining = MAX_AGENT_PAGE_BYTES
    for row in rows[: args.limit]:
        agent = _agent(row)
        remaining -= len(json.dumps(agent, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if agents and remaining < 0:
            break
        agents.append(agent)
    has_more = len(rows) > len(agents)
    next_after = None
    if has_more:
        last = rows[len(agents) - 1]
        next_after = {"after_id": last.id}
        if last.name == agents[-1]["name"]:
            next_after["after_name"] = last.name
    return {
        "agents": agents,
        "next_offset": next_page_offset(args.offset, len(agents))
        if has_more and args.after_id is None
        else None,
        "next_after": next_after,
    }, None


def get_agent_status(session, _control, identity, args, _origin):
    require(identity, "agents")
    row = _owned_agent(session, identity, args.agent_id)
    return {"agent": _agent(row), "active_run_id": active_run(session, row.id)}, None


def edit_agent(session, control, identity, args, _origin):
    require(identity, "agents")

    def update():
        row = _owned_agent(session, identity, args.agent_id)
        version(row, args.expected_updated_at)
        if row.enabled or active_run(session, row.id):
            raise HTTPException(409, "Pause this agent and finish its active Run before editing the draft")
        row.name, row.goal, row.updated_at = args.name, args.goal, utcnow()
        session.flush()
        return row.id

    agent_id = entity_mutation(
        control,
        identity,
        "update_agent",
        args.idempotency_key,
        args.model_dump(mode="json", exclude={"idempotency_key", "wait_seconds"}),
        update,
        canonical_fields=args.idempotency_fields(),
    )
    return {"agent": _agent(_owned_agent(session, identity, agent_id))}, None


def pause(session, control, identity, args, _origin):
    require(identity, "agents")

    def update():
        row = _owned_agent(session, identity, args.agent_id)
        version(row, args.expected_updated_at)
        if row.enabled:
            pause_agent(session, row)
            session.flush()
        return row.id

    agent_id = entity_mutation(
        control,
        identity,
        "pause_agent",
        args.idempotency_key,
        args.model_dump(mode="json", exclude={"idempotency_key", "wait_seconds"}),
        update,
        canonical_fields=args.idempotency_fields(),
    )
    return {"agent": _agent(_owned_agent(session, identity, agent_id))}, None


def _agent_library_input_ids(definition):
    return {
        str(artifact_id)
        for artifact_id in (
            *(media_input_ids(definition.media) if definition.media else ()),
            *(definition.data.input_artifact_ids if definition.data else ()),
            *(definition.documents.artifact_ids if definition.documents else ()),
        )
    }


def _agent_inputs_available(session, owner_id, identifiers):
    return not identifiers or identifiers.issubset(library_artifacts_by_id(session, owner_id, identifiers))


def _agent_contains_credentials(definition):
    settings = definition.model_dump(mode="json")
    return redact_obj(settings) != settings


def validate_agent_approval_inputs(session, run):
    try:
        definition = AgentSettings.model_validate(run.parameters.get("definition"))
    except ValidationError as exc:
        raise ValueError(
            "The saved agent definition is unavailable. Deny this request and review the agent."
        ) from exc
    if _agent_contains_credentials(definition):
        raise ValueError(
            "Deny this request and remove credentials from the saved agent before starting another Run."
        )
    if not _agent_inputs_available(session, run.owner_id, _agent_library_input_ids(definition)):
        raise ValueError("A saved agent input is unavailable. Restore it in Library or deny this request.")


def validate_agent_publication_inputs(session, run, definition, approval_id):
    approval = session.get(Approval, approval_id)
    if (
        approval is None
        or approval.run_id != run.id
        or approval.owner_id != run.owner_id
        or approval.action != "agent.execute"
        or not approval.payload.get("integration_id")
    ):
        return
    if approval.resolution != "granted":
        raise ValueError("The workflow needs its saved MCP approval.")
    if not _agent_inputs_available(session, run.owner_id, _agent_library_input_ids(definition)):
        raise ValueError("A saved agent input is unavailable in this account's Library.")


def run_agent(session, identity, args):
    require(identity, "agents")
    row = _owned_agent(session, identity, args.agent_id)
    version(row, args.expected_updated_at)
    if (row.notification_policy or {}).get("report_email") or (row.market or {}).get("email"):
        raise HTTPException(403, "Start agents with configured external delivery from the AI Station UI")
    for name in row.tools:
        required = (
            MEDIA_SCOPES.get((row.media or {}).get("kind"))
            if name == "create_media"
            else AGENT_TOOL_SCOPES.get(name)
        )
        if required is None or not identity.capabilities.issuperset(required):
            raise HTTPException(403, "The saved agent requires tools outside this integration's scope")
    try:
        definition = execution_settings(row)
        if _agent_contains_credentials(definition):
            raise HTTPException(409, "Remove credentials from the saved agent definition in AI Station.")
        identifiers = _agent_library_input_ids(definition)
        if identifiers:
            require(identity, "artifacts")
            if not _agent_inputs_available(session, identity.owner_id, identifiers):
                raise HTTPException(404, "A saved agent input is unavailable in this account's Library")
        run_id = launch_agent(
            session, row, triggered_by="user", integration_id=identity.id, definition=definition
        )
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return session.get(Run, run_id)
