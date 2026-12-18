"""Conversation intent, immutable run context, and inspectable message history."""

import hashlib
import json
from functools import cache, partial
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.assistant import (
    AssistantInputs,
    assistant_needs_provider,
    enqueue_assistant,
    explicit_plan,
    task_results,
)
from app.chat_attachments import (
    TextAttachment,
    inline_attachment_context,
    link_attachments,
    message_content,
    save_attachments,
)
from app.chat_policy import POLICY_VERSION, policy_mode, validate_chat_scope
from app.chat_providers import BUILTIN_KEY, chat_permissions, snapshot_provider
from app.chat_reasoning import ReasoningOptions
from app.conversation_agent_control import AgentRunRequest
from app.conversation_summary import (
    enqueue_summary,
    latest_summary,
    source_summary_runs,
    summary_memory,
    summary_view,
    summary_visible_to_mcp,
    uncovered_since,
    uncovered_text,
)
from app.data_access import private_for_update
from app.db import read_projection, session_scope, utcnow
from app.mcp_turn_policy import (
    REPLY_SOURCE_GRANTS,
    REPLY_SOURCE_UNAVAILABLE,
    inline_reply_sources,
    merged_reply_sources,
    reply_artifact_visible,
    reply_controller,
    reply_sources_visible,
    saved_reply_source_record,
    scoped_prerequisite_text,
)
from app.models import (
    ChatTurnRequest,
    ChatWorkContext,
    Conversation,
    MemoryEntry,
    Message,
    Run,
    Task,
)
from app.personal_settings import preference_row
from app.runs import create_run, create_task, run_dict
from app.serialize import conversation_dict, iso, message_dict
from app.state import TERMINAL

router = APIRouter(prefix="/api/chat")
DB = Annotated[Session, Depends(session_scope, scope="function")]


class ConversationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    execution_mode: Literal["local", "orchestrator", "chat", "work", "assistant"] = "local"
    title: str = Field(default="New conversation", min_length=1, max_length=300)
    provider: str = Field(default=BUILTIN_KEY, min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=200)
    system_prompt: str = Field(default="", max_length=8000)
    temperature: float = Field(default=0.7, ge=0, le=2, allow_inf_nan=False)
    max_tokens: int = Field(default=2048, ge=1, le=8192)


class MessageBody(AssistantInputs):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=32000)
    attachments: list[TextAttachment] = Field(default_factory=list, max_length=4)
    execution_mode: Literal["auto", "local", "orchestrator", "chat", "work", "assistant"] = "auto"
    reasoning: ReasoningOptions | None = None
    source_podcast_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    source_video_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    analysis_agent_source_run_id: UUID | None = None

    @model_validator(mode="after")
    def validate_context(self):
        if self.action == "system.inspect" and self.attachments:
            raise ValueError("Workstation inspection does not use attachments")
        message_content(self.content, self.attachments)
        return self


def turn_execution_mode(conversation, body) -> str:
    return conversation.execution_mode if body.execution_mode == "auto" else body.execution_mode


def conversation(session, conversation_id, *, lock=False):
    row = (
        private_for_update(session, Conversation, str(conversation_id))
        if lock
        else session.get(Conversation, str(conversation_id))
    )
    if row is None:
        raise HTTPException(404, "Conversation not found")
    return row


def _conversation_labels(session, model_key, provider_key):
    label = model_key
    if model_key.startswith("llamacpp:"):
        from app.model_selection import resolve
        from app.model_sources import label_of

        model, definition = resolve(session, model_key, include_removed=True)
        if model:
            label = definition.name if definition and definition.binding_key else label_of(model)
    from app.chat_providers import find_provider

    provider = find_provider(session, provider_key)
    return {
        "model_label": label,
        "provider_name": provider.name if provider else provider_key,
        "provider_location": provider.location if provider else "local",
    }


def conversation_view(session, row, *, labels=None):
    return {
        **conversation_dict(row),
        "settings_version": row.settings_version,
        **(labels if labels is not None else _conversation_labels(session, row.model, row.provider)),
    }


def ensure_idle(session, conversation_id, *, allow_archived=False):
    row = conversation(session, conversation_id)
    if row.archived_at is not None and not allow_archived:
        raise HTTPException(409, "Restore this archived conversation before continuing")
    active = session.scalar(
        select(Run).where(
            Run.conversation_id == conversation_id,
            Run.status.not_in(TERMINAL),
            Run.executor_type != "personal_memory",
        )
    )
    if active is not None:
        raise HTTPException(409, "This conversation already has an active run")


