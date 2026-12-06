import base64
import json
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from app import inference_embedding, inference_endpoints
from app.db import control_session_factory
from app.engine import tick
from app.models import InferenceRequest, ModelDefinition, Run, Task
from sqlalchemy import select
from test_inference_settings import CREDENTIALS, ENDPOINTS, SETTINGS
from test_mcp_credentials import PASSWORD, browser

ALIAS = "local-encoder"
PATH = "/v1/embeddings"


def test_embeddings_work_through_a_private_handoff_and_retain_no_input(monkeypatch, tmp_path):
    from app.config import get_settings

    with control_session_factory()() as session:
        definition = ModelDefinition(name="Fixture encoder", category="other")
        session.add(definition)
        session.commit()
        definition_id = definition.id

    monkeypatch.setattr(inference_endpoints, "freeze_embedding", lambda *_: {"identity": "fixture"})
    monkeypatch.setattr(inference_embedding, "frozen", lambda *_: {"identity": "fixture"})
    monkeypatch.setattr("app.control_memory.available_mib", lambda: 8192)
    seen = []

    class Encoder:
        process = None

        def __init__(self, _session, _run, _root):
            pass

        async def open(self):
            pass

        async def wait(self, operation, *, seconds):
            return await operation

        async def encode_with_usage(self, text, kind):
            seen.append((text, kind))
            return [1.0, *([0.0] * 383)], 5

        async def close(self):
            pass

    monkeypatch.setattr(inference_embedding, "CpuEmbeddingProcess", Encoder)
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    endpoint = (
        station.post(
            ENDPOINTS,
            json={
                "alias": ALIAS,
                "name": "Encoder",
                "enabled": True,
                "model_definition_id": definition_id,
                "profile": {"kind": "embedding"},
            },
        )
        .raise_for_status()
        .json()
    )
    token = (
        station.post(CREDENTIALS, json={"name": "Encoder fixture", "endpoint_ids": [endpoint["id"]]})
        .raise_for_status()
        .json()["token"]
    )
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    headers = {"Authorization": f"Bearer {token}"}
    assert browser().post(PATH, headers=headers, json={"model": ALIAS, "input": [[1, 2]]}).status_code == 400
    assert (
        browser().post(PATH, headers=headers, json={"model": ALIAS, "input": ["x"] * 17}).status_code == 400
    )
    text = "Private synthetic text for an embedding"
    body = {"model": ALIAS, "input": [text], "encoding_format": "base64"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: browser().post(PATH, headers=headers, json=body))
        until = time.monotonic() + 10
        while not future.done() and time.monotonic() < until:
            with control_session_factory()() as session:
                tick(session, "inference-embedding-fixture")
            time.sleep(0.03)
        response = future.result(timeout=10)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["model"] == ALIAS
    assert result["usage"] == {"prompt_tokens": 5, "total_tokens": 5}
    assert struct.unpack("<384f", base64.b64decode(result["data"][0]["embedding"]))[0] == 1
    assert seen == [(text, "passage")]
    with control_session_factory()() as session:
        ticket = session.scalar(select(InferenceRequest))
        run = session.scalar(select(Run).where(Run.executor_type == "inference_embedding"))
        task = session.get(Task, run.task_id)
        assert run.status == ticket.state == "succeeded"
        assert not task.prompt
        assert text not in json.dumps(run.parameters) + json.dumps(ticket.statistics)
    assert not list((get_settings().data_dir / "runtime" / "inference").glob("*.sock"))
