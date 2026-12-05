"""Read-only current media attempts; earlier Runs remain ordinary inspectable history."""

from uuid import UUID

from app.media_plan import MAX_MEDIA_REVISIONS, MAX_MEDIA_SEGMENTS
from app.models import Artifact, Run
from app.state import TERMINAL

EXECUTORS = {"photo_pipe", "image_edit", "wan_video", "wan_svi_video", "ace_step_music"}
RETRYABLE_EXECUTORS = EXECUTORS | {"echomimic", "mmaudio_effects"}
_REVISION_STAGES = {
    "wan_video",
    "wan_svi_video",
    "media_compose",
    "chatterbox",
    "avatar_media_plan",
    "echomimic",
    "sonic_whole",
}
# A plan can also record speech, planning and composition. Each stage can
# publish one prompt preparation and one review under unique Task operation keys.
_MAX_STAGES_PER_REVISION = MAX_MEDIA_SEGMENTS + 3
MAX_REGISTERED_MEDIA_RUNS = MAX_MEDIA_REVISIONS * _MAX_STAGES_PER_REVISION * 3


def current_attempt(session, source):
    chain, seen = [], set()
    current = source
    for _ in range(16):
        if current.id in seen:
            raise ValueError("Media retry history contains a cycle; inspect its Runs")
        seen.add(current.id)
        chain.append(current)
        identifier = current.metadata_json.get("retry_run_id")
        if not identifier:
            return current, chain
        try:
            identifier = str(UUID(identifier))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Media retry history has an invalid reference") from exc
        child = session.get(Run, identifier)
        if (
            current.status not in {"failed", "canceled", "interrupted"}
            or not child
            or child.parent_run_id != current.id
            or child.task_id != source.task_id
            or child.conversation_id != source.conversation_id
            or child.executor_type != source.executor_type
            or child.capability != source.capability
            or child.execution_target != source.execution_target
        ):
            raise ValueError("Media retry history belongs to a different request; inspect its Runs")
        current = child
    raise ValueError("Media retry history exceeds its inspection bound")


def current_recorded_attempt(session, source):
    current, chain = current_attempt(session, source)
    receipt_key = "image_retry_request" if source.executor_type == "photo_pipe" else "media_retry_request"
    if any(
        run.owner_id != source.owner_id or not isinstance(run.metadata_json.get(receipt_key), dict)
        for run in chain[1:]
    ):
        raise ValueError("The media retry does not have a matching owner and request receipt")
    return current, chain


def retire_attempts(session, steps, chain, retired):
    """Collect replaced attempts and completed preparation owned by them."""
    for previous in chain[:-1]:
        retired.add(previous.id)
        if previous.executor_type == "image_edit":
            frontier = {previous.id}
            chain_ids = {item.id for item in chain}
            while frontier:
                children = {
                    item.id
                    for item in steps
                    if item.parent_run_id in frontier
                    and item.id not in chain_ids
                    and item.id not in retired
                    and item.status in TERMINAL
                }
                retired.update(children)
                frontier = children
        _retire_preparation(session, steps, previous, retired)


def _retire_preparation(session, steps, previous, retired):
    receipt = previous.metadata_json.get("prompt_translation", {})
    prep = session.get(Run, receipt["preparation_run_id"]) if receipt.get("preparation_run_id") else None
    if (
        prep
        and prep.task_id == previous.task_id
        and prep.parent_run_id == previous.id
        and prep.executor_type == "media_translate"
    ):
        if prep.status in TERMINAL:
            retired.add(prep.id)
        review = session.get(Run, receipt["review_run_id"]) if receipt.get("review_run_id") else None
        if (
            review
            and review.task_id == previous.task_id
            and review.parent_run_id == prep.id
            and review.executor_type == "media_translation_apply"
            and review.status in TERMINAL
        ):
            retired.add(review.id)
        for item in steps:
            if (
                item.task_id == previous.task_id
                and item.executor_type == "llama_load"
                and item.metadata_json.get("created_for_consumer") == prep.id
                and item.status in TERMINAL
            ):
                retired.add(item.id)


