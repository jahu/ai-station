"""Registered CPU embeddings via a Run and a private in-memory socket handoff."""

import asyncio
import base64
import json
import os
import socket
import struct
from typing import Annotated, Literal
from uuid import UUID

import anyio
from ai_station_runner.unix_sockets import unix_address
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from app import inference_admission as admission
from app import inference_credentials as credentials
from app.config import get_settings
from app.db import control_session_factory, utcnow
from app.embedding_models import DIMENSION, MAX_CHARACTERS
from app.embedding_process import CpuEmbeddingProcess, EmbeddingStopped, check_running, reserve_cpu
from app.inference_runtime import _owner_session
from app.inference_service import while_connected
from app.models import InferenceRequest, Run
from app.paths import safe_join
from app.registered_embeddings import frozen
from app.resources import release_run_locks
from app.runs import create_run, create_task, request_cancel, transition
from app.state import TERMINAL, RunStatus

BODY_LIMIT = 1024**2
EXECUTOR = "inference_embedding"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CHARACTERS)]


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str = Field(min_length=1, max_length=100)
    input: Text | list[Text] = Field()
    encoding_format: Literal["float", "base64"] = "float"
    dimensions: Literal[384] | None = None

    @property
    def texts(self):
        return [self.input] if isinstance(self.input, str) else self.input

    @property
    def payload(self):
        return json.dumps({"input": self.texts}, ensure_ascii=False).encode() + b"\n"


def _path(request_id):
    return safe_join(get_settings().data_dir, f"runtime/inference/{UUID(request_id)}.sock")


def register(token, accounts_active, body):
    if not 1 <= len(body.texts) <= 16 or len(body.payload) > BODY_LIMIT:
        raise admission.AdmissionError(400, "input_limit", "Use one to sixteen bounded embedding texts")
    with control_session_factory()() as session:
        identity = credentials.authenticate(session, token, accounts_active=accounts_active)
        if identity is None:
            raise admission.AdmissionError(
                401, "invalid_api_key", "An active inference credential is required"
            )
        row, _ = admission.admit(session, identity, body.model, "embedding")
        session.commit()
        return row.id, identity


def enqueue(token, accounts_active, request_id):
    with control_session_factory()() as session:
        current = credentials.authenticate(session, token, accounts_active=accounts_active)
        row = session.get(InferenceRequest, request_id)
        endpoint = admission.check_waiting(session, row, current, now=utcnow())
        try:
            binding = frozen(session, endpoint.model_definition_id)
        except HTTPException:
            raise admission.AdmissionError(
                503, "embedding_model_unavailable", "The installed local encoder needs verification"
            ) from None
        if not admission.claim(session, row, current):
            return None
        with _owner_session(session, current.owner_id) as scoped:
            task = create_task(
                scoped, title="Local embedding request", prompt="", capability="inference.embedding"
            )
            run = create_run(
                scoped,
                task,
                run_type="inference",
                capability="inference.embedding",
                executor_type=EXECUTOR,
                execution_target="container",
                permissions=["filesystem_read"],
                requested_resources={"cpu_threads": 2, "ram_mib": 2048},
                parameters={
                    "request_id": request_id,
                    "embedding_model": binding,
                    "execution_deadline_at": row.expires_at.isoformat(),
                },
            )
            run_id = run.id
        row.statistics = {"worker_run_id": run_id}
        deadline = row.expires_at
        session.commit()
        return run_id, deadline


def settle(request_id, identity, run_id, *, answer=None, failure="client_disconnected"):
    with control_session_factory()() as session:
        if answer is not None:
            row = session.get(InferenceRequest, request_id)
            row.statistics = {**row.statistics, "prompt_tokens": answer["tokens"]}
            admission.finish(session, request_id, "succeeded", confirmed=True)
        else:
            admission.finish(
                session,
                request_id,
                "canceled" if failure == "client_disconnected" else "failed",
                confirmed=run_id is None,
                code=failure,
            )
            if run_id is not None:
                with _owner_session(session, identity.owner_id) as scoped:
                    run = scoped.get(Run, run_id)
                    if run is not None and run.status not in TERMINAL and run.status != "cancel_requested":
                        request_cancel(scoped, run)
        session.commit()


async def _listen(path, payload, result):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    owned_socket = socket.socket(socket.AF_UNIX)
    try:
        with unix_address(path) as address:
            owned_socket.bind(address)
        os.chmod(path, 0o600)
        owned_socket.listen(1)
        owned_socket.setblocking(False)
    except BaseException:
        owned_socket.close()
        raise

    writers = set()

    async def handoff(reader, writer):
        try:
            if result.done() or writers:
                return
            writers.add(writer)
            writer.write(payload)
            await writer.drain()
            data = await reader.readline()
            if not result.done():
                result.set_result(json.loads(data))
        except (OSError, ValueError):
            if not result.done():
                result.set_result(None)
        finally:
            writers.discard(writer)
            writer.close()
            with anyio.CancelScope(shield=True):
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

    server = await asyncio.start_unix_server(handoff, sock=owned_socket, limit=BODY_LIMIT)
    return server, writers


