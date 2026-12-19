"""Bounded owned conversation attachments and visible dialogue for follow-ups."""

from sqlalchemy import select

from app.creation_context import eligible, plain
from app.mcp_turn_policy import merged_reply_sources, reply_sources_visible, saved_reply_source_record
from app.models import Artifact, Message, Run


def attached_artifact_ids(message):
    return list(
        dict.fromkeys(
            str(item["id"])
            for key in ("images", "attachments")
            for item in message.metadata_json.get(key) or ()
            if isinstance(item, dict) and item.get("id")
        )
    )


def prior_context(session, conversation, user, *, excluded, limit=32, capabilities=None):
    messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.id != user.id,
                Message.created_at <= user.created_at,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(64)
        )
    )
    messages = [
        message
        for message in messages
        if eligible(message)
        and not message.metadata_json.get("controller_internal")
        and not message.metadata_json.get("controller_reply_delivered")
    ]
    inputs, seen, sources = [], set(excluded), {}
    # A short side conversation can evict an unanswered lookup from the
    # eight-message window. Keep only the original, still-visible user text.
    pending = None
    remaining = 6 if capabilities is None else 0
    for message in messages:
        if message.role != "user":
            continue
        source_run = session.get(Run, message.run_id) if message.run_id else None
        if source_run is not None and (
            source_run.owner_id != conversation.owner_id or source_run.conversation_id != conversation.id
        ):
            continue
        if remaining:
            remaining -= 1
            if (
                source_run is None
                or source_run.executor_type != "assistant_controller"
                or source_run.status != "succeeded"
                or source_run.parameters.get("controller_provider", {}).get("location") != "local"
                or attached_artifact_ids(message)
                or not (source_run.parameters.get("web_search") or {}).get("enabled")
                or source_run.parameters.get("mcp_capabilities") is not None
                or any(
                    step.get("tool") != "chat.reply"
                    for step in source_run.metadata_json.get("controller_steps", [])
                )
            ):
                remaining = 0
            elif (
                source_run.metadata_json.get("lookup_needs_detail")
                and source_run.metadata_json.get("controller_outcome") == "clarify"
                and not source_run.metadata_json.get("controller_steps")
                and len(plain(message)) <= 1200
            ):
                pending = plain(message)
        snapshots = {}
        if source_run is not None:
            snapshots.update(
                {
                    item["snapshot"]["id"]: item["snapshot"]
                    for item in source_run.parameters.get("controller_inputs", [])
                    if isinstance(item, dict)
                    and isinstance(item.get("snapshot"), dict)
                    and item["snapshot"].get("id")
                }
            )
            snapshots.update(
                {
                    item["artifact_id"]: {
                        "id": item["artifact_id"],
                        "relative_path": item["relative_path"],
                        "size_bytes": item["size_bytes"],
                        "sha256": item["sha256"],
                    }
                    for item in source_run.parameters.get("image_inputs") or []
                    if isinstance(item, dict)
                    and all(key in item for key in ("artifact_id", "relative_path", "size_bytes", "sha256"))
                }
            )
        for aid in attached_artifact_ids(message):
            sources.setdefault(aid, message.id)
            if aid in seen or len(inputs) >= limit:
                continue
            artifact = session.get(Artifact, aid)
            if (
                artifact is None
                or artifact.owner_id != conversation.owner_id
                or artifact.trashed_at is not None
            ):
                continue
            snapshot = {
                "id": artifact.id,
                "relative_path": artifact.relative_path,
                "size_bytes": artifact.size_bytes,
                "sha256": artifact.sha256,
            }
            if aid in snapshots and snapshots[aid] != snapshot:
                continue
            # Historical attachments without a frozen source receipt cannot be
            # silently reintroduced as an unchanged inspected input.
            if artifact.artifact_type == "image" and aid not in snapshots:
                continue
            seen.add(aid)
            inputs.append(
                {"snapshot": snapshot, "origin": "previous_attachment", "source_message_id": message.id}
            )
    history, source_records, budget = [], [], 6000
    for message in messages:
        if message.role == "assistant":
            provenance = saved_reply_source_record(session, conversation, message)
            if capabilities is not None and not reply_sources_visible(
                session, conversation.owner_id, capabilities, provenance
            ):
                continue
        text = plain(message)[: min(1600, budget)]
        if text:
            history.append({"role": message.role, "content": text})
            if message.role == "assistant":
                source_records.append(provenance)
            budget -= len(text)
        if len(history) >= 8 or budget <= 0:
            break
    return {
        "inputs": inputs,
        "sources": sources,
        "history": list(reversed(history)),
        "pending_lookup": pending,
        "reply_sources": merged_reply_sources(source_records),
    }


def reference_context(session, entries):
    images = [item for item in entries if item["type"] == "image"]
    current = [item["alias"] for item in images if item.get("origin") == "current_attachment"]
    current_results = [item["alias"] for item in images if item.get("origin") == "current_result"]
    active = current or current_results[-1:]
    if not active:
        # Older references can be carried through several turns, so alias order
        # does not establish the creation order of previous results.
        previous = {
            item["snapshot"]["id"]: item["alias"]
            for item in images
            if item.get("origin") == "previous_result"
        }
        if previous:
            latest = session.scalar(
                select(Artifact.id)
                .where(Artifact.id.in_(previous))
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                .limit(1)
            )
            if latest is not None:
                active = [previous[latest]]
    return {
        "active_images": active or [item["alias"] for item in images[:1]],
        "available_images": [
            {
                key: value
                for key, value in item.items()
                if key in {"alias", "name", "origin", "source_message_id", "source_tool", "source_step"}
            }
            for item in images
        ],
        "note": "These owned images are available to tools without another upload. Descriptors are not pixel observations. Use current aliases; older dialogue may mention aliases from a different turn. New attachments take priority unless the user explicitly selects an earlier original or result.",
    }
