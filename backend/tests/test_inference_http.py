import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from app import inference_http, inference_service
from app.db import control_session_factory
from app.engine import tick
from app.models import InferenceRequest, Run
from app.runner_client import RunnerClient
from sqlalchemy import select
from test_inference_settings import CREDENTIALS, SETTINGS, create, model_id  # noqa: F401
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
        load = session.scalar(select(Run).where(Run.executor_type == "llama_load"))
        assert BODY["messages"][0]["content"] not in json.dumps(load.parameters)
        assert not admission_contains_messages(tickets)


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