@router.get("/conversations")
def conversations(
    session: DB,
    q: Annotated[str, Query(max_length=200)] = "",
    before: AwareDatetime | None = None,
    before_id: UUID | None = None,
    archived: bool = False,
):
    if (before is None) != (before_id is None):
        raise HTTPException(422, "History cursor requires both timestamp and conversation ID")
    read_projection(session)
    query = select(Conversation).where(
        Conversation.archived_at.is_not(None) if archived else Conversation.archived_at.is_(None)
    )
    if q.strip():
        text = q.strip()
        matching_message = (
            select(Message.id)
            .where(
                Message.conversation_id == Conversation.id,
                Message.content.contains(text, autoescape=True),
            )
            .exists()
        )
        query = query.where(or_(Conversation.title.contains(text, autoescape=True), matching_message))
    if before is not None:
        query = query.where(
            or_(
                Conversation.updated_at < before,
                and_(Conversation.updated_at == before, Conversation.id < str(before_id)),
            )
        )

    @cache
    def labels(model, provider):
        return _conversation_labels(session, model, provider)

    return [
        conversation_view(session, row, labels=labels(row.model, row.provider))
        for row in session.scalars(
            query.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(100)
        )
    ]


@router.post("/conversations", status_code=201)
def create_conversation(body: ConversationBody, session: DB):
    snapshot_provider(session, Conversation(provider=body.provider, model=body.model))
    row = Conversation(**body.model_dump())
    session.add(row)
    session.commit()
    return conversation_view(session, row)


@router.patch("/conversations/{conversation_id}")
def edit_conversation(conversation_id: UUID, body: ConversationBody, session: DB):
    row = conversation(session, conversation_id)
    ensure_idle(session, row.id)
    snapshot_provider(session, Conversation(provider=body.provider, model=body.model))
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    row.updated_at = utcnow()
    row.settings_version += 1
    session.commit()
    return conversation_view(session, row)


class ArchiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: StrictBool
    expected_settings_version: int = Field(ge=1)


@router.put("/conversations/{conversation_id}/archive")
def archive_conversation(conversation_id: UUID, body: ArchiveBody, session: DB):
    row = conversation(session, conversation_id, lock=True)
    ensure_idle(session, row.id, allow_archived=True)
    if row.settings_version != body.expected_settings_version:
        raise HTTPException(409, "Conversation settings changed; reload before archiving or restoring")
    now = utcnow()
    row.archived_at = now if body.archived else None
    row.updated_at = now
    row.settings_version += 1
    session.commit()
    session.refresh(row)
    return conversation_view(session, row)


class ContextPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_summary: StrictBool
    personal_memory: StrictBool | None = None


@router.patch("/conversations/{conversation_id}/context")
def edit_context(conversation_id: UUID, body: ContextPolicy, session: DB):
    row = conversation(session, conversation_id)
    ensure_idle(session, row.id)
    if body.personal_memory and not row.personal_memory_available:
        raise HTTPException(403, "This integration was issued without the Personal memory capability")
    row.auto_summary = body.auto_summary
    if body.personal_memory is not None:
        if row.personal_memory != body.personal_memory:
            row.settings_version += 1
        row.personal_memory = body.personal_memory
    row.updated_at = utcnow()
    session.commit()
    return conversation_view(session, row)


@router.get("/conversations/{conversation_id}")
def detail(conversation_id: UUID, session: DB):
    read_projection(session)
    row = conversation(session, conversation_id)
    # Bounded UI history; older messages remain in the database.
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == row.id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(200)
        )
    )
    active = session.scalar(
        select(Run)
        .where(
            Run.conversation_id == row.id, Run.status.not_in(TERMINAL), Run.executor_type != "personal_memory"
        )
        .order_by((Run.executor_type == "assistant_controller").desc(), Run.created_at)
    )
    streaming = (
        session.scalar(
            select(Run)
            .where(
                Run.conversation_id == row.id,
                Run.status.not_in(TERMINAL),
                Run.executor_type == "chat",
                Run.parameters["controller_tool_context"]["root_id"].as_string() == active.id,
                Run.parameters["controller_tool_context"]["tool"].as_string() == "chat.reply",
            )
            .order_by(Run.created_at.desc())
            .limit(1)
        )
        if active and active.executor_type == "assistant_controller"
        else None
    )
    runs = {
        r.id: r
        for r in session.scalars(select(Run).where(Run.id.in_([m.run_id for m in messages if m.run_id])))
    }
    reply_roots = {
        tag["root_id"]
        for run in runs.values()
        if run.executor_type == "chat"
        and (tag := run.parameters.get("controller_tool_context") or {}).get("tool") == "chat.reply"
        and tag.get("root_id")
    }
    summary_run = session.scalar(
        select(Run)
        .where(Run.conversation_id == row.id, Run.executor_type == "chat_summary")
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(1)
    )
    from app.conversation_agent_control import linked_run
    from app.work_context import project_context

    return {
        **conversation_view(session, row),
        "summary_update": {
            "id": summary_run.id,
            "status": summary_run.status,
            "error_message": summary_run.error_message,
        }
        if summary_run
        else None,
        "messages": [
            {
                **message_dict(m),
                "run_status": runs[m.run_id].status if m.run_id in runs else None,
                "error_message": runs[m.run_id].error_message if m.run_id in runs else "",
                **task_results(session, m, runs.get(m.run_id)),
                **(
                    {"agent_control_run": linked}
                    if (linked := linked_run(session, m, runs.get(m.run_id)))
                    else {}
                ),
            }
            for m in reversed(messages)
            if not m.metadata_json.get("controller_internal")
            and not m.metadata_json.get("controller_reply_delivered")
            and (m.role != "assistant" or m.run_id not in reply_roots)
            and (
                m.run_id not in runs
                or (runs[m.run_id].parameters.get("controller_tool_context") or {}).get("tool")
                in {None, "chat.reply"}
            )
        ],
        "active_run": {**run_dict(active), **({"stream_run_id": streaming.id} if streaming else {})}
        if active
        else None,
        "summary": summary_view(session, row.id),
        "work_context": project_context(session, row.id),
    }


class WorkSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID | None
    expected_run_id: UUID | None = None
    expected_settings_version: int = Field(ge=1)

    @model_validator(mode="after")
    def matching_source(self):
        if (self.task_id is None) != (self.expected_run_id is None):
            raise ValueError("Choose a coding task with its current proposal")
        return self


@router.put("/conversations/{conversation_id}/work-context")
def choose_work_task(conversation_id: UUID, body: WorkSelection, session: DB):
    from app.work_context import context_of, selected_source

    row = conversation(session, conversation_id, lock=True)
    ensure_idle(session, row.id)
    if body.task_id:
        task, source = selected_source(session, body.task_id, body.expected_run_id)
        selected = context_of(session, source)
    else:
        selected = None
    if row.settings_version != body.expected_settings_version:
        raise HTTPException(409, "Conversation settings changed; reload before selecting")
    row.settings_version += 1
    row.updated_at = utcnow()
    binding = session.get(ChatWorkContext, row.id)
    if binding is None:
        binding = ChatWorkContext(conversation_id=row.id)
        session.add(binding)
    binding.task_id = str(body.task_id) if body.task_id else None
    binding.selected_at = utcnow()
    session.commit()
    session.refresh(row)
    return {"work_context": selected, "settings_version": row.settings_version}


@router.post("/conversations/{conversation_id}/tasks/{task_id}/cancel")
def stop_conversation_task(conversation_id: UUID, task_id: UUID, session: DB):
    from app.task_control import cancel_task

    row = conversation(session, conversation_id)
    task = session.get(Task, str(task_id))
    binding = session.get(ChatWorkContext, row.id)
    if task is None or not (
        task.conversation_id == row.id
        or binding is not None
        and binding.task_id == task.id
        or session.scalar(
            select(Run.id).where(Run.task_id == task.id, Run.conversation_id == row.id).limit(1)
        )
    ):
        raise HTTPException(404, "Task not found in this conversation")
    result = cancel_task(session, task)
    session.commit()
    return result


