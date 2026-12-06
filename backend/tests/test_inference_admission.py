from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from app import inference_admission as admission
from app import inference_credentials as credentials
from app.db import control_session_factory, utcnow
from app.llama import enqueue_stop
from app.models import InferenceRequest, RuntimeInstance
from app.runs import claim_next, create_run, create_task
from fastapi import HTTPException
from test_inference_settings import CREDENTIALS, SETTINGS, create, model_id  # noqa: F401
from test_mcp_credentials import PASSWORD, browser


@pytest.fixture
def gateway(model_id):  # noqa: F811
    station = browser()
    station.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    station.put(SETTINGS, json={"enabled": True}).raise_for_status()
    first = create(station, model_id, "first")
    second = create(station, model_id, "second")
    tokens = [
        station.post(CREDENTIALS, json={"name": alias, "endpoint_ids": [alias_id]})
        .raise_for_status()
        .json()["token"]
        for alias, alias_id in [(first["alias"], first["id"]), (second["alias"], second["id"])]
    ]
    with control_session_factory()() as session:
        runtime = RuntimeInstance(
            name="Fixture",
            runtime_key="llama.cpp",
            ownership="managed",
            status="ready",
            endpoint="llamacpp:test",
        )
        session.add(runtime)
        session.commit()
        return station, tokens, runtime.id


def identity_for(session, token):
    return credentials.authenticate(session, token, accounts_active=False)


def submit(session, token, alias, **kwargs):
    return admission.admit(session, identity_for(session, token), alias, "chat", **kwargs)[0]


def create_first_party(session, endpoint):
    run = create_run(
        session,
        create_task(session, title="Chat", prompt="fixture", capability="chat.completion"),
        run_type="chat",
        capability="chat.completion",
        executor_type="chat",
        parameters={"endpoint": endpoint},
    )
    session.flush()
    return run


def test_separate_connections_never_claim_same_runtime_simultaneously(gateway):
    _, tokens, runtime_id = gateway
    barrier = Barrier(2)
    with control_session_factory()() as session:
        ids = [
            submit(session, token, alias).id for token, alias in zip(tokens, ("first", "second"), strict=True)
        ]
        session.commit()

    def claim(index):
        barrier.wait(timeout=5)
        with control_session_factory()() as session:
            row = session.get(InferenceRequest, ids[index])
            acquired = admission.claim(
                session,
                row,
                identity_for(session, tokens[index]),
                instance=session.get(RuntimeInstance, runtime_id),
            )
            session.commit()
            return acquired

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, (0, 1))) == [False, True]


def test_internal_chat_and_runtime_stop_share_external_lease_occupancy(gateway):
    _, (token, _), runtime_id = gateway
    with control_session_factory()() as session:
        runtime = session.get(RuntimeInstance, runtime_id)
        now = utcnow()
        request = submit(session, token, "first", now=now)
        assert admission.claim(session, request, identity_for(session, token), instance=runtime, now=now)
        run = create_first_party(session, runtime.endpoint)
        assert claim_next(session, "test-worker") is None
        with pytest.raises(HTTPException, match="active managed inference"):
            enqueue_stop(session, runtime)
        later = request.expires_at + timedelta(seconds=1)
        admission.expire_queued(session, now=later)
        admission.finish(session, request.id, "canceled", now=later)
        assert request.state == "draining" and admission.runtime_inference_busy(session, runtime_id)
        assert claim_next(session, "test-worker") is None
        admission.finish(session, request.id, "canceled", confirmed=True, now=later)
        assert claim_next(session, "test-worker").id == run.id
        follow_up = submit(session, token, "first")
        assert not admission.claim(session, follow_up, identity_for(session, token), instance=runtime)


def test_aged_local_chat_gets_slot_before_a_new_gateway_request(gateway):
    _, (token, _), runtime_id = gateway
    with control_session_factory()() as session:
        now = utcnow()
        runtime = session.get(RuntimeInstance, runtime_id)
        older = create_first_party(session, runtime.endpoint)
        older.queued_at = now - admission.INTERACTIVE_AGING - timedelta(seconds=1)
        request = submit(session, token, "first", now=now)
        assert not admission.claim(session, request, identity_for(session, token), instance=runtime, now=now)
        assert claim_next(session, "fair-internal").id == older.id


def test_aged_gateway_waiter_gets_slot_before_new_local_chat(gateway):
    _, (token, _), runtime_id = gateway
    with control_session_factory()() as session:
        now = utcnow()
        runtime = session.get(RuntimeInstance, runtime_id)
        request = submit(
            session, token, "first", now=now - admission.INTERACTIVE_AGING - timedelta(seconds=1)
        )
        request.runtime_id = runtime.id
        newer = create_first_party(session, runtime.endpoint)
        assert newer.status == "queued"
        assert claim_next(session, "fair-gateway") is None
        assert admission.claim(session, request, identity_for(session, token), instance=runtime, now=now)


def test_enrollment_counts_expiry_and_reports_denial_before_runtime(gateway):
    _, (token, _), _ = gateway
    with control_session_factory()() as session:
        now = utcnow()
        for _ in range(admission.MAX_INTEGRATION_PENDING):
            submit(session, token, "first", now=now)
        with pytest.raises(admission.AdmissionError) as error:
            submit(session, token, "first", now=now)
        assert (error.value.status, error.value.code) == (429, "queue_full")
        with pytest.raises(admission.AdmissionError) as error:
            submit(session, token, "second", now=now)
        assert (error.value.status, error.value.code) == (404, "model_not_found")
        later = now + timedelta(seconds=91)
        admission.expire_queued(session, now=later)
        assert submit(session, token, "first", now=later).state == "queued"


