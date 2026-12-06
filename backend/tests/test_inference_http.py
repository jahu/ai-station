import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from ai_station_runner.inference_contract import ChatCompletion
from app import inference_admission, inference_http, inference_runtime, inference_service
from app.db import control_session_factory
from app.dependencies import depend_on
from app.engine import tick
from app.executors import EXECUTORS
from app.llama import evict_idle_models
from app.models import InferenceRequest, Run, RuntimeInstance
from app.runner_client import RunnerClient
from app.runs import create_run, create_task, transition
from app.state import RunStatus
from sqlalchemy import select
from test_inference_settings import (  # noqa: F401
    CREDENTIALS,
    ENDPOINTS,
    SETTINGS,
    configuration,
    create,
    model_id,
)
from test_mcp_credentials import PASSWORD, browser

COMPLETIONS = "/v1/chat/completions"
MODEL = "fixture-native"
BODY = {"model": MODEL, "messages": [{"role": "user", "content": "synthetic input for the native protocol"}]}


@pytest.fixture
def local_runtime(monkeypatch, model_id):  # noqa: F811
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    endpoint = create(station, model_id, MODEL)
    token = (
        station.post(CREDENTIALS, json={"name": "Fixture SDK", "endpoint_ids": [endpoint["id"]]})
        .raise_for_status()
        .json()["token"]
    )
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    observed = {"loads": [], "completion": []}
    hardware = {
        "host": {"system": "Linux"},
        "gpus": [
            {"uuid": "GPU-abc123", "index": 9, "memory_total_mib": 6144, "memory_used_mib": 256},
            {"uuid": "GPU-another", "index": 2, "memory_total_mib": 8192, "memory_used_mib": 512},
        ],
    }
    proof = {
        "present": True,
        "matches_observation": True,
        "context_profile": {
            "source": "gguf_header",
            "trained_context": 8192,
            "q8_kv_bytes_per_token": 32768,
            "state_reserve_mib": 0,
        },
    }
    monkeypatch.setattr(RunnerClient, "verify_model", lambda self, body: proof)
    monkeypatch.setattr(RunnerClient, "hardware", lambda self: hardware)

    def start(_, body):
        observed["loads"].append(body)
        return {
            "status": "ready",
            "alive": True,
            "gpus": body["gpus"],
            "n_ctx": body["context_size"],
            "n_ctx_train": 8192,
        }

    monkeypatch.setattr(RunnerClient, "load_llama", start)

    def completion(request):
        assert request.url.path.endswith("/inference/chat")
        body = json.loads(request.content)
        observed["completion"].append(body)
        request_body = body["request"]
        response = {
            "id": "chatcmpl-fixture",
            "object": "chat.completion",
            "created": 123,
            "model": request_body["model"],
            "choices": [{"index": 0, "message": {"content": "Local answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 3, "total_tokens": 18},
        }
        if not request_body["stream"]:
            return httpx.Response(200, json=response)
        event = {
            **response,
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": "Local answer"}, "finish_reason": "stop"}],
        }
        return httpx.Response(
            200,
            content=("data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n").encode(),
            headers={"content-type": "text/event-stream"},
        )

    monkeypatch.setattr(
        inference_service,
        "transport",
        lambda _: httpx.AsyncClient(base_url="http://runner", transport=httpx.MockTransport(completion)),
    )
    return {"Authorization": f"Bearer {token}"}, observed


def test_standard_wire_requests_lazy_load_and_reuse_one_runtime(local_runtime):
    headers, observed = local_runtime

    def request():
        return browser().post(COMPLETIONS, json=BODY, headers=headers)

    with ThreadPoolExecutor(max_workers=1) as pool:
        completion = pool.submit(request)
        until = time.monotonic() + 10
        while not completion.done() and time.monotonic() < until and not observed["loads"]:
            with control_session_factory()() as session:
                tick(session, "inference-fixture")
            time.sleep(0.03)
        result = completion.result(timeout=10)
    assert result.status_code == 200, result.text
    assert result.json()["choices"][0]["message"]["content"] == "Local answer"
    loaded = observed["loads"]
    assert len(loaded) == 1
    assert loaded[0]["gpus"] == [9] and loaded[0]["gpu_identities"] == ["GPU-abc123"]
    assert loaded[0]["managed_inference"] is True
    second = browser().post(COMPLETIONS, json={**BODY, "stream": True}, headers=headers)
    assert second.status_code == 200, second.text
    assert second.text.endswith("data: [DONE]\n\n")
    assert len(observed["loads"]) == 1 and len(observed["completion"]) == 2
    with control_session_factory()() as session:
        tickets = list(session.scalars(select(InferenceRequest).order_by(InferenceRequest.created_at)))
        assert [row.state for row in tickets] == ["succeeded", "succeeded"]
        assert tickets[0].runtime_id == tickets[1].runtime_id == loaded[0]["instance_id"]
        assert tickets[0].statistics["prompt_tokens"] == 15
        assert tickets[0].statistics["load_seconds"] >= 0
        assert "load_seconds" not in tickets[1].statistics
        load = session.scalar(select(Run).where(Run.executor_type == "llama_load"))
        assert BODY["messages"][0]["content"] not in json.dumps(load.parameters)
        assert not admission_contains_messages(tickets)


def test_incompatible_profiles_keep_disjoint_resident_runtimes(local_runtime, model_id, monkeypatch):  # noqa: F811
    headers, observed = local_runtime
    station = browser()
    station.post("/api/operator-auth/login", json={"password": PASSWORD}).raise_for_status()
    other = (
        station.post(
            ENDPOINTS,
            json=configuration(
                model_id,
                alias="larger-context",
                profile={"kind": "chat", "context_size": 8192, "device_identities": ["GPU-another"]},
            ),
        )
        .raise_for_status()
        .json()
    )
    other_token = (
        station.post(CREDENTIALS, json={"name": "Independent alias", "endpoint_ids": [other["id"]]})
        .raise_for_status()
        .json()["token"]
    )

    def enqueue(alias, token):
        request = ChatCompletion.model_validate({**BODY, "model": alias})
        request_id, identity, _, expected_model = inference_service.register(token, False, request)
        return request_id, identity, expected_model

    def advance(ticket, token):
        request_id, identity, expected_model = ticket
        return inference_runtime.advance(
            identity, request_id, token, accounts_active=False, expected_model=expected_model
        )[0]

    first_token = headers["Authorization"].removeprefix("Bearer ")
    first = enqueue(MODEL, first_token)
    assert advance(first, first_token) is None
    with control_session_factory()() as session:
        tick(session, "inference-fixture")
    original = advance(first, first_token)
    assert original is not None

    second = enqueue(other["alias"], other_token)
    assert advance(second, other_token) is None
    with control_session_factory()() as session:
        tick(session, "inference-fixture")
    concurrent = advance(second, other_token)
    assert concurrent is not None
    assert concurrent.id != original.id
    assert [load["gpus"] for load in observed["loads"]] == [[9], [2]]
    with control_session_factory()() as session:
        assert session.get(RuntimeInstance, original.id).status == "ready"
        assert not session.scalar(select(Run).where(Run.executor_type == "llama_stop"))

        inference_admission.finish(session, first[0], "succeeded", confirmed=True)
        inference_admission.finish(session, second[0], "succeeded", confirmed=True)
        task = create_task(
            session, title="Media with dependent reply", prompt="", capability="image.generate"
        )
        media = create_run(
            session, task, run_type="image", capability="image.generate", executor_type="test_disjoint_media"
        )
        consumer = create_run(
            session,
            task,
            run_type="chat",
            capability="chat.completion",
            executor_type="test_disjoint_consumer",
            parameters={"model": f"llamacpp:{first[2].file_id}", "endpoint": f"llamacpp:{original.id}"},
        )
        depend_on(session, consumer, media)
        assert evict_idle_models(session, media, [9], desired={9})
        session.commit()
        consumer_id = consumer.id

    monkeypatch.setattr(RunnerClient, "stop_llama", lambda *_: {"status": "stopped", "alive": False})

    class Success:
        def execute(self, session, run):
            for state in (RunStatus.PREPARING, RunStatus.RUNNING, RunStatus.SUCCEEDED):
                transition(session, run, state, event_type="test.completed")

    executors = {**EXECUTORS, "test_disjoint_media": Success(), "test_disjoint_consumer": Success()}
    for _ in range(8):
        with control_session_factory()() as session:
            if tick(session, "inference-fixture", executors=executors) is None:
                break
    with control_session_factory()() as session:
        assert session.get(Run, consumer_id).status == "succeeded"
        assert session.get(RuntimeInstance, concurrent.id).status == "ready"
        assert [load["gpus"] for load in observed["loads"]] == [[9], [2], [9]]


def admission_contains_messages(tickets):
    return any(BODY["messages"][0]["content"] in json.dumps(row.statistics) for row in tickets)


def test_invalid_or_unauthorized_requests_do_not_queue(local_runtime):
    headers, observed = local_runtime
    client = browser()
    response = client.post(COMPLETIONS, json=BODY)
    assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_api_key"
    response = client.post(COMPLETIONS, json={**BODY, "model": "unguessed-alias"}, headers=headers)
    assert response.status_code == 404
    response = client.post(COMPLETIONS, json={**BODY, "store": True}, headers=headers)
    assert response.status_code == 400
    assert BODY["messages"][0]["content"] not in response.text
    response = client.post(COMPLETIONS, json={**BODY, "max_tokens": 9999}, headers=headers)
    assert response.status_code == 400 and response.json()["error"]["code"] == "max_tokens"
    with control_session_factory()() as session:
        assert not session.scalars(select(InferenceRequest)).all()
    assert observed == {"loads": [], "completion": []}


def test_saturated_http_body_admission_never_queues_model_work(local_runtime, monkeypatch):
    from threading import BoundedSemaphore

    headers, observed = local_runtime
    reader = BoundedSemaphore(1)
    monkeypatch.setattr(inference_http, "BODY_READERS", reader)
    assert reader.acquire(blocking=False)
    try:
        response = browser().post(COMPLETIONS, json=BODY, headers=headers)
    finally:
        reader.release()
    assert response.status_code == 429
    assert response.headers["retry-after"] == "1"
    assert response.json()["error"]["code"] == "ingress_busy"
    assert observed == {"loads": [], "completion": []}


def test_partial_stream_failure_retains_the_slot_without_replaying(local_runtime, monkeypatch):
    headers, observed = local_runtime
    with ThreadPoolExecutor(max_workers=1) as pool:
        warming = pool.submit(lambda: browser().post(COMPLETIONS, json=BODY, headers=headers))
        until = time.monotonic() + 10
        while not warming.done() and time.monotonic() < until and not observed["loads"]:
            with control_session_factory()() as session:
                tick(session, "inference-fixture")
            time.sleep(0.03)
        assert warming.result(timeout=10).status_code == 200
    calls = []

    def partial(request):
        calls.append(request.url.path)
        # Valid content precedes a dropped upstream connection with no terminal event.
        event = {"choices": [{"delta": {"content": "Partial reply"}}]}
        return httpx.Response(
            200, content=f"data: {json.dumps(event)}\n\n", headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(
        inference_service,
        "transport",
        lambda _: httpx.AsyncClient(base_url="http://runner", transport=httpx.MockTransport(partial)),
    )
    monkeypatch.setattr(RunnerClient, "request", lambda *_: {"state": "active"})
    result = browser().post(COMPLETIONS, json={**BODY, "stream": True}, headers=headers)
    assert result.status_code == 200
    assert "Partial reply" in result.text and "inference_interrupted" in result.text
    assert "[DONE]" not in result.text and len(calls) == 1
    with control_session_factory()() as session:
        row = session.get(InferenceRequest, result.headers["x-request-id"])
        assert row.state == "draining" and row.error_code == "inference_interrupted"


def test_confirmed_runtime_crash_allows_immediate_lazy_reload(local_runtime, monkeypatch):
    from app.resources import active_locks

    headers, observed = local_runtime
    token = headers["Authorization"].removeprefix("Bearer ")

    def claim():
        request = ChatCompletion.model_validate(BODY)
        request_id, identity, _, model = inference_service.register(token, False, request)
        args = {"accounts_active": False, "expected_model": model}
        assert inference_runtime.advance(identity, request_id, token, **args)[0] is None
        with control_session_factory()() as session:
            tick(session, "inference-fixture")
        admitted, _ = inference_runtime.advance(identity, request_id, token, **args)
        assert admitted is not None
        return request_id, admitted.id

    request_id, runtime_id = claim()
    monkeypatch.setattr(RunnerClient, "request", lambda *_: {"state": "gone"})
    inference_service.finish(request_id, runtime_id, "failed", code="inference_interrupted")
    with control_session_factory()() as session:
        assert session.get(InferenceRequest, request_id).state == "failed"
        assert session.get(RuntimeInstance, runtime_id).status == "failed"
        assert not active_locks(session)
    _, replacement = claim()
    assert replacement != runtime_id
    assert len(observed["loads"]) == 2


def test_concurrent_cold_requests_coalesce_one_native_load(local_runtime):
    headers, observed = local_runtime
    from time import monotonic

    def start(index):
        content = f"Synthetic cold request {index}"
        return browser().post(
            COMPLETIONS, json={**BODY, "messages": [{"role": "user", "content": content}]}, headers=headers
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(start, index) for index in range(2)]
        until = monotonic() + 10
        while monotonic() < until:
            with control_session_factory()() as session:
                rows = list(session.scalars(select(InferenceRequest)))
                if len(rows) == 2:
                    assert all(row.state == "queued" for row in rows)
                    break
            time.sleep(0.03)
        else:
            pytest.fail("Expected two durable requests before starting the model")
        with control_session_factory()() as session:
            started = False
            until = monotonic() + 10
            while not started and monotonic() < until:
                started = tick(session, "cold-inference-fixture") is not None
                if not started:
                    time.sleep(0.05)
            assert started
        assert [request.result(timeout=12).status_code for request in requests] == [200, 200]
    assert len(observed["loads"]) == 1 and len(observed["completion"]) == 2


def test_occupied_devices_time_out_without_touching_running_media(local_runtime):
    from app.models import InferenceEndpoint
    from app.resources import active_locks, reserve_gpu_bundle
    from app.runs import create_run, create_task

    headers, observed = local_runtime
    with control_session_factory()() as session:
        endpoint = session.scalar(select(InferenceEndpoint).where(InferenceEndpoint.alias == MODEL))
        endpoint.configuration = {
            **endpoint.configuration,
            "queue": {**endpoint.configuration["queue"], "wait_seconds": 1},
        }
        task = create_task(session, title="Fixture video", prompt="fixture", capability="video.generate")
        media = create_run(
            session,
            task,
            run_type="video",
            capability="video.generate",
            executor_type="video-fixture",
            execution_target="host",
            requested_gpu="auto",
        )
        media.status = "running"
        assert reserve_gpu_bundle(session, media, [2, 9], 2) is not None
        media_id = media.id
        session.commit()
    result = browser().post(COMPLETIONS, json=BODY, headers=headers)
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "queue_timeout"
    with control_session_factory()() as session:
        media = session.get(Run, media_id)
        assert media.status == "running" and media.cancellation_requested_at is None
        assert active_locks(session) >= {"gpu:2", "gpu:9"}
        assert session.scalar(select(InferenceRequest)).state == "failed"
        assert observed == {"loads": [], "completion": []}