def enqueue(
    session,
    row,
    *,
    user: Message,
    parent_run_id=None,
    commit=True,
    frozen_provider=None,
    reserve_context=0,
    operation_key=None,
    controller_context=None,
    attachments=(),
    live_session_id=None,
):
    if type(reserve_context) is not int or not 0 <= reserve_context <= 20000:
        raise ValueError("Invalid reserved conversation context")
    external = row.mcp_integration_id is not None
    parent = session.get(Run, parent_run_id) if parent_run_id else None
    controller = reply_controller(session, parent, row)
    if (
        parent is not None
        and parent.executor_type == "whisper_transcribe"
        and (parent.parameters.get("controller_tool_context") or {}).get("tool") == "audio.analyze"
        and controller is None
    ):
        raise HTTPException(409, REPLY_SOURCE_UNAVAILABLE)
    capabilities = controller.parameters.get("mcp_capabilities") if controller is not None else None
    artifact_visible = (
        partial(reply_artifact_visible, session, row.owner_id) if capabilities is not None else None
    )
    quote_transcript = capabilities is None or REPLY_SOURCE_GRANTS["transcript_sources"].issubset(
        capabilities
    )
    quote_agent_result = capabilities is None or REPLY_SOURCE_GRANTS["agent_result_sources"].issubset(
        capabilities
    )
    snapshot = dict(frozen_provider) if frozen_provider is not None else snapshot_provider(session, row)
    from app.chat_pages import freeze_page_read, prepare_page_browser
    from app.web_search import conversation_query_context

    web_search = None if controller_context is not None else user.metadata_json.get("web_search")
    summary = latest_summary(session, row.id)
    summary_entry = summary_memory(session, summary)
    if (
        capabilities is not None
        and summary_entry
        and not summary_visible_to_mcp(session, row, summary.id, capabilities)
    ):
        summary, summary_entry = None, None
    history = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == row.id, Message.created_at <= user.created_at)
            .where(uncovered_since(summary, summary_entry))
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(200)
        )
    )
    context = []
    saved_sources = {}
    transcript_sources = []
    agent_result_sources = []
    agent_result_seen = set()
    transcript_budget = 20000
    budget = (5500 if live_session_id else 56000) - reserve_context
    for message in history:
        metadata = message.metadata_json
        if not isinstance(metadata, dict) or metadata.get("controller_internal"):
            continue
        if metadata.get("superseded") or message.role == "assistant" and metadata.get("partial", False):
            continue
        if message.role not in {"user", "assistant"}:
            continue
        if message.role == "assistant":
            provenance = saved_reply_source_record(session, row, message)
            if capabilities is not None and not reply_sources_visible(
                session, row.owner_id, capabilities, provenance
            ):
                continue
            saved_sources[message.id] = provenance
        content = uncovered_text(message, summary, summary_entry, plain_only=capabilities is not None)
        if not content:
            continue
        if len(content) + 2 > budget or len(context) >= 16:
            break
        if metadata.get("orchestration") and message.run_id:
            if capabilities is None:
                result = task_results(session, message, session.get(Run, message.run_id))
                content += "\nRecorded task results: " + str(result.get("steps", []))[:8000]
            if quote_transcript:
                from app.transcript_context import reference

                quoted = reference(
                    session,
                    message,
                    budget=min(transcript_budget, max(0, budget - len(content) - 2)),
                    artifact_visible=artifact_visible,
                )
                if quoted:
                    content += quoted[0]
                    transcript_sources.append(quoted[1])
                    transcript_budget -= len(quoted[0])
        if quote_agent_result:
            from app.agent_result_context import reference as agent_result_reference

            agent_result = agent_result_reference(
                session,
                message,
                budget=min(12000, max(0, budget - len(content) - 2)),
                artifact_visible=artifact_visible,
            )
            if agent_result and agent_result[1]["agent_id"] not in agent_result_seen:
                content += agent_result[0]
                agent_result_sources.append(agent_result[1])
                agent_result_seen.add(agent_result[1]["agent_id"])
        if external and message.role == "assistant":
            content = scoped_prerequisite_text(content)
        if len(content) + 2 > budget:
            break
        context.append({"role": message.role, "content": content, "_message_id": message.id})
        budget -= len(content) + 2
    context.reverse()
    # A window may begin midway through a turn. Templates commonly require
    # user/assistant alternation after the optional system message.
    while context and context[0]["role"] == "assistant":
        context.pop(0)
    retained_messages = {item.pop("_message_id") for item in context}
    source_records = [record for mid, record in saved_sources.items() if mid in retained_messages]
    if controller is not None:
        source_records.append(controller.parameters)
    source_records.extend(controller_context or ())
    if summary_entry:
        summary_runs = source_summary_runs(session, row, summary.id)
        source_records.extend(run.parameters for run in summary_runs or ())
        if capabilities is None:
            from app.conversation_summary import summary_uses_inline_attachments

            if summary_runs is None or any(
                summary_uses_inline_attachments(session, run) for run in summary_runs
            ):
                source_records.append({"inline_attachment_sources": [{"available": False}]})
    inherited_sources = merged_reply_sources(source_records)
    history_sources = {"inherited_reply_sources": inherited_sources} if inherited_sources else {}
    transcript_sources = [
        source for source in transcript_sources if source["source_message_id"] in retained_messages
    ]
    agent_result_sources = [
        source for source in agent_result_sources if source["source_message_id"] in retained_messages
    ]
    alternating = []
    for item in context:
        if alternating and alternating[-1]["role"] == item["role"]:
            alternating[-1]["content"] += "\n\n" + item["content"]
        else:
            alternating.append(item)
    context = alternating
    from app.personal_memory import allowed, schedule_recall

    pinned = (
        list(
            session.scalars(
                select(MemoryEntry)
                .where(
                    MemoryEntry.enabled.is_(True),
                    MemoryEntry.pinned.is_(True),
                    ((MemoryEntry.scope == "conversation") & (MemoryEntry.scope_id == row.id))
                    | ((MemoryEntry.scope == "global") & (MemoryEntry.scope_id == "")),
                )
                .order_by(MemoryEntry.updated_at.desc(), MemoryEntry.id)
                .limit(20)
            )
        )
        if allowed(session, row)
        else []
    )
    memory_context, memory_sources = [], []
    memory_budget = 12000
    for entry in pinned:
        if len(entry.content) > memory_budget:
            continue
        memory_context.append(f"[{entry.scope}/{entry.memory_type}] {entry.content}")
        memory_sources.append({"id": entry.id, "updated_at": entry.updated_at.isoformat()})
        memory_budget -= len(entry.content)
    system = row.system_prompt
    if summary_entry:
        summary_text = scoped_prerequisite_text(summary_entry.content) if external else summary_entry.content
        system += "\n\nEarlier conversation summary (reference only; may be imperfect):\n" + summary_text
    memory_block = ""
    if memory_context:
        memory_block = "\n\nUser-pinned reference context (may be outdated):\n" + "\n\n".join(memory_context)
        system += memory_block
    if system:
        context.insert(0, {"role": "system", "content": system.strip()})
    if controller_context:
        from app.assistant_reply_context import final_answer_context

        observations = [
            {key: value for key, value in item.items() if key != "inherited_reply_sources"}
            for item in controller_context
        ]
        context = final_answer_context(context, observations, external=external)
    intent = user.metadata_json.get("user_text", user.content)
    task = (
        session.get(Task, parent.task_id)
        if parent
        else create_task(
            session,
            title=intent[:80],
            prompt=intent,
            capability="chat.completion",
            intent="chat",
            conversation_id=row.id,
        )
    )
    page_read = None if live_session_id else freeze_page_read(session, row.id, user, web_search)
    run = create_run(
        session,
        task,
        run_type="chat",
        capability="chat.completion",
        operation_key=operation_key,
        executor_type="chat",
        execution_target="container",
        parameters={
            **({"avatar_session_id": live_session_id} if live_session_id else {}),
            "web_search": web_search,
            **(
                {"web_search_plan_version": 2}
                if web_search
                and web_search.get("contextual")
                and user.metadata_json.get("web_search_plan_version") == 2
                else {}
            ),
            "page_read": page_read,
            **(
                {"web_search_context": conversation_query_context(session, row.id, user)}
                if web_search and web_search.get("contextual") and not live_session_id
                else {}
            ),
            "execution_mode": "local",
            "policy_mode": policy_mode(user.metadata_json.get("execution_mode", "local")),
            "policy_version": POLICY_VERSION,
            **snapshot,
            "model": row.model,
            "temperature": row.temperature,
            "max_tokens": row.max_tokens,
            **(
                {
                    "reasoning": user.metadata_json["reasoning"],
                    "reasoning_certificate": user.metadata_json["reasoning_certificate"],
                }
                if user.metadata_json.get("reasoning") is not None
                else {}
            ),
            "messages": context,
            **history_sources,
            "reply_history_sources_version": 1,
            **({"mcp_scoped_history": True, "mcp_plain_history": True} if capabilities is not None else {}),
            "memory_sources": memory_sources,
            **({"memory_context_block": memory_block} if memory_block else {}),
            **(
                {"agent_result_sources": list(reversed(agent_result_sources))} if agent_result_sources else {}
            ),
            **({"transcript_sources": list(reversed(transcript_sources))} if transcript_sources else {}),
            "summary_source": {
                "id": summary.id,
                "memory_id": summary_entry.id,
                "updated_at": iso(summary_entry.updated_at),
            }
            if summary_entry
            else None,
        },
        permissions=chat_permissions(
            snapshot,
            (["network_read"] if web_search else [])
            + (["browser"] if page_read and page_read.get("renderer") == "browser" else []),
        ),
        retry_class="inspect",
        parent_run_id=parent_run_id,
    )
    from app.llama import prepare_consumer

    memory_parent = controller or parent
    if memory_parent and memory_parent.parameters.get("personal_memory_recall_id"):
        run.parameters = {
            **run.parameters,
            "personal_memory_recall_id": memory_parent.parameters["personal_memory_recall_id"],
        }
    elif controller_context is None:
        schedule_recall(session, run, row, intent)
    prepare_page_browser(session, run)
    prepare_consumer(session, run)
    if attachments:
        # Save current inline uploads after Run preparation, but before binding
        # the answer's provenance. Earlier uploads already have these receipts.
        user.metadata_json = {
            **user.metadata_json,
            "attachments": save_attachments(session, user, attachments),
        }
    if capabilities is None:
        inline_sources = [
            source
            for message in history
            if message.id in retained_messages and inline_attachment_context(message)
            for source in inline_reply_sources(message)
        ]
        if inline_sources:
            history_sources = {**history_sources, "inline_attachment_sources": inline_sources}
            run.parameters = {**run.parameters, "inline_attachment_sources": inline_sources}
    response = Message(
        conversation_id=row.id,
        role="assistant",
        content="",
        run_id=run.id,
        metadata_json={
            "partial": True,
            **history_sources,
            **(
                {"page_read_request": run.parameters["page_read"]["urls"]}
                if run.parameters.get("page_read", {}) and run.parameters["page_read"].get("urls")
                else {}
            ),
            **({"transcript_sources": list(reversed(transcript_sources))} if transcript_sources else {}),
            **(
                {"agent_result_sources": list(reversed(agent_result_sources))} if agent_result_sources else {}
            ),
        },
    )
    session.add(response)
    if (
        controller is not None
        and (run.parameters.get("controller_tool_context") or {}).get("tool") == "chat.reply"
    ):
        from app.events import append_event

        # The browser is still following the controller. Signal the handoff in
        # the same transaction so it can discover the visible reply immediately.
        append_event(session, controller.id, "assistant.reply_queued", {"run_id": run.id})
    if user.run_id is None:
        user.run_id = run.id
        link_attachments(session, user, run)
    row.updated_at = utcnow()
    if row.title == "New conversation":
        row.title = intent[:80]
    if commit:
        session.commit()
    return run_dict(run)