def test_reconfiguring_endpoint_rechecks_queued_but_preserves_active_revision(gateway, model_id):  # noqa: F811
    station, (token, _), runtime_id = gateway
    with control_session_factory()() as session:
        endpoint = station.get(SETTINGS).raise_for_status().json()["endpoints"][0]
        active = submit(session, token, "first")
        queued = submit(session, token, "first")
        assert admission.claim(
            session, active, identity_for(session, token), instance=session.get(RuntimeInstance, runtime_id)
        )
        active_id, queued_id = active.id, queued.id
        session.commit()
    station.put(
        f"/api/inference/endpoints/{endpoint['id']}",
        json={
            "name": "New revision",
            "model_definition_id": model_id,
            "enabled": True,
            "profile": {"kind": "chat"},
            "expected_revision": endpoint["revision"],
        },
    ).raise_for_status()
    with control_session_factory()() as session:
        assert session.get(InferenceRequest, active_id).endpoint_revision == endpoint["revision"]
        assert admission.runtime_inference_busy(session, runtime_id)
        with pytest.raises(admission.AdmissionError) as error:
            admission.check_waiting(
                session, session.get(InferenceRequest, queued_id), identity_for(session, token), now=utcnow()
            )
        assert (error.value.status, error.value.code) == (409, "endpoint_changed")


def test_age_prevents_interactive_admission_from_jumping_older_work():
    with control_session_factory()() as session:
        early = create_first_party(session, "llamacpp:other")
        early.queued_at = utcnow() - timedelta(seconds=3)
        interactive = create_first_party(session, "llamacpp:fixture")
        interactive.parameters = {**interactive.parameters, "inference_policy": {"priority": "interactive"}}
        assert claim_next(session, "test-worker").id == interactive.id
        old = create_first_party(session, "llamacpp:older")
        old.queued_at = utcnow() - timedelta(seconds=16)
        later = create_first_party(session, "llamacpp:fixture")
        later.parameters = {**later.parameters, "inference_policy": {"priority": "interactive"}}
        assert claim_next(session, "test-worker").id == old.id


def test_gateway_queue_ages_across_aliases_on_one_runtime(gateway):
    _, (first, second), runtime_id = gateway
    with control_session_factory()() as session:
        now = utcnow()
        runtime = session.get(RuntimeInstance, runtime_id)
        older = submit(session, first, "first", now=now - timedelta(seconds=20))
        newer = submit(session, second, "second", now=now)
        older.runtime_id = newer.runtime_id = runtime_id
        session.flush()
        assert not admission.claim(session, newer, identity_for(session, second), instance=runtime, now=now)
        assert admission.claim(session, older, identity_for(session, first), instance=runtime, now=now)
        admission.finish(session, older.id, "succeeded", confirmed=True, now=now)
        assert admission.claim(session, newer, identity_for(session, second), instance=runtime, now=now)


def test_restart_does_not_release_a_draining_or_uninspected_runtime(gateway):
    from app.db import reset_engine
    from app.inference_recovery import recover
    from app.runner_client import RunnerUnavailable

    station, (token, _), runtime_id = gateway
    with control_session_factory()() as session:
        row = submit(session, token, "first")
        assert admission.claim(
            session, row, identity_for(session, token), instance=session.get(RuntimeInstance, runtime_id)
        )
        request_id = row.id
        admission.finish(session, request_id, "canceled", code="client_disconnected")
        session.commit()
    reset_engine()
    assert station.get("/v1/models", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    class Runner:
        state = None

        def request(self, method, path):
            assert method == "GET" and runtime_id in path and request_id in path
            if self.state is None:
                raise RunnerUnavailable("Fixture runner disconnected")
            return {"state": self.state}

    runner = Runner()
    for state in (None, "active", "finished"):
        runner.state = state
        with control_session_factory()() as session:
            recover(session, runner)
            row = session.get(InferenceRequest, request_id)
            assert row.state == ("canceled" if state == "finished" else "draining")
            assert admission.runtime_inference_busy(session, runtime_id) == (state != "finished")


def test_unknown_native_receipts_do_not_starve_recoverable_slots(gateway):
    from app.inference_recovery import recover
    from app.runner_client import RunnerUnavailable

    _, (first, second), _ = gateway
    with control_session_factory()() as session:
        now = utcnow()
        requests = []
        for index in range(5):
            token, alias = (first, "first") if index < 4 else (second, "second")
            item = submit(session, token, alias, now=now)
            runtime = RuntimeInstance(name=f"Fixture {index}", runtime_key="llama.cpp", ownership="managed")
            session.add(runtime)
            session.flush()
            item.runtime_id = runtime.id
            item.state = "draining"
            item.expires_at = now - timedelta(seconds=5 - index)
            requests.append(item.id)
        session.commit()

    class Runner:
        def request(self, method, path):
            if requests[-1] in path:
                return {"state": "finished"}
            raise RunnerUnavailable("Fixture runtime cannot be inspected yet")

    with control_session_factory()() as session:
        recover(session, Runner())
        assert session.get(InferenceRequest, requests[-1]).state == "draining"
        session.commit()
        recover(session, Runner())
        assert session.get(InferenceRequest, requests[-1]).state == "failed"
        assert all(session.get(InferenceRequest, identity).state == "draining" for identity in requests[:-1])
