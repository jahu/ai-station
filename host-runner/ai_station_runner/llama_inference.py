"""Wire adapter for the owned, private llama.cpp socket."""

import json

import httpx
from fastapi import HTTPException

from ai_station_runner.inference_contract import NamedTool, OwnedCompletion

MAX_RESPONSE_BYTES = 8 * 1024**2
MAX_EVENT_BYTES = 1024**2
FINISH_REASONS = {"stop", "length", "tool_calls"}


def payload_for(instance_id, body: OwnedCompletion):
    request = body.request
    payload = request.model_dump(
        mode="json",
        exclude_none=True,
        by_alias=True,
        exclude={"max_completion_tokens", "reasoning_effort", "store"},
    )
    payload.update(model=str(instance_id), max_tokens=body.output_limit, cache_prompt=False)
    if isinstance(request.tool_choice, NamedTool):
        # The pinned native server accepts a string tool choice. Restrict its
        # required set to the one function the caller explicitly selected.
        payload["tools"] = [
            tool for tool in payload["tools"] if tool["function"]["name"] == request.tool_choice.function.name
        ]
        payload["tool_choice"] = "required"
    if request.reasoning_effort is not None:
        payload.update(
            chat_template_kwargs={"enable_thinking": bool(request.reasoning_budget)},
            reasoning_format="deepseek",
            reasoning_budget_tokens=request.reasoning_budget,
        )
        if request.reasoning_effort == "none":
            payload["reasoning_effort"] = "none"
    return payload


async def _json(response, limit):
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        body.extend(chunk)
        if len(body) > limit:
            raise ValueError("Runtime response exceeded the size limit")
    return json.loads(body)


async def json_request(client, method, path, *, payload=None, limit=65536):
    async with client.stream(method, path, json=payload) as response:
        response.raise_for_status()
        return await _json(response, limit)


async def slot_status(client):
    try:
        slots = await json_request(client, "GET", "/slots")
        if (
            not isinstance(slots, list)
            or len(slots) != 1
            or not isinstance(slots[0], dict)
            or type(slots[0].get("n_ctx")) is not int
            or type(slots[0].get("is_processing")) is not bool
        ):
            raise ValueError
        return slots[0]
    except (httpx.HTTPError, ValueError, RecursionError):
        raise HTTPException(503, "The owned runtime slot could not be inspected") from None


async def check_context(client, payload, expected_context):
    slot = await slot_status(client)
    if slot["is_processing"]:
        raise HTTPException(429, "The owned runtime slot is still processing")
    if slot["n_ctx"] != expected_context:
        raise HTTPException(409, "The runtime context does not match the admitted model configuration")
    try:
        counted = await json_request(client, "POST", "/v1/chat/completions/input_tokens", payload=payload)
    except httpx.HTTPStatusError as error:
        if error.response.status_code in {400, 422, 500}:
            raise HTTPException(400, "The local model template could not accept this request") from None
        raise HTTPException(502, "The local runtime cannot count this request's input tokens") from None
    except (httpx.HTTPError, ValueError, RecursionError):
        raise HTTPException(502, "The local runtime could not count input tokens") from None
    tokens = counted.get("input_tokens") if isinstance(counted, dict) else None
    if type(tokens) is not int or tokens < 0:
        raise HTTPException(502, "The local runtime returned an invalid token count")
    if tokens + payload["max_tokens"] > expected_context:
        raise HTTPException(400, "The messages, tools and requested output exceed this model's context")
    return tokens


def completion_object(data, alias, *, stream):
    object_type = "chat.completion.chunk" if stream else "chat.completion"
    if (
        not isinstance(data, dict)
        or data.get("object") != object_type
        or not isinstance(data.get("id"), str)
        or type(data.get("created")) is not int
        or not isinstance(data.get("choices"), list)
        or len(data["choices"]) > 1
        or not stream
        and len(data["choices"]) != 1
        or "error" in data
    ):
        raise ValueError("Invalid local completion object")
    allowed = {"object", "id", "created", "choices", "usage", "system_fingerprint"}
    result = {key: value for key, value in data.items() if key in allowed}
    result["model"] = alias
    finished = False
    if result["choices"]:
        row = result["choices"][0]
        if not isinstance(row, dict) or row.get("index") != 0:
            raise ValueError("Invalid local completion choice")
        part = row.get("delta" if stream else "message")
        if not isinstance(part, dict):
            raise ValueError("Invalid local completion message")
        reason = row.get("finish_reason")
        if reason is not None and (not isinstance(reason, str) or reason not in FINISH_REASONS):
            raise ValueError("Invalid completion finish reason")
        finished = reason is not None
    if not stream and not finished:
        raise ValueError("The runtime returned an incomplete response")
    return result, finished


async def completion_json(response, alias):
    return completion_object(await _json(response, MAX_RESPONSE_BYTES), alias, stream=False)[0]


async def completion_events(response, alias):
    """Bound lines explicitly, validate the terminal protocol, and pass native deltas."""
    pending = bytearray()
    total = 0
    finished = False
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ValueError("Runtime stream exceeded the size limit")
        pending.extend(chunk)
        while (end := pending.find(b"\n")) != -1:
            if end > MAX_EVENT_BYTES:
                raise ValueError("Runtime stream event exceeded the size limit")
            record = bytes(pending[:end]).rstrip(b"\r")
            del pending[: end + 1]
            if not record.startswith(b"data:"):
                continue
            line = record[5:].strip()
            if line == b"[DONE]":
                if not finished:
                    raise ValueError("Runtime stream ended without a final choice")
                yield b"data: [DONE]\n\n"
                return
            data, terminal = completion_object(json.loads(line), alias, stream=True)
            finished |= terminal
            yield b"data: " + json.dumps(data, ensure_ascii=False, allow_nan=False).encode() + b"\n\n"
        if len(pending) > MAX_EVENT_BYTES:
            raise ValueError("Runtime stream event exceeded the size limit")
    raise ValueError("Runtime stream ended before completion")
