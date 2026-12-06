"""AI Station tool handlers for the official Streamable HTTP MCP server."""

import asyncio
import base64
import json
import logging
import time
from math import isfinite

from fastapi import HTTPException
from mcp import types
from mcp.server.lowlevel import Server
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from app import __version__
from app.data_access import DataAccessError
from app.db import sqlite_busy
from app.mcp_credentials import INTEGRATION_SECRET
from app.mcp_http import bearer, origin_for, require_request_authority
from app.mcp_operations import integration_session
from app.mcp_results import OperationRequest, StatusRequest, operation_poll_action
from app.mcp_tools import TOOLS
from app.mcp_transfer import UPLOAD_SIZE_ERROR

log = logging.getLogger("uvicorn.error.mcp")
MAX_LOG_IDS = 64
# Leave room for the JSON-RPC envelope and SSE framing under the SDK's 1 MiB event limit.
MAX_TOOL_RESULT_BYTES = 960 * 1024
MAX_ASSISTANT_PREVIEW_CHARS = 1024
MAX_TEXT_RECEIPT_REPLY_CHARS = 512
MAX_TEXT_RECEIPT_FAILURE_REPLY_CHARS = 256
MAX_TEXT_RECEIPT_TRANSCRIPT_CHARS = 512
MAX_TEXT_RECEIPT_ERROR_CHARS = 256
MAX_RECEIPT_RUN_IDS = 8
MAX_RECEIPT_RESEARCH_ITEMS = 2
MAX_RECEIPT_FAILED_STEPS = 2
MAX_RECEIPT_STEP_ERROR_CHARS = 96
MAX_RECEIPT_MEDIA_OUTPUTS = 4
WAIT_READ_TIMEOUT = 2.0
POLL_READ_TIMEOUT = 2.0
ARTIFACT_READ_TIMEOUT = 2.0
# Include the Runner's two-second I/O timeout and the scoped catalog read.
RUNTIME_PROBE_TIMEOUT = 3.0
RECEIPT_AUTH_TIMEOUT = 1.0
OPERATION_STATUS_BUSY = "Operation status is temporarily unavailable. Retry with the same operation ID."
ARTIFACT_READ_BUSY = "Artifact details are temporarily unavailable. Retry with the same artifact ID."
RUNTIME_PROBE_BUSY = "The runtime check is temporarily unavailable. Retry the same check in a moment."
OPERATION_BUSY_MESSAGES = {
    "get_status": OPERATION_STATUS_BUSY,
    "cancel": "AI Station is busy. Retry Stop with the same operation ID.",
}
RECEIPT_LIST_LIMITS = {"pending_approvals": 4, "soundtrack_mixes": 4, "media_models": 4}
RESOURCE_WAIT_FIELDS = (
    "run_id",
    "reason",
    "checked_at",
    "required_mib",
    "available_mib",
    "reserved_mib",
    "headroom_mib",
)
GPU_WAIT_FIELDS = ("index", "free_mib", "total_mib", "required_mib")
MAX_GPU_WAIT_DEVICES = 16
RESOURCE_WAIT_LABELS = {"memory": "host memory", "gpu": "GPU", "model_startup": "shared model startup"}
NUMERIC_CONSTRAINTS = {
    "multiple_of": ("multiple_of", "multipleOf"),
    "greater_than_equal": ("ge", "minimum"),
    "greater_than": ("gt", "exclusiveMinimum"),
    "less_than_equal": ("le", "maximum"),
    "less_than": ("lt", "exclusiveMaximum"),
}


def log_call(event, fields):
    log.info("%s %s", event, json.dumps(fields, separators=(",", ":")))


def rejected_tool(request, details, event, status, message, **fields):
    request.state.mcp_tool_error = (status, details.get("tool_name"))
    log_call(event, {**details, "status_code": status})
    return tool_result({"error": message, "status_code": status, **fields}, error=True)


