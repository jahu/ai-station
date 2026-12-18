"""Cancellable local completion using the shared Run lifecycle and persisted deltas."""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta

from sqlalchemy import select

from app.chat_providers import completion_stream, require_external_permission
from app.db import utcnow
from app.events import append_event
from app.mcp_turn_policy import (
    REPLY_SOURCE_UNAVAILABLE,
    reply_controller,
    reply_sources_visible,
    scope_legacy_attachment_history,
    scope_legacy_task_history,
    scoped_audio_answer_history,
    scoped_prerequisite_history,
)
from app.models import Conversation, Message
from app.providers import ProviderError
from app.run_checkpoint import RunClaimLost, checkpoint
from app.runs import mark_failed, transition
from app.state import RunStatus

DELIVERY_INTERVAL = 0.1
CANCELLATION_INTERVAL = 0.25
DELIVERY_CHARACTERS = 4096


class _DeliveryBuffer:
    """Bound live output without reserving a SQLite writer while awaiting tokens."""

    def __init__(self, session, run, message, clock, claim, deadline):
        self.session, self.run, self.message, self.clock = session, run, message, clock
        self.claim, self.persistence_deadline = claim, deadline
        self.sizes = {
            "text": len(message.content),
            "reasoning": len(message.metadata_json.get("reasoning_text", "")),
        }
        self.kind = None
        self.parts = []
        self.characters = 0
        self.delivered = set()
        self.persistence_failed = False
        self.deadline = clock() + DELIVERY_INTERVAL

    async def add(self, value):
        from app.chat_reasoning import ReasoningDelta

        kind, text = ("reasoning", value.text) if isinstance(value, ReasoningDelta) else ("text", value)
        if self.kind is not None and self.kind != kind:
            await self.flush()
        saved_size = self.sizes[kind]
        limit = 65536 if kind == "reasoning" else 256000
        if saved_size + self.characters + len(text) > limit:
            raise ProviderError(
                "Thinking output exceeded its bound"
                if kind == "reasoning"
                else "Completion exceeded the output size limit"
            )
        self.kind = kind
        self.parts.append(text)
        self.characters += len(text)

    async def flush(self):
        if not self.parts:
            return
        text, kind = "".join(self.parts), self.kind

        def persist():
            self.session.refresh(self.message)
            if kind == "reasoning":
                self.message.metadata_json = {
                    **self.message.metadata_json,
                    "reasoning_text": self.message.metadata_json.get("reasoning_text", "") + text,
                }
                event_type = "chat.reasoning_delta"
            else:
                self.message.content += text
                event_type = "chat.delta"
            append_event(self.session, self.run.id, event_type, {"message_id": self.message.id, "text": text})

        try:
            await checkpoint(self.session, self.run, self.claim, self.persistence_deadline, persist)
        except BaseException:
            # Only the checkpoint's transient BUSY/LOCKED retry may replay a
            # write. Cleanup must not retry a failed integrity/ownership check.
            self.persistence_failed = True
            raise
        # A failed write retains the received batch; only a successful commit
        # consumes it. Inference is never restarted to retry persistence.
        self.parts, self.kind, self.characters = [], None, 0
        self.sizes[kind] += len(text)
        self.delivered.add(kind)
        # Pace from the last successful delivery. Time spent waiting for the
        # model counts toward the interval, so a late token is visible at once.
        self.deadline = self.clock() + DELIVERY_INTERVAL


