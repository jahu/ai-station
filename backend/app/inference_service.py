"""Synchronous-client inference over the station's durable runtime authority."""

import asyncio
import json
from time import monotonic
from uuid import UUID

import anyio
import httpx
from ai_station_runner.inference_contract import MIN_FINAL_TOKENS, ChatCompletion, OwnedCompletion
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from app import inference_admission as admission
from app import inference_credentials as credentials
from app import inference_runtime
from app.config import get_settings
from app.db import control_session_factory, utcnow
from app.models import InferenceRequest
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable

_MAX_RESPONSE_BYTES = 8 * 1024**2
_MAX_EVENT_BYTES = 1024**2
_DRAINED = {"finished", "not_started", "gone"}
_STREAM_FAILURE = b'data: {"error":{"message":"Local inference ended before completion","type":"server_error","code":"inference_interrupted","param":null}}\n\n'


def register(token, accounts_active, request: ChatCompletion):
    with control_session_factory()() as session:
        identity = credentials.authenticate(session, token, accounts_active=accounts_active)
        if identity is None:
            raise admission.AdmissionError(
                401, "invalid_api_key", "An active inference credential is required"
            )
        row, config = admission.admit(session, identity, request.model, "chat")
        maximum = config.profile.max_output_tokens
        if request.output_limit is not None and request.output_limit > maximum:
            raise admission.AdmissionError(
                400,
                "max_tokens",
                f"This alias allows at most {maximum} output tokens. Lower the request limit or edit the endpoint.",
            )
        limit = request.output_limit or maximum
        if request.reasoning_budget and limit < request.reasoning_budget + MIN_FINAL_TOKENS:
            raise admission.AdmissionError(
                400,
                "reasoning_output_limit",
                "Increase output tokens or lower reasoning effort to leave room for an answer.",
            )
        if request.has_images and not config.profile.vision:
            raise admission.AdmissionError(400, "unsupported_modality", "This alias does not accept images")
        expected_model = inference_runtime.local_model(session, config)
        session.commit()
        return row.id, identity, limit, expected_model


def finish(request_id, runtime_id, state, *, confirmed=False, code=None, statistics=None):
    native_state = None
    if runtime_id and not confirmed:
        runner = RunnerClient(timeout=3)
        try:
            proof = runner.request("GET", f"/v1/llama/{runtime_id}/inference/{request_id}")
            native_state = proof.get("state")
            confirmed = native_state in _DRAINED
        except (RunnerUnavailable, RunnerError):
            pass
    with control_session_factory()() as session:
        row = session.get(InferenceRequest, request_id)
        if row is not None:
            if native_state == "gone":
                from app.inference_recovery import confirm_gone_runtime

                confirm_gone_runtime(session, row, runtime_id)
            if statistics:
                row.statistics = {**row.statistics, **statistics}
        admission.finish(session, request_id, state, confirmed=confirmed, code=code)
        session.commit()


def transport(timeout):
    return httpx.AsyncClient(
        base_url="http://runner",
        transport=httpx.AsyncHTTPTransport(uds=get_settings().runner_socket),
        timeout=httpx.Timeout(timeout, connect=5),
        trust_env=False,
        follow_redirects=False,
    )


async def wait_runtime(incoming, token, accounts_active, request_id, identity, expected_model):
    verified = None
    while not await incoming.is_disconnected():
        result, verified = await run_in_threadpool(
            inference_runtime.advance,
            identity,
            request_id,
            token,
            accounts_active=accounts_active,
            expected_model=expected_model,
            verified=verified,
        )
        if result is not None:
            return result
        await asyncio.sleep(0.6)
    raise admission.AdmissionError(499, "request_canceled", "The inference client disconnected")


async def while_connected(incoming, operation):
    task = asyncio.create_task(operation)
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=0.1)
            if not done and await incoming.is_disconnected():
                raise admission.AdmissionError(499, "request_canceled", "The inference client disconnected")
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            with anyio.CancelScope(shield=True):
                (result,) = await asyncio.gather(task, return_exceptions=True)
                if isinstance(result, httpx.Response):
                    await result.aclose()


def upstream_error(status_code):
    if status_code in {400, 422}:
        return admission.AdmissionError(
            400,
            "context_or_template_error",
            "The local model rejected the context or request options. Check the alias limits and model capabilities.",
        )
    if status_code == 429:
        return admission.AdmissionError(429, "runtime_busy", "The owned runtime slot is still processing")
    if status_code == 504:
        return admission.AdmissionError(504, "inference_timeout", "The local inference deadline elapsed")
    return admission.AdmissionError(
        503,
        "runtime_unavailable",
        "The owned runtime could not serve inference. Inspect its status in Settings.",
    )


async def json_response(upstream):
    buffer = bytearray()
    async for chunk in upstream.aiter_bytes():
        buffer.extend(chunk)
        if len(buffer) > _MAX_RESPONSE_BYTES:
            raise ValueError("Completion exceeded the response limit")
    data = json.loads(buffer)
    if not isinstance(data, dict) or data.get("object") != "chat.completion":
        raise ValueError("The Runner returned an invalid completion")
    return data


def usage_of(data):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return {}
    return {
        name: usage[name]
        for name in ("prompt_tokens", "completion_tokens", "total_tokens")
        if type(usage.get(name)) is int and usage[name] >= 0
    }