def _media_stage_ids(plan):
    from app.whole_avatar_jobs import stage_ids

    identifiers = {*stage_ids(plan), *plan.get("segment_run_ids", [])}
    if compose_id := plan.get("compose_run_id"):
        identifiers.add(compose_id)
    return identifiers


def registered_media_stages(task):
    current = task.metadata_json.get("media_plan")
    if not current:
        return set()
    history = task.metadata_json.get("media_revisions", [])
    if len(history) >= MAX_MEDIA_REVISIONS:
        raise ValueError("Media revision history exceeds its inspection bound")
    identifiers = set()
    for plan in (*history, current):
        ids = _media_stage_ids(plan)
        if len(plan.get("segment_run_ids", [])) > MAX_MEDIA_SEGMENTS or len(ids) > _MAX_STAGES_PER_REVISION:
            raise ValueError("Media revision stages exceed their inspection bound")
        identifiers.update(ids)
    return identifiers


def is_registered_media_run(run, stage_ids, registered):
    if run.id in stage_ids and run.executor_type in _REVISION_STAGES:
        return True
    parent = registered.get(run.parent_run_id)
    if parent is None or parent.task_id != run.task_id:
        return False
    consumer = run.parameters.get("consumer_run_id")
    if run.executor_type == "media_translate":
        return (
            consumer == parent.id
            and parent.id in stage_ids
            and run.operation_key == f"media-translation:{parent.id}"
        )
    return (
        run.executor_type == "media_translation_apply"
        and parent.executor_type == "media_translate"
        and consumer == parent.parent_run_id
        and run.operation_key == f"translation-review:{consumer}"
    )


def canonical_audio_run_id(session, task, plan):
    # Legacy avatar planning replaces the speech Run ID with its WAV handoff.
    audio_id = plan.get("canonical_audio_id")
    audio = session.get(Artifact, audio_id) if audio_id else None
    if audio and audio.artifact_type == "audio" and audio.owner_id == task.owner_id:
        return audio.run_id
    return None


def retired_revision_runs(session, task, steps):
    """Project replaced stages from saved revisions of this Task."""
    history = task.metadata_json.get("media_revisions", [])
    sound_history = task.metadata_json.get("soundtrack_revisions", [])
    if not history and not sound_history:
        return set()
    plan = task.metadata_json.get("media_plan")
    if not plan:
        return set()
    current_ids = _media_stage_ids(plan)
    if audio_run_id := canonical_audio_run_id(session, task, plan):
        current_ids.add(audio_run_id)
    earlier_ids = {identifier for plan in history for identifier in _media_stage_ids(plan)}
    if sound_history:
        from app.film_sound import stages

        current_ids.update(run.id for run in stages(session, task))
        earlier_ids.update(run.id for plan in sound_history for run in stages(session, task, plan=plan))
    owned = [
        run
        for run in steps
        if run.task_id == task.id
        and run.owner_id == task.owner_id
        and run.conversation_id == task.conversation_id
    ]
    replaced_ids = earlier_ids - current_ids
    replaced = [run for run in owned if run.id in replaced_ids and run.status in TERMINAL]
    retired = {run.id for run in replaced}
    # "Use original" keeps the old preparation ID for provenance only.
    retained_preparations = {
        receipt.get("preparation_run_id")
        for run in owned
        if run.id not in retired
        and (receipt := run.metadata_json.get("prompt_translation"))
        and receipt.get("status") != "original"
    }
    for run in replaced:
        preparation_id = run.metadata_json.get("prompt_translation", {}).get("preparation_run_id")
        if preparation_id and preparation_id not in retained_preparations:
            _retire_preparation(session, owned, run, retired)
    return (retired & {run.id for run in owned}) - current_ids


def projection(session, steps):
    rows, retired, visited, errors = [], set(), set(), []
    for source in steps:
        if (
            source.executor_type not in EXECUTORS
            or source.parameters.get("internal_media")
            or source.id in visited
        ):
            continue
        try:
            current, chain = current_attempt(session, source)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        visited.update(item.id for item in chain)
        rows.append(current)
        retire_attempts(session, steps, chain, retired)
    return rows, retired, errors