def failed_tool(request, details, start, error):
    return rejected_tool(
        request,
        {
            **details,
            "error_type": type(error).__name__,
            "elapsed_ms": round((time.monotonic() - start) * 1000),
        },
        "mcp_tool_failed",
        500,
        "AI Station could not complete the MCP tool request",
    )


def scoped_call(request, tool, args):
    with integration_session(request.app, bearer(request), write=tool.write) as (session, control, identity):
        origin = origin_for(request, control=control)
        if not tool.exposed(identity):
            raise HTTPException(403, "This tool is unavailable to the integration")
        if tool.write:
            control.info["mcp_correlation"] = request.state.mcp_correlation
        if tool.mutate_operation is not None:
            operation = tool.mutate_operation(session, control, identity, args)
            return {
                "operation_id": operation.id,
                "conversation_id": operation.conversation_id,
                "task_id": operation.task_id,
                "status_stale": True,
                "next_action": operation_poll_action(operation.id),
            }, None
        return tool.handler(session, control, identity, args, origin)


def json_text(data):
    # Include the SDK's wire discriminator in the size estimate.
    return types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def fits_event(result):
    return (
        len(result.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8"))
        <= MAX_TOOL_RESULT_BYTES
    )


def retain_result_fields(result, fields):
    previous = result.structured_content
    result.structured_content = {**previous, **fields}
    if fits_event(result):
        return True
    result.structured_content = previous
    return False


def assistant_preview(data, limit):
    message = data.get("assistant_message")
    if message is None:
        return {}
    preview = {"assistant_message": message[:limit]}
    if data.get("assistant_message_truncated") or len(message) > limit:
        preview.update(
            assistant_message_truncated=True,
            next_assistant_message_offset=data.get("assistant_message_offset", 0)
            + len(preview["assistant_message"]),
        )
    return preview


def run_id_excerpt(key, ids):
    fields = {key: ids[:MAX_RECEIPT_RUN_IDS]}
    if len(ids) > MAX_RECEIPT_RUN_IDS:
        fields[f"{key}_truncated"] = True
    return fields


def transcript_excerpts(transcripts):
    remaining = MAX_TEXT_RECEIPT_TRANSCRIPT_CHARS
    excerpts = []
    for transcript in transcripts:
        text = transcript["text"][:remaining]
        excerpts.append(
            {**transcript, "text": text, "truncated": transcript["truncated"] or text != transcript["text"]}
        )
        remaining -= len(text)
    return excerpts


def research_link_excerpt(sources):
    return [
        {"title": (source.get("title") or source["url"])[:200], "url": source["url"]}
        for source in sources[:MAX_RECEIPT_RESEARCH_ITEMS]
    ]


def failed_step_excerpts(steps):
    return [
        {
            "tool": step["tool"],
            "run_id": step["run_id"],
            "errors": [
                {
                    "capability": error["capability"],
                    "status": error["status"],
                    "message": "".join(
                        character if character.isprintable() else " "
                        for character in error["message"][:MAX_RECEIPT_STEP_ERROR_CHARS]
                    ).strip(),
                }
                for error in step["errors"][:1]
            ],
        }
        for step in steps[:MAX_RECEIPT_FAILED_STEPS]
    ]


def media_progress(jobs):
    counts = {}
    for unit in ("segments", "stages"):
        total = sum(job.get(f"total_{unit}", 0) for job in jobs)
        if total:
            counts[f"total_{unit}"] = total
            counts[f"completed_{unit}"] = sum(job.get(f"completed_{unit}", 0) for job in jobs)
    scenes = [scene["status"] for job in jobs for scene in job.get("scenes", [])]
    if scenes:
        counts.update(
            total_scenes=len(scenes),
            completed_scenes=scenes.count("succeeded"),
            running_scenes=scenes.count("running"),
            failed_scenes=scenes.count("failed"),
        )
    return counts


def compact_resource_wait(wait):
    result = {key: wait[key] for key in RESOURCE_WAIT_FIELDS if key in wait}
    requested = wait.get("requested_gpu_indices")
    if isinstance(requested, list):
        indices = [index for index in requested[:MAX_GPU_WAIT_DEVICES] if type(index) is int and index >= 0]
        if indices:
            result["requested_gpu_indices"] = indices
    gpus = wait.get("gpu_memory")
    if isinstance(gpus, list):
        observations = [
            {key: gpu[key] for key in GPU_WAIT_FIELDS if type(gpu.get(key)) in {int, float}}
            for gpu in gpus[:MAX_GPU_WAIT_DEVICES]
            if isinstance(gpu, dict) and type(gpu.get("index")) is int and gpu["index"] >= 0
        ]
        if observations:
            result["gpu_memory"] = observations
    return result


def tool_result(data, inline=None, *, error=False):
    content = [json_text(data)]
    if inline is not None:
        encoded = base64.b64encode(inline.data).decode("ascii")
        if inline.resource_uri is not None:
            content.append(
                types.EmbeddedResource(
                    type="resource",
                    resource=types.BlobResourceContents(
                        uri=inline.resource_uri, mime_type=inline.mime_type, blob=encoded
                    ),
                )
            )
        elif inline.mime_type.startswith("image/"):
            content.append(types.ImageContent(type="image", data=encoded, mime_type=inline.mime_type))
        else:
            content.append(types.AudioContent(type="audio", data=encoded, mime_type=inline.mime_type))
    result = types.CallToolResult(content=content, structured_content=data, is_error=error)
    if fits_event(result):
        return result

    summary = {
        key: data[key]
        for key in (
            "operation_id",
            "conversation_id",
            "task_id",
            "id",
            "status",
            "run_status",
            "run_timing",
            "terminal",
            "alert_status",
            "alert_run_id",
            "model",
            "status_code",
            "next_artifact_offset",
            "next_artifact_cursor",
            "assistant_message_offset",
            "assistant_message_source_unavailable",
            "remaining_outcomes",
            "next_offset",
            "next_before",
            "size_bytes",
            "sha256",
            "download_url",
        )
        if key in data
    }
    if "run_ids" in data:
        summary.update(run_id_excerpt("run_ids", data["run_ids"]))
    if artifacts := data.get("artifacts"):
        summary["artifact_ids"] = [item["id"] for item in artifacts[:100]]
    if research := data.get("web_research"):
        if report_id := research.get("artifact_id"):
            summary["web_research"] = {"artifact_id": report_id}
        elif sources := research_link_excerpt(research["sources"]):
            summary["web_research"] = {"sources": sources}
    if steps := data.get("research_steps"):
        summary["research_steps"] = [
            {
                "tool": step["tool"],
                "run_id": step["run_id"],
                "sources": research_link_excerpt(step["sources"]),
            }
            for step in steps[:MAX_RECEIPT_RESEARCH_ITEMS]
        ]
    if transcript := data.get("transcription"):
        summary["transcription"] = transcript_excerpts([transcript])[0]
    if transcripts := data.get("transcriptions"):
        summary["transcriptions"] = transcript_excerpts(transcripts)
    if action := data.get("next_action"):
        if "run_ids" in action:
            action = {**action, **run_id_excerpt("run_ids", action["run_ids"])}
        summary["next_action"] = action
    for key, limit in RECEIPT_LIST_LIMITS.items():
        if key in data:
            summary[key] = data[key][:limit]
            if len(data[key]) > limit:
                summary[f"{key}_truncated"] = True
    if denied_runs := data.get("denied_approval_run_ids"):
        summary.update(run_id_excerpt("denied_approval_run_ids", denied_runs))
    if wait := data.get("resource_wait"):
        summary["resource_wait"] = compact_resource_wait(wait)
    jobs = data.get("media_jobs", [])
    if counts := media_progress(jobs):
        summary["media_progress"] = counts
    outputs = [
        {key: job[key] for key in ("task_id", "kind", "final_artifact_id")}
        for job in jobs
        if job.get("final_artifact_id")
    ]
    if outputs:
        # Keep the final film identifiable when a later artifact page is compacted.
        page_order = {artifact_id: index for index, artifact_id in enumerate(summary.get("artifact_ids", []))}
        outputs.sort(key=lambda output: page_order.get(output["final_artifact_id"], len(page_order)))
        summary["media_outputs"] = outputs[:MAX_RECEIPT_MEDIA_OUTPUTS]
        if len(outputs) > MAX_RECEIPT_MEDIA_OUTPUTS:
            summary["media_outputs_truncated"] = True
    if failed_steps := data.get("failed_steps"):
        summary["failed_steps"] = failed_step_excerpts(failed_steps)
        if summary["failed_steps"] != failed_steps:
            summary["failed_steps_truncated"] = True
    failure = data.get("error")
    if "operation_id" in data and isinstance(failure, dict):
        failure_message = failure["message"]
        summary["error"] = {
            "type": failure["type"],
            "run_id": failure["run_id"],
            **({"stage": failure["stage"]} if "stage" in failure else {}),
            "message": failure_message[:MAX_TEXT_RECEIPT_ERROR_CHARS],
        }
        if len(failure_message) > MAX_TEXT_RECEIPT_ERROR_CHARS:
            summary["error"]["message_truncated"] = True
    message = data.get("assistant_message")
    text_limit = MAX_TEXT_RECEIPT_REPLY_CHARS
    if data.get("status") == "waiting_for_clarification":
        text_limit = MAX_ASSISTANT_PREVIEW_CHARS
    elif failed_steps:
        text_limit = MAX_TEXT_RECEIPT_FAILURE_REPLY_CHARS
    text_preview = assistant_preview(data, text_limit)
    text_receipt = {**summary, **text_preview, "detail": "Read structuredContent for more details."}
    if inline is not None and "embedded" in data:
        text_receipt["embedded"] = data["embedded"]
    result.content[0] = json_text(text_receipt)
    if fits_event(result):
        return result

    if inline is not None:
        # Deliver the authenticated download when the inline block cannot fit.
        metadata = {key: value for key, value in data.items() if key != "embedded"}
        result = types.CallToolResult(
            content=[json_text(metadata)], structured_content=metadata, is_error=error
        )
        if fits_event(result):
            return result

    summary["details_truncated"] = True
    summary["detail"] = "The result exceeds the transport limit. Read saved details in AI Station."
    result = types.CallToolResult(
        content=[json_text({**summary, **text_preview})], structured_content=summary, is_error=error
    )
    preview = assistant_preview(data, MAX_ASSISTANT_PREVIEW_CHARS)
    if preview:
        retain_result_fields(result, preview)
    for key in (
        "error",
        "approval_run_ids",
        "resource_wait",
        "media_jobs",
        "artifacts",
        "web_research",
        "research_steps",
        "transcription",
        "transcriptions",
    ):
        if key in data:
            retain_result_fields(result, {key: data[key]})
    if summary.get("run_ids_truncated"):
        retain_result_fields(result, {"run_ids": data["run_ids"], "run_ids_truncated": False})
    for key in RECEIPT_LIST_LIMITS:
        truncated = f"{key}_truncated"
        if summary.get(truncated):
            retain_result_fields(result, {key: data[key], truncated: False})
    if preview and preview["assistant_message"] != message:
        retain_result_fields(
            result,
            {
                "assistant_message": message,
                "assistant_message_truncated": data.get("assistant_message_truncated", False),
                "next_assistant_message_offset": data.get("next_assistant_message_offset"),
            },
        )
    if summary.get("failed_steps_truncated"):
        retain_result_fields(result, {"failed_steps": failed_steps, "failed_steps_truncated": False})
    return result


def result_log_fields(name, result):
    fields = {
        key: result[key]
        for key in (
            "conversation_id",
            "operation_id",
            "task_id",
            "status",
            "run_status",
            "run_timing",
            "terminal",
            "model",
            "status_stale",
        )
        if key in result
    }
    if "run_ids" in result:
        fields.update(run_ids=result["run_ids"][:MAX_LOG_IDS], run_count=len(result["run_ids"]))
        fields["approval_run_ids"] = result["approval_run_ids"][:MAX_LOG_IDS]
    if denied_runs := result.get("denied_approval_run_ids"):
        fields["denied_approval_run_ids"] = denied_runs[:MAX_LOG_IDS]
    if wait := result.get("resource_wait"):
        fields["resource_wait_run_id"] = wait["run_id"]
        if "reason" in wait:
            fields["resource_wait_reason"] = wait["reason"]
    if selections := result.get("media_models"):
        fields.update(media_models=selections[:MAX_LOG_IDS], media_model_count=len(selections))
    if "artifacts" in result:
        fields.update(
            artifact_ids=[item["id"] for item in result["artifacts"][:MAX_LOG_IDS]],
            artifact_count=len(result["artifacts"]),
        )
    elif name in {"get_artifact", "upload_artifact", "create_document"}:
        fields.update(artifact_ids=[result["id"]], artifact_count=1)
    if error := result.get("error"):
        fields.update(execution_error_type=error["type"], error_run_id=error["run_id"])
        if stage := error.get("stage"):
            fields["execution_failure_stage"] = stage
    return fields


def progress_message(result):
    status = result["status"]
    wait = result.get("resource_wait") or {}
    label = RESOURCE_WAIT_LABELS.get(wait.get("reason"))
    parts = [f"{status} ({label})" if label and status == "waiting_for_resources" else status]
    if run_id := wait.get("run_id"):
        parts.append(f"Run {run_id} waiting for {label or 'resources'}")
    if wait.get("reason") == "gpu":
        details = compact_resource_wait(wait)
        blocked = details.get("gpu_memory")
        indices = [gpu["index"] for gpu in blocked] if blocked else details.get("requested_gpu_indices", [])
        if indices:
            devices = sorted(set(indices))
            device_label = "GPU" if len(devices) == 1 else "GPUs"
            source = "blocked" if blocked else "requested"
            parts.append(f"{source} {device_label} " + ", ".join(map(str, devices)))
    counts = media_progress(result.get("media_jobs", []))
    for unit in ("segments", "stages"):
        if total := counts.get(f"total_{unit}"):
            parts.append(f"{counts[f'completed_{unit}']}/{total} media {unit} complete")
    if total := counts.get("total_scenes"):
        parts.append(f"{counts['completed_scenes']}/{total} scenes complete")
        if active := counts["running_scenes"]:
            parts.append(f"{active} {'scene' if active == 1 else 'scenes'} active")
        if failed := counts["failed_scenes"]:
            parts.append(f"{failed} {'scene' if failed == 1 else 'scenes'} failed")
    return ", ".join(parts)


def stale_operation_receipt(result):
    # Keep receipt identifiers and status without cached content from an unavailable projection.
    keys = ("operation_id", "conversation_id", "task_id", "status", "terminal", "next_action")
    return {**{key: result[key] for key in keys}, "status_stale": True}


def validation_field(issue):
    path = issue["loc"]
    if issue["type"] == "extra_forbidden":
        # The unknown key is caller input too. Identify its containing schema object.
        path = path[:-1]
    field = {"path": path, "type": issue["type"]}
    if constraint := NUMERIC_CONSTRAINTS.get(issue["type"]):
        context_key, schema_key = constraint
        bound = issue.get("ctx", {}).get(context_key)
        if type(bound) is int or (type(bound) is float and isfinite(bound)):
            field["constraint"] = {schema_key: bound}
    return field


async def _read_with_budget(read, request, tool, args, budget, start_read):
    if budget <= 0:
        return None
    poll = start_read(run_in_threadpool, read, request, tool, args)
    if poll is None:
        return None
    done, _ = await asyncio.wait({poll}, timeout=budget)
    if not done:
        return None
    try:
        return poll.result()
    except OperationalError as exc:
        if not sqlite_busy(exc):
            raise
        return None


async def bounded_status_read(request, tool, args, budget):
    return await _read_with_budget(
        scoped_call, request, tool, args, budget, request.app.state.mcp_admission.start_wait_read
    )


def read_artifact(request, tool, args):
    result, inline = scoped_call(request, tool, args)
    if inline is not None:
        # Recheck the Library and bearer in a fresh read before returning media.
        metadata_request = args.model_copy(update={"delivery": "download"})
        current, _ = scoped_call(request, tool, metadata_request)
        if current != {key: value for key, value in result.items() if key != "embedded"}:
            raise HTTPException(409, "The Library record changed while preparing inline delivery")
    return result, inline


async def require_receipt_authority(request):
    await require_request_authority(request, timeout=RECEIPT_AUTH_TIMEOUT)


async def refresh_operation_status(request, status_request, budget, details):
    try:
        observed = await bounded_status_read(request, TOOLS["get_status"], status_request, budget)
    except (HTTPException, DataAccessError):
        raise
    except Exception as exc:
        log_call(
            "mcp_status_projection_failed",
            {**details, "operation_id": str(status_request.operation_id), "error_type": type(exc).__name__},
        )
        observed = None
    if observed is None:
        await require_receipt_authority(request)
    return observed


async def wait_for_result(ctx, request, result, args, details):
    seconds = args.wait_seconds
    if not seconds or result["terminal"] or result["status"] == "waiting_for_approval":
        return result
    start = time.monotonic()
    read_deadline = start + seconds + WAIT_READ_TIMEOUT
    previous_message = None
    status_request = (
        args if isinstance(args, StatusRequest) else OperationRequest(operation_id=result["operation_id"])
    )
    while True:
        message = progress_message(result)
        if message != previous_message:
            await require_receipt_authority(request)
            elapsed = min(seconds, time.monotonic() - start)
            await ctx.session.report_progress(elapsed, seconds, message)
            previous_message = message
        remaining = seconds - (time.monotonic() - start)
        if remaining <= 0 or result["terminal"] or result["status"] == "waiting_for_approval":
            return result
        await asyncio.sleep(min(1, remaining))
        read_budget = min(WAIT_READ_TIMEOUT, read_deadline - time.monotonic())
        observed = await refresh_operation_status(request, status_request, read_budget, details)
        if observed is None:
            return stale_operation_receipt(result)
        result, _ = observed


async def list_tools(ctx, _params):
    identity = ctx.request.state.mcp_integration
    tools = []
    for name, tool in TOOLS.items():
        if not tool.exposed(identity):
            continue
        schema = tool.arguments.model_json_schema()
        description = tool.description
        if name == "chat" and identity.local_endpoint_id is not None:
            schema["properties"].pop("preferences")
            schema.pop("$defs", None)
            description += " This profile automatically uses its selected local model and local tools."
        tools.append(
            types.Tool(
                name=name,
                description=description,
                input_schema=schema,
                annotations=types.ToolAnnotations(read_only_hint=not tool.write),
            )
        )
    return types.ListToolsResult(tools=tools)


async def call_tool(ctx, params):
    request = ctx.request
    name = params.name
    identity = request.state.mcp_integration
    details = {
        "integration_id": identity.id,
        "correlation_id": request.state.mcp_correlation,
    }
    tool = TOOLS.get(name)
    if tool is not None:
        details["tool_name"] = name
    if tool is None or not tool.exposed(identity):
        return rejected_tool(
            request, details, "mcp_tool_denied", 403, "This tool is unavailable to the integration"
        )
    start = time.monotonic()
    args = None
    try:
        if INTEGRATION_SECRET.search(json.dumps(params.arguments or {})):
            raise HTTPException(422, "Remove credentials from the tool arguments")
        args = tool.arguments.model_validate(params.arguments or {})
        if name in {"get_status", "wait_for_result"}:
            if name == "get_status":
                observed = await _read_with_budget(
                    scoped_call,
                    request,
                    tool,
                    args,
                    POLL_READ_TIMEOUT,
                    request.app.state.mcp_admission.start_poll_read,
                )
            else:
                observed = await bounded_status_read(request, tool, args, WAIT_READ_TIMEOUT)
            if observed is None:
                raise HTTPException(503, OPERATION_STATUS_BUSY)
            result, inline = observed
        elif name == "get_artifact":
            observed = await _read_with_budget(
                read_artifact,
                request,
                tool,
                args,
                ARTIFACT_READ_TIMEOUT,
                request.app.state.mcp_admission.start_artifact_read,
            )
            if observed is None:
                raise HTTPException(503, ARTIFACT_READ_BUSY)
            result, inline = observed
        elif (name == "get_capabilities" and args.check_runtime is not None) or (
            name == "get_model_info" and args.check_svi_format is not None
        ):
            observed = await _read_with_budget(
                scoped_call,
                request,
                tool,
                args,
                RUNTIME_PROBE_TIMEOUT,
                request.app.state.mcp_admission.start_runtime_probe,
            )
            if observed is None:
                raise HTTPException(503, RUNTIME_PROBE_BUSY)
            result, inline = observed
        else:
            result, inline = await run_in_threadpool(scoped_call, request, tool, args)
        if tool.mutate_operation is not None:
            # The writer has committed. Reauthorize the status projection in a separate read transaction.
            status_request = StatusRequest(operation_id=result["operation_id"])
            observed = await refresh_operation_status(request, status_request, WAIT_READ_TIMEOUT, details)
            if observed is not None:
                result, inline = observed
        seconds = getattr(args, "wait_seconds", 0)
        if seconds and "operation_id" in result and "status" in result:
            result = await wait_for_result(ctx, request, result, args, details)
    except ValidationError as exc:
        # Validation details can hold whole input objects, including uploaded files.
        errors = [validation_field(issue) for issue in exc.errors(include_input=False)[:12]]
        if name == "upload_artifact" and {"path": ("data_base64",), "type": "string_too_long"} in errors:
            return rejected_tool(request, details, "mcp_tool_rejected", 413, UPLOAD_SIZE_ERROR)
        return rejected_tool(
            request, details, "mcp_tool_invalid", 422, "Invalid tool arguments", fields=errors
        )
    except (HTTPException, DataAccessError) as exc:
        status = exc.status_code if isinstance(exc, HTTPException) else 403
        message = (
            exc.detail if isinstance(exc, HTTPException) else "This integration cannot access that record"
        )
        return rejected_tool(request, details, "mcp_tool_rejected", status, message)
    except OperationalError as exc:
        if not sqlite_busy(exc):
            return failed_tool(request, details, start, exc)
        message = OPERATION_BUSY_MESSAGES.get(name)
        if message is None:
            message = (
                "AI Station is busy. Retry with the same idempotency key"
                if getattr(args, "idempotency_key", None) is not None
                else "AI Station is busy. Retry the request in a moment."
            )
        return rejected_tool(
            request,
            details,
            "mcp_tool_rejected",
            503,
            message,
        )
    except Exception as exc:
        return failed_tool(request, details, start, exc)
    try:
        response = tool_result(result, inline)
        outcome = result_log_fields(name, result)
        # A scoped read can finish after the credential or endpoint policy changes.
        await require_receipt_authority(request)
    except HTTPException as exc:
        return rejected_tool(request, details, "mcp_tool_rejected", exc.status_code, exc.detail)
    except Exception as exc:
        return failed_tool(request, details, start, exc)
    log_call(
        "mcp_tool_completed",
        {
            **details,
            **outcome,
            "elapsed_ms": round((time.monotonic() - start) * 1000),
        },
    )
    return response


def build_server():
    return Server(
        "ai-station",
        version=__version__,
        title="AI Station",
        instructions=(
            "Send natural-language requests once with chat and follow accepted operations with get_status. "
            "For image generation, do not add a render model unless the user requested one. "
            "Use list_image_generation_models for exact choices. "
            "Respect terminal errors; do not retry by guessing model names."
        ),
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda _name: None,  # Validate arguments in the account-aware callback.
    )
