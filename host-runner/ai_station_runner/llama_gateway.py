"""Track bounded inference on a confirmed station-owned llama.cpp runtime."""

import asyncio
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import anyio
import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ai_station_runner.llama_inference import (
    check_context,
    completion_events,
    completion_json,
    payload_for,
    slot_status,
)
from ai_station_runner.unix_sockets import unix_address

_DONE = b"data: [DONE]\n\n"
_FAILURE = b'data: {"error":{"message":"Local inference ended before completion","type":"server_error","code":"inference_interrupted","param":null}}\n\n'
_ACTIVE_TASKS: set[asyncio.Task] = set()


@contextmanager
def slot_lock(folder: Path):
    fd = os.open(folder / "inference.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(429, "The owned runtime is serving an inference request") from None
        yield
    finally:
        os.close(fd)


def observation(folder):
    fd = os.open(folder / "inference.json", os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as source:
        return json.loads(source.read(1024))


def record(folder, request_id, state):
    # The containing slot lock serializes writers, and readers see the old
    # or new complete receipt. Only lifecycle metadata reaches the filesystem.
    target = folder / "inference.json"
    temporary = folder / "inference.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"id": str(request_id), "state": state}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(target)


@contextmanager
def private_client(instance_id):
    from ai_station_runner.llama_runtime import socket_path

    with unix_address(socket_path(instance_id)) as address:
        yield httpx.AsyncClient(
            base_url="http://llama",
            transport=httpx.AsyncHTTPTransport(uds=address),
            timeout=httpx.Timeout(120, connect=5),
            trust_env=False,
            follow_redirects=False,
        )


def live_manifest(instance_id):
    from ai_station_runner.llama_runtime import inspected, manifest

    owned = manifest(instance_id)
    if not (owned.get("request") or {}).get("managed_inference") or owned.get("desired") != "running":
        raise HTTPException(409, "The runtime was not prepared for managed inference")
    container = inspected(owned)
    if container is None or container["State"].get("Running") is not True:
        raise HTTPException(503, "The owned inference runtime is no longer running")
    return owned


async def receipt(instance_id, request_id, deadline=None):
    from ai_station_runner.llama_runtime import directory, inspected, manifest

    folder = directory(instance_id)
    try:
        with slot_lock(folder):
            owned = await run_in_threadpool(manifest, instance_id)
            if (owned.get("request") or {}).get("managed_inference") is not True:
                raise HTTPException(409, "The runtime was not prepared for managed inference")
            container = await run_in_threadpool(inspected, owned)
            if container is None or container["State"].get("Running") is False:
                return {"state": "gone"}
            try:
                result = observation(folder)
            except FileNotFoundError:
                result = {}
            state = result.get("state") if result.get("id") == str(request_id) else None
            if state in {"finished", "not_started"}:
                return {"state": state}
            if deadline is not None and deadline <= datetime.now(UTC):
                # No late dispatch can pass the same slot lock and its
                # deadline check after this observation.
                with private_client(instance_id) as client:
                    async with client, asyncio.timeout(2):
                        if not (await slot_status(client))["is_processing"]:
                            return {"state": "idle"}
            return {"state": state or "unknown"}
    except HTTPException as error:
        if error.status_code == 429:
            return {"state": "active"}
        raise


async def _produce(instance_id, body, send, ready):
    from ai_station_runner.llama_runtime import directory

    folder = directory(instance_id)
    started = False
    result = None
    final_record = None
    disconnected = False

    async def put(data):
        nonlocal disconnected
        if not disconnected:
            try:
                with anyio.fail_after(10):
                    await send.send(data)
            except (anyio.BrokenResourceError, anyio.ClosedResourceError, TimeoutError):
                disconnected = True
                await send.aclose()

    try:
        seconds = (body.deadline - datetime.now(UTC)).total_seconds()
        if not 0 < seconds <= 900:
            raise HTTPException(409, "The inference dispatch deadline is no longer valid")
        with slot_lock(folder), private_client(instance_id) as client:
            try:
                seconds = (body.deadline - datetime.now(UTC)).total_seconds()
                if seconds <= 0:
                    raise HTTPException(409, "The inference dispatch deadline is no longer valid")
                async with client, asyncio.timeout(seconds):
                    owned = await run_in_threadpool(live_manifest, instance_id)
                    if body.request.has_images and not owned.get("projector"):
                        raise HTTPException(400, "The selected endpoint does not accept images")
                    record(folder, body.request_id, "preparing")
                    payload = payload_for(instance_id, body)
                    await check_context(client, payload, body.context_size)
                    started = True
                    record(folder, body.request_id, "active")
                    async with client.stream("POST", "/v1/chat/completions", json=payload) as upstream:
                        upstream.raise_for_status()
                        if body.request.stream:
                            if "text/event-stream" not in upstream.headers.get("content-type", ""):
                                raise ValueError("Invalid response mode")
                            ready.set_result(None)
                            async for data in completion_events(upstream, body.request.model):
                                if data == _DONE:
                                    final_record = data
                                else:
                                    await put(data)
                        else:
                            result = await completion_json(upstream, body.request.model)
                    if (await slot_status(client))["is_processing"]:
                        raise ValueError("Runtime did not acknowledge completion")
                    record(folder, body.request_id, "finished")
            except Exception:
                # After sending an upstream request, a broken connection is
                # not proof that the decoder has stopped. Preserve the lease.
                record(folder, body.request_id, "unconfirmed" if started else "not_started")
                raise
        if body.request.stream:
            if final_record is not None:
                await put(final_record)
        else:
            ready.set_result(result)
    except (HTTPException, httpx.HTTPError, TimeoutError, ValueError, RecursionError, OSError) as exc:
        if ready.done():
            await put(_FAILURE)
        elif isinstance(exc, HTTPException):
            ready.set_result(exc)
        elif isinstance(exc, TimeoutError):
            ready.set_result(HTTPException(504, "The local inference deadline elapsed"))
        else:
            ready.set_result(HTTPException(502, "The owned runtime could not complete inference"))
    finally:
        await send.aclose()


async def complete(instance_id, body):
    """Continue draining on disconnect only until the original request deadline."""
    send, receive = anyio.create_memory_object_stream[bytes](4)
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(_produce(instance_id, body, send, ready))
    _ACTIVE_TASKS.add(task)

    def completed(job):
        _ACTIVE_TASKS.discard(job)
        if not job.cancelled() and job.exception() is not None and not ready.done():
            ready.set_result(HTTPException(502, "The owned runtime could not complete inference"))

    task.add_done_callback(completed)
    try:
        result = await asyncio.shield(ready)
    except BaseException:
        await receive.aclose()
        raise
    if isinstance(result, HTTPException):
        await receive.aclose()
        raise result
    if not body.request.stream:
        await receive.aclose()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def forward():
        async with receive:
            async for data in receive:
                yield data

    return StreamingResponse(forward(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})