class CompletionStream(StreamingResponse):
    """Own the private stream even if ASGI disconnects before the first event."""

    def __init__(self, *, client, upstream, request_id, runtime_id, started, headers):
        self.client = client
        self.upstream = upstream
        self.request_id = request_id
        self.runtime_id = runtime_id
        self.started = started
        self.finished = False
        self.reason = "client_disconnected"
        self.statistics = {}
        super().__init__(
            self.events(), media_type="text/event-stream", headers={**headers, "X-Accel-Buffering": "no"}
        )

    async def events(self):
        buffer = bytearray()
        try:
            async for chunk in self.upstream.aiter_bytes():
                buffer.extend(chunk)
                while (separator := buffer.find(b"\n\n")) != -1:
                    if separator > _MAX_EVENT_BYTES:
                        raise ValueError("Runner event exceeded the size limit")
                    frame = bytes(buffer[:separator])
                    del buffer[: separator + 2]
                    if not frame.startswith(b"data: "):
                        continue
                    payload = frame[6:]
                    if payload == b"[DONE]":
                        self.statistics["inference_seconds"] = round(monotonic() - self.started, 3)
                        await run_in_threadpool(
                            finish,
                            self.request_id,
                            self.runtime_id,
                            "succeeded",
                            confirmed=True,
                            statistics=self.statistics,
                        )
                        self.finished = True
                        yield frame + b"\n\n"
                        return
                    data = json.loads(payload)
                    if "error" in data:
                        raise ValueError("Runner stream failed")
                    self.statistics.update(usage_of(data))
                    if "first_output_seconds" not in self.statistics and any(
                        any(
                            (choice.get("delta") or {}).get(key)
                            for key in ("content", "reasoning_content", "tool_calls")
                        )
                        for choice in data.get("choices", [])
                    ):
                        self.statistics["first_output_seconds"] = round(monotonic() - self.started, 3)
                    yield frame + b"\n\n"
                if len(buffer) > _MAX_EVENT_BYTES:
                    raise ValueError("Runner event exceeded the size limit")
            raise ValueError("Runner stream ended early")
        except (httpx.HTTPError, ValueError, RecursionError, TypeError):
            self.reason = "inference_interrupted"
            yield _STREAM_FAILURE

    async def __call__(self, scope, receive, send):
        async def bounded(message):
            with anyio.fail_after(10):
                await send(message)

        try:
            await super().__call__(scope, receive, bounded)
        finally:
            with anyio.CancelScope(shield=True):
                await self.upstream.aclose()
                await self.client.aclose()
                if not self.finished:
                    state = "canceled" if self.reason == "client_disconnected" else "failed"
                    await run_in_threadpool(
                        finish,
                        self.request_id,
                        self.runtime_id,
                        state,
                        code=self.reason,
                        statistics=self.statistics,
                    )


async def complete(incoming, body, token, *, accounts_active, headers):
    request_id, identity, output, expected_model = await run_in_threadpool(
        register, token, accounts_active, body
    )
    headers = {**headers, "X-Request-ID": request_id}
    client = upstream = runtime = None
    handed_off = False
    state, code, confirmed = "canceled", "client_disconnected", False
    statistics = {}
    started = monotonic()
    try:
        runtime = await wait_runtime(incoming, token, accounts_active, request_id, identity, expected_model)
        wait = monotonic() - started
        started = monotonic()
        remaining = (runtime.deadline - utcnow()).total_seconds()
        if remaining <= 0:
            confirmed = True
            raise admission.AdmissionError(504, "inference_timeout", "The local inference deadline elapsed")
        call = OwnedCompletion(
            request_id=UUID(request_id),
            deadline=runtime.deadline,
            request=body,
            context_size=runtime.context_size,
            output_limit=output,
        )
        client = transport(remaining + 2)
        upstream = await while_connected(
            incoming,
            client.send(
                client.build_request(
                    "POST",
                    f"/v1/llama/{runtime.id}/inference/chat",
                    json=call.model_dump(mode="json", by_alias=True),
                ),
                stream=True,
            ),
        )
        if upstream.status_code != 200:
            raise upstream_error(upstream.status_code)
        if body.stream:
            if "text/event-stream" not in upstream.headers.get("content-type", ""):
                raise ValueError("Runner returned an invalid stream")
            response = CompletionStream(
                client=client,
                upstream=upstream,
                request_id=request_id,
                runtime_id=runtime.id,
                started=started,
                headers=headers,
            )
            response.statistics["queue_seconds"] = round(wait, 3)
            handed_off = True
            return response
        result = await while_connected(incoming, json_response(upstream))
        confirmed, state, code = True, "succeeded", None
        statistics.update(
            queue_seconds=round(wait, 3),
            inference_seconds=round(monotonic() - started, 3),
            **usage_of(result),
        )
        return JSONResponse(result, headers=headers)
    except admission.AdmissionError as error:
        state, code = ("canceled" if error.status == 499 else "failed"), error.code
        raise
    except (httpx.HTTPError, ValueError, RecursionError):
        state, code = "failed", "runtime_unavailable"
        raise upstream_error(503) from None
    finally:
        if not handed_off:
            with anyio.CancelScope(shield=True):
                if upstream is not None:
                    await upstream.aclose()
                if client is not None:
                    await client.aclose()
                await run_in_threadpool(
                    finish,
                    request_id,
                    runtime.id if runtime else None,
                    state,
                    code=code,
                    confirmed=confirmed,
                    statistics=statistics,
                )