class ChatExecutor:
    name = "chat"

    def execute(self, session, run) -> str:
        session.refresh(run)
        if run.status == "cancel_requested":
            transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
            return "done"
        transition(session, run, RunStatus.PREPARING, event_type="executor.preparing", payload={})
        message = session.scalar(select(Message).where(Message.run_id == run.id, Message.role == "assistant"))
        if message is None:
            raise ValueError("Chat run has no response message")
        params = run.parameters
        if (params.get("controller_tool_context") or {}).get("tool") not in {None, "chat.reply"}:
            message.metadata_json = {
                **message.metadata_json,
                "controller_internal": True,
                "routing_only": True,
            }
        if not params.get("provider"):
            raise ProviderError("Unsupported chat provider")
        require_external_permission(run)
        transition(
            session,
            run,
            RunStatus.RUNNING,
            event_type="executor.started",
            payload={"model": params["model"], "location": params.get("location", "local")},
        )
        session.commit()
        claim = run.worker_id, run.claimed_at
        deadline = utcnow() + timedelta(seconds=600)
        if params.get("execution_deadline_at"):
            deadline = min(deadline, datetime.fromisoformat(params["execution_deadline_at"]))
        try:
            asyncio.run(self._consume(session, run, message, claim, deadline))
        except RunClaimLost:
            session.rollback()
        except (ProviderError, TimeoutError) as exc:
            error_message = str(exc) or "Local completion exceeded the time limit"

            def fail():
                if run.status == "cancel_requested":
                    transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
                else:
                    mark_failed(session, run, "ProviderError", error_message)

            try:
                asyncio.run(checkpoint(session, run, claim, deadline, fail))
            except RunClaimLost:
                session.rollback()
        return "done"

    async def _consume(self, session, run, message, claim, deadline):
        from app.conversation_summary import summary_visible_to_mcp
        from app.web_search import context

        matches = []
        if run.parameters.get("avatar_session_id"):
            from app.avatar_knowledge import lookup, with_references

            matches = lookup(session, run)
            if matches:
                sources = list(dict.fromkeys(item["name"] for item in matches))
                message.metadata_json = {**message.metadata_json, "avatar_sources": sources}
                append_event(
                    session, run.id, "tool.completed", {"tool": "avatar_knowledge", "passages": len(matches)}
                )
        if run.parameters.get("page_read"):
            from app.chat_pages import page_context

            messages = await page_context(session, run, message)
        else:
            messages = await context(session, run, message)
        if messages is None:
            transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
            session.commit()
            return
        conversation = session.get(Conversation, run.conversation_id) if run.conversation_id else None
        external = (
            conversation is not None
            and conversation.owner_id == run.owner_id
            and conversation.mcp_integration_id is not None
        )
        if external and (run.parameters.get("controller_tool_context") or {}).get("tool") == "chat.reply":
            from app.assistant_reply_context import scope_saved_final_answer

            messages = scope_saved_final_answer(messages)
        if (
            run.parameters.get("image_followup")
            and not message.metadata_json.get("page_read")
            and not message.metadata_json.get("web_search", {}).get("sources")
        ):
            raise ProviderError("No usable search sources were returned for this image")
        if run.parameters.get("vision_artifact_ids"):
            from app.vision import image_context

            messages = image_context(session, run, messages)
        from app.personal_memory import apply_chat_recall

        prepared = await checkpoint(
            session, run, claim, deadline, lambda: apply_chat_recall(session, run, message, messages)
        )
        if prepared is not None:
            messages = prepared
        controller = reply_controller(session, run, conversation)
        capabilities = controller.parameters.get("mcp_capabilities") if controller is not None else None
        if (run.parameters.get("controller_tool_context") or {}).get("tool") == "audio.analyze" and (
            controller is None or capabilities is not None and not scoped_audio_answer_history(run)
        ):
            # Pre-fix audio answers may contain untracked browser dialogue. The
            # recorded prompt cannot be made safe by checking today's transcript.
            raise ProviderError(REPLY_SOURCE_UNAVAILABLE)
        if capabilities is not None:
            from app.assistant_controller_tools import reply_source_observations_current

            summary_id = (run.parameters.get("summary_source") or {}).get("id")
            if not (
                reply_sources_visible(
                    session, run.owner_id, capabilities, run.parameters, current_root_id=controller.id
                )
                and summary_visible_to_mcp(session, conversation, summary_id, capabilities)
                and reply_source_observations_current(session, controller, run)
            ):
                raise ProviderError(REPLY_SOURCE_UNAVAILABLE)
            if not run.parameters.get("mcp_scoped_history"):
                messages = scope_legacy_task_history(messages)
            if not run.parameters.get("mcp_plain_history"):
                messages = scope_legacy_attachment_history(session, run, messages)
        if external and run.parameters.get("audio_analysis_source_run_id"):
            from app.audio_analysis import mcp_answer_source_available

            if not mcp_answer_source_available(session, run):
                raise ProviderError(REPLY_SOURCE_UNAVAILABLE)
        if external:
            messages = scoped_prerequisite_history(messages, roles=("assistant", "system"))
        if matches:
            messages = with_references(messages, matches)
        params = {**run.parameters, "messages": messages}
        stream = completion_stream(session, params)
        # Binding the provider can read private/model records. Finish that
        # transaction before waiting on any network output.
        loop = asyncio.get_running_loop()
        delivery = _DeliveryBuffer(session, run, message, loop.time, claim, deadline)
        session.commit()
        next_check = loop.time()
        pending = None
        try:
            async with asyncio.timeout(600):
                while True:
                    if loop.time() >= next_check:
                        canceled = await checkpoint(
                            session, run, claim, deadline, lambda: run.status == "cancel_requested"
                        )
                        next_check = loop.time() + CANCELLATION_INTERVAL
                        if canceled:
                            await delivery.flush()
                            await checkpoint(
                                session,
                                run,
                                claim,
                                deadline,
                                lambda: transition(
                                    session, run, RunStatus.CANCELED, event_type="run.canceled", payload={}
                                ),
                            )
                            return
                    if pending is None:
                        pending = asyncio.create_task(anext(stream))
                    wait_deadline = min(next_check, delivery.deadline) if delivery.parts else next_check
                    ready, _ = await asyncio.wait([pending], timeout=max(0, wait_deadline - loop.time()))
                    if not ready:
                        if delivery.parts and loop.time() >= delivery.deadline:
                            await delivery.flush()
                        continue
                    try:
                        token = pending.result()
                    except StopAsyncIteration:
                        break
                    finally:
                        pending = None
                    from app.chat_reasoning import CompletionFinished

                    if isinstance(token, CompletionFinished):
                        await delivery.flush()

                        def finish_reason():
                            session.refresh(message)
                            message.metadata_json = {**message.metadata_json, "finish_reason": token.reason}

                        await checkpoint(session, run, claim, deadline, finish_reason)
                        if token.reason == "length":
                            raise ProviderError(
                                "Output budget exhausted; the partial answer and thinking are preserved"
                            )
                        continue

                    await delivery.add(token)
                    if (
                        delivery.kind not in delivery.delivered
                        or delivery.characters >= DELIVERY_CHARACTERS
                        or loop.time() >= delivery.deadline
                    ):
                        await delivery.flush()
            await delivery.flush()

            def complete():
                session.refresh(run)
                if run.status == "cancel_requested":
                    transition(session, run, RunStatus.CANCELED, event_type="run.canceled", payload={})
                    return
                if not message.content:
                    raise ProviderError("Provider returned no text")
                if run.parameters.get("vision_artifact_ids"):
                    from app.vision import save_description

                    save_description(session, run, message)
                message.metadata_json = {**message.metadata_json, "partial": False}
                if run.parameters.get("image_followup"):
                    from app.image_research import publish_image

                    publish_image(session, run, message)
                conversation = session.get(Conversation, run.conversation_id)
                conversation.updated_at = utcnow()
                transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed", payload={})
                from app.conversation_summary import maybe_enqueue_automatic_summary

                if not run.parameters.get("image_followup"):
                    maybe_enqueue_automatic_summary(session, conversation, run)

            await checkpoint(session, run, claim, deadline, complete)
        finally:
            # A failed flush invalidates the transaction. Preserve the original
            # error and always close inference, even if persistence fails.
            try:
                if session.is_active and not delivery.persistence_failed:
                    await delivery.flush()
                else:
                    session.rollback()
            finally:
                if pending is not None:
                    pending.cancel()
                    with suppress(asyncio.CancelledError, StopAsyncIteration):
                        await pending
                await stream.aclose()