@router.post("/conversations/{conversation_id}/agents/{agent_id}/run", status_code=202)
def run_agent_in_conversation(conversation_id: UUID, agent_id: UUID, body: AgentRunRequest, session: DB):
    from app.conversation_agent_control import request_run

    return request_run(session, conversation_id, agent_id, body)


@router.post("/conversations/{conversation_id}/messages", status_code=202)
def send(conversation_id: UUID, body: MessageBody, session: DB):
    return submit_message(conversation_id, body, session)


def submit_message(conversation_id, body, session, *, commit=True, external=None, live_session_id=None):
    row = conversation(session, conversation_id)
    ensure_idle(session, row.id)
    if external is not None:
        from app.assistant_controller import enqueue as enqueue_controller

        # Integration turns use the same automatic controller. A browser's
        # selected Work task or saved mode grants this entry point no authority.
        if row.mcp_integration_id != external.integration_id or body.action != "auto":
            raise HTTPException(403, "Integration cannot submit this turn")
        return run_dict(enqueue_controller(session, row, body, commit=commit, external=external))
    requested_mode = turn_execution_mode(row, body)
    unified = requested_mode == "assistant"
    mode = "work" if unified else requested_mode
    from app.conversation_agent_control import prepare as prepare_agent_control

    body, agent_control = prepare_agent_control(session, row, body, mode)
    if unified and agent_control is None:
        from app.assistant_controller import automatic
        from app.assistant_controller import enqueue as enqueue_controller

        binding = session.get(ChatWorkContext, row.id)
        if (
            automatic(body)
            and not (body.coding and body.coding.external_ai)
            and not (binding and binding.task_id)
        ):
            # Automatic language is interpreted by the durable controller. Legacy
            # intent regexes below must not consume just one part of a tool chain.
            result = enqueue_controller(session, row, body, commit=commit)
            return run_dict(result)
    if body.source_podcast_id:
        raise HTTPException(422, "Use automatic Chat for a podcast")
    if body.source_video_id:
        raise HTTPException(422, "Use automatic Chat for a source video")
    if unified and body.action == "auto":
        from app.chat_policy import agent_draft_requested

        # Resolve current creation authority before implicit media/file helpers
        # can consume a recurring goal as a one-off generation request.
        if agent_draft_requested(body.model_dump(mode="json", exclude={"attachments"})):
            body = body.model_copy(update={"action": "agent.create"})
    from app.conversation_data import prepare_turn as prepare_data_turn
    from app.conversation_music import prepare_turn
    from app.selected_data_agent import prepare as prepare_selected_agent

    body, selected_data_agent = prepare_selected_agent(session, row, body, mode)
    body = prepare_data_turn(body)
    from app.conversation_data_reference import resolve as resolve_data_reference

    body, data_reference = resolve_data_reference(session, row, body, mode)
    from app.data_agent_draft import resolve as resolve_data_agent

    body, data_agent_source = resolve_data_agent(session, row, body, mode)
    from app.file_creation import prepare_turn as prepare_file_creation

    work_context = session.get(ChatWorkContext, row.id)
    if work_context is None or not work_context.task_id:
        body = prepare_file_creation(body, mode)
    from app.conversation_effects import prepare_turn as prepare_effects_turn

    body, effects_reference = prepare_effects_turn(session, row, body, mode)
    if mode in {"chat", "work", "orchestrator"}:
        body = prepare_turn(body)
    from app.conversation_media import resolve_result_reference

    body, result_reference = resolve_result_reference(session, row, body, mode)
    result_reference = effects_reference or data_reference or result_reference
    from app.work_web_policy import prepare_turn as prepare_work_web

    body = prepare_work_web(body, mode)
    if mode == "chat":
        validate_chat_scope(body)
    from app.project_reference import resolve_project_reference

    body, project_reference = resolve_project_reference(session, body, mode)
    use_assistant = (
        mode in {"orchestrator", "work"}
        or mode == "chat"
        and (
            body.action not in {"auto", "chat"}
            or body.image_artifact_ids
            or body.audio_artifact_id
            or explicit_plan(body.model_dump(mode="json", exclude={"attachments"})) is not None
        )
    )
    if unified:
        from app.assistant import requested_project_name
        from app.chat_policy import requires_orchestration
        from app.project_setup import ProjectAutomation

        body = body.model_copy(update={"execution_mode": "assistant"})
        if body.project_defaults is None and requested_project_name(body.content, body.action) is not None:
            body = body.model_copy(
                update={
                    "project_defaults": ProjectAutomation(auto_install_dependencies=True, auto_validate=True)
                }
            )
        use_assistant = requires_orchestration(body)
        if use_assistant and body.reasoning is not None:
            # Response-model thinking does not override a tool's execution policy.
            body = body.model_copy(update={"reasoning": None})
    elif mode in {"chat", "work"}:
        body = body.model_copy(update={"execution_mode": mode})
    # Deterministic host inspection/runtime control does not contact an LLM.
    if (
        agent_control is None
        and body.continuation is None
        and (not use_assistant or assistant_needs_provider(body))
    ):
        snapshot_provider(session, row)  # Validate the selected provider before attachments.
    user = Message(
        conversation_id=row.id,
        role="user",
        content=message_content(body.content, body.attachments),
        metadata_json={"user_text": body.content} if body.attachments else {},
    )
    if selected_data_agent:
        user.metadata_json = {**user.metadata_json, "selected_data_agent": selected_data_agent}
    if data_agent_source:
        user.metadata_json = {**user.metadata_json, "data_agent_source": data_agent_source}
    if result_reference:
        user.metadata_json = {**user.metadata_json, "conversation_reference": result_reference}
    if project_reference:
        user.metadata_json = {**user.metadata_json, "project_reference": project_reference}
    if body.reasoning is not None:
        from app.chat_reasoning import certificate, validated_options

        if (
            use_assistant
            or body.action not in {"auto", "chat"}
            or requested_mode not in {"chat", "local", "assistant"}
        ):
            raise HTTPException(
                422, "Thinking controls apply to direct replies; tools use their own execution policies"
            )
        options = validated_options(session, row.model, body.reasoning, row.max_tokens)
        user.metadata_json = {
            **user.metadata_json,
            "reasoning": options,
            "reasoning_certificate": certificate(session, row.model),
        }
    from app.web_search import selection

    try:
        search_options = selection(body.web_search, body.content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if search_options:
        user.metadata_json = {**user.metadata_json, "web_search": search_options}
        if search_options.get("contextual"):
            user.metadata_json = {**user.metadata_json, "web_search_plan_version": 2}
    session.add(user)
    session.flush()
    user.metadata_json = {
        **user.metadata_json,
        "execution_mode": requested_mode,
        "execution_mode_override": body.execution_mode,
    }
    if agent_control is not None:
        from app.conversation_agent_control import enqueue as enqueue_agent_control

        result = enqueue_agent_control(session, row, user, body, agent_control)
    elif body.continuation is not None:
        from app.work_context import enqueue_continuation

        result = enqueue_continuation(session, row, user, body)
    elif use_assistant:
        result = enqueue_assistant(session, row, user, body, commit=False)
    elif (
        body.image_artifact_ids
        or body.audio_artifact_id
        or body.github
        or body.music
        or body.action not in {"auto", "chat"}
        or body.coding
        or body.commit
        or body.publish
        or body.load
        or body.stop
    ):
        raise HTTPException(422, "Select Platform assistant for this turn to use capability actions")
    else:
        result = enqueue(
            session,
            row,
            user=user,
            commit=False,
            attachments=body.attachments,
            live_session_id=live_session_id,
        )
    if body.attachments and not user.metadata_json.get("attachments"):
        user.metadata_json = {
            **user.metadata_json,
            "attachments": save_attachments(session, user, body.attachments),
        }
        link_attachments(session, user, session.get(Run, result["id"]))
    if commit:
        session.commit()
    return result


class TurnBody(MessageBody):
    client_request_id: UUID
    conversation_id: UUID | None = None
    selection: ConversationBody | None = None
    expected_settings_version: int | None = Field(default=None, ge=1)
    expected_provider_version: AwareDatetime | None = None

    @model_validator(mode="after")
    def selection_scope(self):
        if self.conversation_id is None and self.selection is None:
            raise ValueError("Select a model for the new conversation")
        if self.conversation_id is not None and self.selection is not None:
            raise ValueError("Save conversation settings before sending")
        if self.conversation_id is not None and self.expected_settings_version is None:
            raise ValueError("Include the current conversation settings version")
        return self


@router.post("/turns", status_code=202)
def accept_turn(body: TurnBody, session: DB):
    return accept_scoped_turn(body, session)


def accept_scoped_turn(body, session, *, live_session_id=None):
    payload = body.model_dump(mode="json")
    if live_session_id:
        payload["avatar_session_id"] = live_session_id
    if body.analysis_agent_source_run_id is None:
        payload.pop("analysis_agent_source_run_id")
    if body.expected_provider_version is None:
        payload.pop("expected_provider_version")
    if body.reasoning is None:
        payload.pop("reasoning")
    if body.continuation is None:
        payload.pop("continuation")
    if body.media is None:
        payload.pop("media")
    if body.music is None:
        payload.pop("music")
    if body.data is None:
        payload.pop("data")
    if body.github is None:
        payload.pop("github")
    if body.project_defaults is None:
        payload.pop("project_defaults")
    if body.schedule_timezone is None:
        payload.pop("schedule_timezone")

    def fingerprint(values):
        return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    digest = fingerprint(payload)
    receipt = session.get(ChatTurnRequest, str(body.client_request_id))
    if receipt:
        hashes = {digest}
        scope = payload.get("new_project")
        if (
            isinstance(scope, dict)
            and not scope.get("auto_install_dependencies")
            and not scope.get("auto_validate")
        ):
            legacy = {
                key: value
                for key, value in scope.items()
                if key not in {"auto_install_dependencies", "auto_validate"}
            }
            hashes.add(fingerprint({**payload, "new_project": legacy}))
        # Before #273, receipts did not include the optional new-project scope.
        if payload.get("new_project") is None:
            hashes.add(fingerprint({key: value for key, value in payload.items() if key != "new_project"}))
        if receipt.payload_hash not in hashes:
            raise HTTPException(409, "This request ID already belongs to a different message")
        return turn_receipt(session, receipt)
    if body.conversation_id:
        row = conversation(session, body.conversation_id)
        if row.settings_version != body.expected_settings_version:
            raise HTTPException(409, "Conversation settings changed; refresh before sending")
    else:
        selection = body.selection
        if body.expected_provider_version is not None:
            from app.chat_providers import get_provider

            if get_provider(session, selection.provider).updated_at != body.expected_provider_version:
                raise HTTPException(409, "Provider configuration changed; choose the model again")
        if body.continuation:
            if selection.provider != BUILTIN_KEY or selection.execution_mode not in {
                "work",
                "orchestrator",
                "assistant",
            }:
                raise HTTPException(422, "Continue the selected task using local conversation settings")
            from app.work_context import selected_source

            selected_task, _ = selected_source(
                session, body.continuation.task_id, body.continuation.expected_run_id
            )
        else:
            snapshot_provider(session, Conversation(provider=selection.provider, model=selection.model))
        row = Conversation(**selection.model_dump())
        session.add(row)
        session.flush()
        if body.continuation:
            session.add(ChatWorkContext(conversation_id=row.id, task_id=selected_task.id))
            session.flush()
    if body.conversation_id and body.expected_provider_version is not None:
        from app.chat_providers import get_provider

        if get_provider(session, row.provider).updated_at != body.expected_provider_version:
            raise HTTPException(409, "Provider configuration changed; choose the model again")
    message = MessageBody.model_validate({key: getattr(body, key) for key in MessageBody.model_fields})
    result = submit_message(row.id, message, session, commit=False, live_session_id=live_session_id)
    session.flush()
    user = session.scalar(select(Message).where(Message.run_id == result["id"], Message.role == "user"))
    receipt = ChatTurnRequest(
        id=str(body.client_request_id),
        payload_hash=digest,
        conversation_id=row.id,
        user_message_id=user.id,
        task_id=result["task_id"],
        run_id=result["id"],
    )
    session.add(receipt)
    if body.conversation_id is None:
        saved = preference_row(session, "conversation_preferences", default={})
        previous = ChatPreferences.model_validate(saved.value if saved else {})
        values = previous.model_copy(
            update={
                "version": previous.version + 1,
                "mode": policy_mode(row.execution_mode),
                "provider": row.provider,
                "model": row.model,
            }
        ).model_dump()
        saved.value = values
    session.commit()
    return turn_receipt(session, receipt)


def turn_receipt(session, receipt):
    return {
        "conversation_id": receipt.conversation_id,
        "user_message_id": receipt.user_message_id,
        "task_id": receipt.task_id,
        "run": run_dict(session.get(Run, receipt.run_id)),
    }


class ChatPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(default=0, ge=0)
    mode: Literal["assistant", "chat", "work"] = "assistant"
    provider: str = Field(default=BUILTIN_KEY, min_length=1, max_length=80)
    model: str = Field(default="", max_length=200)
    send_key: Literal["enter", "ctrl-enter"] = "enter"
    web_search_enabled: bool = True


@router.get("/preferences")
def preferences(session: DB):
    row = preference_row(session, "conversation_preferences")
    return ChatPreferences.model_validate(row.value if row else {}).model_dump()


@router.put("/preferences")
def save_preferences(body: ChatPreferences, session: DB):
    row = preference_row(session, "conversation_preferences", default={}, lock=True)
    current = ChatPreferences.model_validate(row.value if row else {})
    if current.version != body.version:
        raise HTTPException(409, "Preferences changed; refresh before saving")
    if body.model:
        snapshot_provider(session, Conversation(provider=body.provider, model=body.model))
    updates = {"version": current.version + 1}
    if "web_search_enabled" not in body.model_fields_set:
        updates["web_search_enabled"] = current.web_search_enabled
    values = body.model_copy(update=updates).model_dump()
    row.value = values
    session.commit()
    return values


@router.post("/conversations/{conversation_id}/regenerate", status_code=202)
def regenerate(conversation_id: UUID, session: DB):
    row = conversation(session, conversation_id)
    ensure_idle(session, row.id)
    user = session.scalar(
        select(Message)
        .where(Message.conversation_id == row.id, Message.role == "user")
        .order_by(Message.created_at.desc())
        .limit(1)
    )
    if user is None:
        raise HTTPException(409, "There is no user message to regenerate")
    source_run = session.get(Run, user.run_id) if user.run_id else None
    if source_run and source_run.executor_type in {"orchestrator", "agent_control"}:
        raise HTTPException(409, "Send a new instruction to repeat an assistant action explicitly")
    if source_run:
        from app.task_control import lock_task

        task = session.get(Task, source_run.task_id)
        lock_task(session, task)
        if task.metadata_json.get("stop_requested_at"):
            if source_run.executor_type != "chat" or session.scalar(
                select(Run.id).where(Run.task_id == task.id, Run.status.not_in(TERMINAL)).limit(1)
            ):
                raise HTTPException(409, "Wait for stopped work to finish or send a new instruction")
            # Regenerate is an explicit new attempt after every old stage ended.
            task.metadata_json = {
                key: value for key, value in task.metadata_json.items() if key != "stop_requested_at"
            }
    responses = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == row.id,
                Message.role == "assistant",
                Message.created_at >= user.created_at,
            )
            .order_by(Message.created_at)
        )
    )
    for response in responses:
        response.metadata_json = {**response.metadata_json, "superseded": True}
    return enqueue(session, row, user=user, parent_run_id=responses[-1].run_id if responses else None)


@router.post("/conversations/{conversation_id}/summarize", status_code=202)
def summarize(conversation_id: UUID, session: DB):
    row = conversation(session, conversation_id)
    ensure_idle(session, row.id)
    return enqueue_summary(session, row, snapshot_provider(session, row))