async def complete(incoming, body, token, *, accounts_active, headers):
    request_id, identity = await run_in_threadpool(register, token, accounts_active, body)
    path = _path(request_id)
    result = asyncio.get_running_loop().create_future()
    run_id = answer = server = None
    writers = set()
    failure = "client_disconnected"
    try:
        server, writers = await _listen(path, body.payload, result)
        while not await incoming.is_disconnected():
            slot = await run_in_threadpool(enqueue, token, accounts_active, request_id)
            if slot is not None:
                run_id, deadline = slot
                break
            await asyncio.sleep(0.35)
        if run_id is None:
            raise admission.AdmissionError(499, "request_canceled", "The inference client disconnected")

        async def receive():
            remaining = max(0.0, (deadline - utcnow()).total_seconds())
            return await asyncio.wait_for(asyncio.shield(result), timeout=remaining)

        outcome = await while_connected(incoming, receive())
        if not isinstance(outcome, dict) or not isinstance(outcome.get("vectors"), list):
            raise admission.AdmissionError(
                503, "encoder_unavailable", "The local embedding worker could not complete the request"
            )
        try:
            response = embedding_result(body, outcome)
        except (ValueError, KeyError, TypeError, struct.error):
            raise admission.AdmissionError(
                502, "encoder_protocol_error", "The local encoder returned an invalid response"
            ) from None
        answer = outcome
        return JSONResponse(response, headers={**headers, "X-Request-ID": request_id})
    except admission.AdmissionError as error:
        failure = error.code if error.status != 499 else "client_disconnected"
        raise
    except TimeoutError:
        failure = "embedding_timeout"
        raise admission.AdmissionError(
            504, "embedding_timeout", "The local embedding deadline elapsed"
        ) from None
    except OSError:
        failure = "encoder_unavailable"
        raise admission.AdmissionError(
            503, "encoder_unavailable", "The local embedding worker could not be reached"
        ) from None
    finally:
        with anyio.CancelScope(shield=True):
            if server is not None:
                server.close()
                for writer in tuple(writers):
                    writer.close()
                await server.wait_closed()
                path.unlink(missing_ok=True)
            await run_in_threadpool(settle, request_id, identity, run_id, answer=answer, failure=failure)


def embedding_result(body, answer):
    from app.embeddings import validate_vector

    if (
        len(answer["vectors"]) != len(body.texts)
        or type(answer["tokens"]) is not int
        or answer["tokens"] <= 0
    ):
        raise ValueError("Invalid encoder completion")
    items = []
    for index, vector in enumerate(answer["vectors"]):
        vector = validate_vector(vector)
        if len(vector) != DIMENSION:
            raise ValueError("Invalid encoder vector dimension")
        value = (
            base64.b64encode(struct.pack(f"<{DIMENSION}f", *vector)).decode()
            if body.encoding_format == "base64"
            else vector
        )
        items.append({"embedding": value, "index": index, "object": "embedding"})
    return {
        "object": "list",
        "model": body.model,
        "data": items,
        "usage": {"prompt_tokens": answer["tokens"], "total_tokens": answer["tokens"]},
    }


class InferenceEmbeddingExecutor:
    name = EXECUTOR

    def execute(self, session, run):
        if run.status == "cancel_requested":
            transition(session, run, RunStatus.CANCELED, event_type="run.canceled")
            return "done"
        if not reserve_cpu(session, run):
            return "requeued"
        transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
        transition(session, run, RunStatus.RUNNING, event_type="executor.started")
        session.commit()
        try:
            asyncio.run(self.encode(session, run))
        except EmbeddingStopped:
            session.refresh(run)
            if run.status == "cancel_requested":
                transition(session, run, RunStatus.CANCELED, event_type="run.canceled")
            else:
                raise
        else:
            transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed")
        release_run_locks(session, run.id)
        return "done"

    async def encode(self, session, run):
        path = _path(run.parameters["request_id"])
        with unix_address(path) as address:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(address, limit=BODY_LIMIT), 3
            )
        engine = CpuEmbeddingProcess(session, run, get_settings().data_dir)
        try:
            line = await engine.wait(reader.readline(), seconds=3)
            if not line:
                raise ValueError("The private encoder handoff was closed")
            body = EmbeddingRequest.model_validate({**json.loads(line), "model": "owned-encoder"})
            await engine.open()
            vectors, total = [], 0
            for value in body.texts:
                vector, tokens = await engine.encode_with_usage(value, "passage")
                vectors.append(vector)
                total += tokens
            await engine.close()
            check_running(session, run)
            writer.write(json.dumps({"vectors": vectors, "tokens": total}, allow_nan=False).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            if engine.process is not None and engine.process.returncode is None:
                await engine.close()
