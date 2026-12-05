"""Exercise MCP workflow receipts against the canonical scheduler with isolated fixtures."""

import pytest
from app.api import app
from app.db import control_session_factory
from app.mcp_operations import Chat, enqueue_chat, integration_session
from app.mcp_results import cancel_operation, get_operation
from app.mcp_tools import TOOLS
from app.models import Artifact, Run, Task
from app.studio_assistant import child_tasks
from fastapi import HTTPException
from sqlalchemy import func, select
from test_account_private_api import accounts as accounts
from test_account_private_api import private_app as private_app
from test_assistant_controller import model as model
from test_assistant_controller import tool as controller_tool
from test_images import bridge as bridge
from test_mcp_credentials import PASSWORD, SETTINGS, browser, issue
from test_media_jobs import bridge as video_bridge  # noqa: F401
from test_studio_assistant import advance
from test_studio_assistant import director as director
from test_studio_production import generators as generators
from test_studio_production import movie as movie
from test_studio_render import draft
from test_studio_render import ready as ready
from test_whole_avatar_jobs import bridge as whole_bridge  # noqa: F401
from test_whole_avatars import sources as sources


class FailedRender:
    def execute(self, session, run):
        raise ValueError("Synthetic final render failure")


class InterruptedStudioStage:
    def execute(self, session, run):
        from app.recovery import _interrupt

        _interrupt(session, run, "Fixture worker lost its owned Studio process")
        session.commit()
        return "done"


def test_mcp_creative_project_replays_after_its_logo_leaves_the_library():
    from app.models import CreativeProject
    from test_images import upload
    from test_mcp_credentials import CREDENTIALS

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    logo = upload(client)
    tool = TOOLS["create_creative_project"]
    args = tool.arguments(name="Station fixture", logo_artifact_id=logo["id"], idempotency_key="brand")

    def submit(token, body):
        with integration_session(app, token, write=True) as (session, control, identity):
            result, _ = tool.handler(session, control, identity, body, None)
            return result["project"]

    accepted = submit(grant["token"], args)
    assert accepted["logo_artifact_id"] == logo["id"]
    trashed = (
        client.request(
            "DELETE", f"/api/artifacts/{logo['id']}", json={"expected_updated_at": logo["library_updated_at"]}
        )
        .raise_for_status()
        .json()
    )
    replacement = client.post(f"{CREDENTIALS}/{grant['credential']['id']}/rotate").raise_for_status().json()

    replayed = submit(replacement["token"], args)
    assert replayed == {**accepted, "logo_artifact_id": None}
    with pytest.raises(HTTPException) as conflict:
        submit(replacement["token"], args.model_copy(update={"name": "Different artwork"}))
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as denied:
        submit(replacement["token"], args.model_copy(update={"idempotency_key": "new-brand"}))
    assert denied.value.status_code == 404
    client.post(
        f"/api/artifacts/{logo['id']}/restore", json={"expected_updated_at": trashed["library_updated_at"]}
    ).raise_for_status()
    assert submit(replacement["token"], args) == accepted
    with control_session_factory()() as session:
        [row] = list(session.scalars(select(CreativeProject)))
        assert (row.id, row.logo_artifact_id) == (accepted["id"], logo["id"])


@pytest.mark.parametrize(
    ("outcome", "interrupted_executor"),
    [
        ("succeeded", None),
        ("partially_completed", None),
        ("canceled", None),
        ("interrupted", "photo_pipe"),
        ("partially_completed", "motion_render"),
    ],
)
def test_mcp_studio_workflow_replay_and_full_job_state(movie, outcome, interrupted_executor):
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    token = grant["token"]
    material, revision = draft(client, audio="silent" if outcome == "interrupted" else "voice_music")
    tool = TOOLS["execute_creative_workflow"]
    args = tool.arguments(
        material_id=material["id"], revision_id=revision["id"], idempotency_key="studio-production"
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
        root_id = accepted["run_ids"][0]
        assert accepted["status"] == "queued" and not accepted["terminal"]

    advance(movie, count=1)
    operation_id = accepted["operation_id"]
    assert client.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 1
    with integration_session(app, token, write=True) as (session, control, identity):
        replay, _ = tool.handler(session, control, identity, args, None)
        assert replay["operation_id"] == operation_id and not replay["terminal"]
        coordinator = session.get(Run, root_id)
        assert coordinator.status == "succeeded"
        assert replay["run_timing"]["run_id"] == coordinator.id
        assert replay["run_timing"]["finished_at"] == coordinator.finished_at.isoformat()
        assert len(replay["run_ids"]) > 1
        if outcome == "canceled":
            stopped = cancel_operation(session, control, identity, operation_id)
            assert stopped["status"] == "canceled" and stopped["terminal"]
    if interrupted_executor:
        movie = {**movie, interrupted_executor: InterruptedStudioStage()}
    elif outcome == "partially_completed":
        movie = {**movie, "motion_render": FailedRender()}
    advance(movie)

    with integration_session(app, token) as (session, control, identity):
        result = get_operation(session, control, identity, operation_id)
        if interrupted_executor:
            [stage] = [
                run
                for run_id in result["run_ids"]
                if (run := session.get(Run, run_id)).executor_type == interrupted_executor
            ]
            assert stage.status == "interrupted" and result["run_status"] == "succeeded"
            assert result["error"] == {
                "type": "Interrupted",
                "message": "Fixture worker lost its owned Studio process",
                "run_id": stage.id,
            }
        assert result["status"] == outcome and result["terminal"], result["error"]
        kinds = {artifact["type"] for artifact in result["artifacts"]}
        if outcome == "partially_completed":
            assert kinds == {"image", "audio"}
            if not interrupted_executor:
                assert result["error"]["message"] == "Synthetic final render failure"
        elif outcome == "succeeded":
            assert kinds == {"video"}
            [video] = result["artifacts"]
            report = session.get(Artifact, video["id"]).metadata_json
            assert video["duration_seconds"] == pytest.approx(report["frames"] / report["fps"])
        else:
            assert kinds == set()
        library = TOOLS["list_artifacts"]
        listing, _ = library.handler(session, control, identity, library.arguments(), None)
        listed = {artifact["id"]: artifact for artifact in listing["artifacts"]}
        for artifact in result["artifacts"]:
            assert listed[artifact["id"]] == artifact
        roots = select(func.count()).select_from(Task).where(Task.intent == "studio.material.produce")
        assert session.scalar(roots) == 1

    for artifact in result["artifacts"]:
        row = client.get(f"/api/artifacts/{artifact['id']}").raise_for_status().json()
        client.request(
            "DELETE",
            f"/api/artifacts/{artifact['id']}",
            json={"expected_updated_at": row["library_updated_at"]},
        ).raise_for_status()
    with integration_session(app, token) as (session, control, identity):
        refreshed = get_operation(session, control, identity, operation_id)
    assert refreshed["status"] == outcome and refreshed["terminal"], refreshed["error"]
    assert refreshed["error"] == result["error"] and refreshed["artifacts"] == []
    if interrupted_executor:
        [history] = (
            client.get(f"/api/studio/materials/{material['id']}/productions").raise_for_status().json()
        )
        assert history["status"] == "interrupted" and history["output"] is None
        assert history["failed_run"]["id"] == result["error"]["run_id"]


@pytest.mark.parametrize("executor", ["photo_pipe", "motion_render"], ids=["shot", "final-export"])
def test_mcp_studio_preserves_individually_canceled_stage_outcome(accounts, movie, executor):
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(alice, profile="extended")["token"]
    material, revision = draft(alice, audio="silent" if executor == "photo_pipe" else "voice_music")
    tool = TOOLS["execute_creative_workflow"]
    args = tool.arguments(
        material_id=material["id"], revision_id=revision["id"], idempotency_key="studio-stage-stop"
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
    operation_id = accepted["operation_id"]
    for _ in range(24):
        advance(movie, count=1)
        with control_session_factory()() as session:
            stage = session.scalar(select(Run).where(Run.executor_type == executor))
            if stage is not None:
                assert stage.status == "queued"
                stage_id = stage.id
                break
    else:
        pytest.fail("The production did not queue its required stage")

    response = alice.post(f"/api/runs/{stage_id}/cancel").raise_for_status().json()
    assert response["status"] == "canceled"
    advance(movie)
    with integration_session(app, token, write=True) as (session, control, identity):
        result = get_operation(session, control, identity, operation_id)
        assert result["terminal"] and result["status"] == "canceled", result["error"]
        assert result["error"] is None and stage_id in result["run_ids"]
        replay, _ = tool.handler(session, control, identity, args, None)
        assert replay == result
        if executor == "photo_pipe":
            assert result["artifacts"] == []
            assert any(
                session.get(Run, run_id).error_type == "PrerequisiteFailed" for run_id in result["run_ids"]
            )
        else:
            assert {item["type"] for item in result["artifacts"]} == {"image", "audio"}
    [history] = alice.get(f"/api/studio/materials/{material['id']}/productions").raise_for_status().json()
    assert history["status"] == "canceled" and history["output"] is None
    assert history["failed_run"]["id"] == stage_id


@pytest.fixture
def studio_mp4(tmp_path):
    import av
    from app.artifacts import register_file
    from app.runs import transition
    from app.state import RunStatus

    clip = tmp_path / "fixture-export.mp4"
    with av.open(str(clip), "w") as media:
        stream = media.add_stream("libx264", rate=30)
        stream.width = stream.height = 128
        stream.pix_fmt = "yuv420p"
        for _ in range(30):
            frame = av.VideoFrame(128, 128, "yuv420p")
            for plane, value in zip(frame.planes, (80, 128, 128), strict=True):
                plane.update(bytes([value]) * plane.buffer_size)
            for packet in stream.encode(frame):
                media.mux(packet)
        for packet in stream.encode():
            media.mux(packet)

    class FixtureExport:
        def execute(self, session, run):
            transition(session, run, RunStatus.PREPARING, event_type="fixture.preparing")
            transition(session, run, RunStatus.RUNNING, event_type="fixture.running")
            register_file(
                session,
                source=clip,
                artifact_type="video",
                mime_type="video/mp4",
                original_filename=clip.name,
                run_id=run.id,
                metadata={"frames": 30, "fps": 30, "width": 128, "height": 128},
            )
            transition(session, run, RunStatus.SUCCEEDED, event_type="fixture.completed")
            return "done"

    return clip, FixtureExport()


@pytest.mark.asyncio
async def test_mcp_studio_reconnect_only_delivers_its_registered_export(accounts, movie, studio_mp4):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import asyncio
    from contextlib import asynccontextmanager
    from hashlib import sha256

    import httpx2
    from app.db import reset_engine
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    clip, export = studio_mp4
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(alice, profile="extended")["token"]
    first, first_revision = draft(alice)
    second, second_revision = draft(alice)
    endpoint = "http://127.0.0.1:8765/mcp"

    @asynccontextmanager
    async def connect(*, discover=False):
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
            ) as http,
            streamable_http_client(endpoint, http_client=http) as (read, write),
            ClientSession(read, write, read_timeout_seconds=8) as sdk,
        ):
            if discover:
                await sdk.discover()
            else:
                await sdk.initialize()
            yield sdk, http

    first_args = {"material_id": first["id"], "revision_id": first_revision["id"], "idempotency_key": "first"}
    async with connect() as (sdk, _):
        submitted = await sdk.call_tool("execute_creative_workflow", first_args)
        assert not submitted.is_error, submitted.structured_content
        operation = {"operation_id": submitted.structured_content["operation_id"]}
        [root_id] = submitted.structured_content["run_ids"]
        await asyncio.to_thread(advance, {**movie, "motion_render": FailedRender()})
        partial = (await sdk.call_tool("get_status", operation)).structured_content
        assert partial["terminal"] and partial["status"] == "partially_completed" and partial["error"]
        assert {file["type"] for file in partial["artifacts"]} == {"image"}

        submitted = await sdk.call_tool(
            "execute_creative_workflow", {"material_id": second["id"], "revision_id": second_revision["id"]}
        )
        assert not submitted.is_error, submitted.structured_content
        success = {"operation_id": submitted.structured_content["operation_id"]}
        await asyncio.to_thread(advance, {**movie, "motion_render": export})
        finished = (await sdk.call_tool("get_status", success)).structured_content
        assert finished["terminal"] and finished["status"] == "succeeded", finished["error"]
        [own_film] = finished["artifacts"]

    with control_session_factory()() as session:
        root = session.get(Run, root_id)
        # Model a stale export reference in the first production's saved history.
        root.metadata_json = {**root.metadata_json, "render_run_id": own_film["run_id"]}
        session.commit()
    reset_engine()
    async with connect(discover=True) as (sdk, http):
        resumed = await sdk.call_tool("wait_for_result", {**operation, "wait_seconds": 0})
        assert not resumed.is_error and resumed.structured_content == partial
        assert (await sdk.call_tool("execute_creative_workflow", first_args)).structured_content == partial
        actual = await sdk.call_tool("get_status", success)
        assert not actual.is_error and actual.structured_content == finished
        original = (await http.get(own_film["download_url"])).raise_for_status().content
        assert sha256(original).hexdigest() == own_film["sha256"] and original == clip.read_bytes()

        film_path = f"/api/artifacts/{own_film['id']}"
        revision = alice.get(film_path).raise_for_status().json()["library_updated_at"]
        trashed = (
            alice.request("DELETE", film_path, json={"expected_updated_at": revision})
            .raise_for_status()
            .json()
        )
        hidden = await sdk.call_tool("get_status", success)
        assert not hidden.is_error and hidden.structured_content == {**finished, "artifacts": []}
        assert (await http.get(own_film["download_url"])).status_code == 404
        history_url = f"/api/studio/materials/{second['id']}/productions"
        [unavailable] = alice.get(history_url).raise_for_status().json()
        assert unavailable["status"] == "succeeded" and unavailable["output"] is None
        assert unavailable["actual_duration_seconds"] == 1 and unavailable["failed_run"] is None

        alice.post(
            f"{film_path}/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        [restored] = alice.get(history_url).raise_for_status().json()
        assert restored["status"] == "succeeded" and restored["output"]["id"] == own_film["id"]
        assert (await sdk.call_tool("get_status", success)).structured_content == finished
        assert (await http.get(own_film["download_url"])).raise_for_status().content == original

    history = alice.get(f"/api/studio/materials/{first['id']}/productions").raise_for_status().json()
    assert history[0]["status"] == "failed" and history[0]["output"] is None
    assert history[0]["failed_run"]["id"] == partial["error"]["run_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("audio", "cleanup_confirmed"),
    [("silent", True), ("voice_music", True), ("silent", False)],
    ids=["silent", "voice-music", "cleanup-unconfirmed"],
)
async def test_mcp_studio_keeps_completed_take_available_during_stop(
    movie, audio, cleanup_confirmed, tmp_path
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    from hashlib import sha256

    import httpx2
    from app.recovery import _interrupt
    from app.runs import claim_next, transition
    from app.state import RunStatus
    from mcp import ClientSession, types
    from mcp.client.streamable_http import streamable_http_client

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="extended")["token"]
    material, revision = draft(client, audio=audio)

    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
        ) as http,
        streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http) as (read, write),
        ClientSession(read, write, read_timeout_seconds=6) as sdk,
    ):
        await sdk.initialize()
        accepted = await sdk.call_tool(
            "execute_creative_workflow",
            {"material_id": material["id"], "revision_id": revision["id"]},
        )
        assert not accepted.is_error and accepted.structured_content["status"] == "queued"
        operation = {"operation_id": accepted.structured_content["operation_id"]}
        for _ in range(24):
            advance(movie, count=1)
            with control_session_factory()() as session:
                render = session.scalar(select(Run).where(Run.executor_type == "motion_render"))
                if render is None:
                    continue
                assert render.status == "queued"
                assert claim_next(session, "studio-export-fixture").id == render.id
                transition(session, render, RunStatus.PREPARING, event_type="fixture.preparing")
                transition(session, render, RunStatus.RUNNING, event_type="fixture.running")
                take = session.scalar(select(Artifact).where(Artifact.artifact_type == "image"))
                assert session.get(Run, take.run_id).status == "succeeded"
                render_id, take_id, take_run_id = render.id, take.id, take.run_id
                session.commit()
                break
        else:
            pytest.fail("The Studio scheduler did not publish a final render")

        running = await sdk.call_tool("get_status", operation)
        assert not running.is_error and running.structured_content["status"] == "running"
        assert running.structured_content["artifacts"] == []
        stopped = await sdk.call_tool("cancel", operation)
        assert not stopped.is_error and stopped.structured_content["status"] == "cancel_requested"
        assert not stopped.structured_content["terminal"] and stopped.structured_content["error"] is None
        files = stopped.structured_content["artifacts"]
        assert {item["type"] for item in files} == ({"image"} if audio == "silent" else {"image", "audio"})
        [file] = [item for item in files if item["type"] == "image"]
        assert file["id"] == take_id and file["run_id"] == take_run_id
        assert file["operation_id"] == operation["operation_id"] and file["mime_type"] == "image/png"
        assert (await sdk.call_tool("get_status", operation)).structured_content == stopped.structured_content

        for item in files:
            original = (await http.get(item["download_url"])).raise_for_status()
            assert sha256(original.content).hexdigest() == item["sha256"]
        if audio == "silent":
            import httpx
            from mcp_artifact_download import download_original
            from test_mcp_artifact_download import CloseInterruptedStream

            staging = tmp_path / "studio-attachments"
            staging.mkdir(mode=0o700)
            observed = []
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as upstream:

                async def lose_response_on_close(request):
                    assert request.headers["Authorization"] == f"Bearer {token}"
                    response = (await upstream.get(request.url, headers=request.headers)).raise_for_status()
                    observed.append((response.status_code, request.headers.get("Range")))
                    if len(observed) == 1:
                        return httpx.Response(
                            200,
                            headers=response.headers,
                            stream=CloseInterruptedStream(response.content[:16]),
                        )
                    assert request.headers["If-Range"] == f'"{file["sha256"]}"'
                    return httpx.Response(
                        response.status_code, headers=response.headers, content=response.content
                    )

                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(lose_response_on_close)
                ) as staging_http:
                    staged = await download_original(
                        staging_http,
                        endpoint="http://127.0.0.1:8765/mcp",
                        token=token,
                        directory=staging,
                        artifact_id=take_id,
                        size_bytes=file["size_bytes"],
                        sha256=file["sha256"],
                    )
            assert observed == [(200, None), (206, "bytes=16-")]
            assert staged.suffix == ".png" and sha256(staged.read_bytes()).hexdigest() == file["sha256"]
        delivery = await sdk.call_tool("get_artifact", {"artifact_id": take_id})
        assert (
            not delivery.is_error and delivery.structured_content["operation_id"] == operation["operation_id"]
        )
        assert any(isinstance(block, types.ImageContent) for block in delivery.content)

        with control_session_factory()() as session:
            render = session.get(Run, render_id)
            assert render.status == "cancel_requested"
            if cleanup_confirmed:
                transition(session, render, RunStatus.CANCELED, event_type="fixture.stopped")
            else:
                render.metadata_json = {**render.metadata_json, "cleanup_requires_inspection": True}
                _interrupt(session, render, "Fixture could not confirm Studio cleanup")
            session.commit()
        finished = await sdk.call_tool("get_status", operation)
        assert not finished.is_error
        assert finished.structured_content["status"] == (
            "canceled" if cleanup_confirmed else "partially_completed"
        )
        assert finished.structured_content["terminal"] and finished.structured_content["artifacts"] == files
        if cleanup_confirmed:
            assert finished.structured_content["error"] is None
        else:
            assert finished.structured_content["error"] == {
                "type": "Interrupted",
                "run_id": render_id,
                "message": "Fixture could not confirm Studio cleanup",
            }

    [history] = client.get(f"/api/studio/materials/{material['id']}/productions").raise_for_status().json()
    assert history["status"] == ("canceled" if cleanup_confirmed else "interrupted")
    assert history["output"] is None and history["failed_run"]["id"] == render_id


@pytest.mark.parametrize(
    "scenario",
    [
        "queued-stop",
        "unconfirmed-stop",
        "second-film",
        "second-film-unconfirmed",
        "text-reply",
        "saved-stop-decision",
        "saved-stop-unconfirmed",
        "saved-stop-with-text",
    ],
)
def test_mcp_chat_studio_stage_stop_does_not_restart_the_production(
    accounts, director, movie, scenario, monkeypatch
):
    from app import studio_assistant
    from app.recovery import _interrupt
    from app.runs import transition
    from app.state import RunStatus
    from app.studio_assistant import request_parameters
    from app.studio_production import all_runs

    cleanup_unconfirmed = scenario in {
        "unconfirmed-stop",
        "second-film-unconfirmed",
        "saved-stop-unconfirmed",
    }
    second_film = scenario in {"second-film", "second-film-unconfirmed"}
    text_reply = scenario in {"text-reply", "saved-stop-with-text"}
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(alice)["token"]
    director["studio_retry_title"] = "Prism demonstration"
    instruction = "Make a complete film"
    if second_film or text_reply:
        rest = (
            {"kind": "studio_material", "description": "A separate film", "studio": director["studio"]}
            if second_film
            else {"kind": "text", "description": "A separate written explanation of a prism"}
        )
        director["immediate"] = [
            {"kind": "studio_material", "description": "A complete film", "studio": director["studio"]},
            rest,
        ]
        if second_film:
            instruction = "Make two separate complete films, one on prisms and one on lenses."
        else:
            instruction = "Make a complete film and write a separate explanation of a prism."
            director["studio_stop_reply"] = "A prism separates light by wavelength."
    body = Chat(
        message=instruction, preferences={"model": "test-model"}, idempotency_key="chat-studio-stage-stop"
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(session, control, identity, body)
    for _ in range(24):
        advance(movie, count=1)
        with control_session_factory()() as session:
            wrapper = session.scalar(select(Run).where(Run.executor_type == "assistant_studio"))
            if wrapper is None:
                continue
            production = next((r for kind, r in child_tasks(session, wrapper) if kind == "production"), None)
            if production is None:
                continue
            shot = next((r for r in all_runs(session, production) if r.executor_type == "photo_pipe"), None)
            if shot is None:
                continue
            assert shot.status == "queued"
            shot_id = shot.id
            if cleanup_unconfirmed:
                transition(session, shot, RunStatus.CLAIMED, event_type="fixture.claimed")
                transition(session, shot, RunStatus.PREPARING, event_type="fixture.preparing")
                transition(session, shot, RunStatus.RUNNING, event_type="fixture.running")
                session.commit()
            break
    else:
        pytest.fail("The canonical Studio planning fixture did not publish the shot")

    stopped = alice.post(f"/api/runs/{shot_id}/cancel").raise_for_status().json()
    assert stopped["status"] == ("cancel_requested" if cleanup_unconfirmed else "canceled")
    if cleanup_unconfirmed:
        with control_session_factory()() as session:
            shot = session.get(Run, shot_id)
            shot.metadata_json = {**shot.metadata_json, "cleanup_requires_inspection": True}
            _interrupt(session, shot, "Fixture could not confirm Studio cleanup")
            session.commit()
    stale_decision_id = None
    if scenario.startswith("saved-stop-"):
        observe = studio_assistant.observed_result

        def legacy_observation(session, root, step):
            active, result = observe(session, root, step)
            if result and result.get("studio_stop"):
                stopped_result = dict(result)
                stopped_result.pop("studio_stop")
                wrapper = session.get(Run, step["run_id"])
                stopped_result["errors"] = [
                    {"capability": "studio.produce", "status": wrapper.status, "error": wrapper.error_message}
                ]
                return active, stopped_result
            return active, result

        with monkeypatch.context() as legacy:
            legacy.setattr(studio_assistant, "observed_result", legacy_observation)
            for _ in range(24):
                advance(movie, count=1)
                with control_session_factory()() as session:
                    root = session.get(Run, operation.run_id)
                    step = root.metadata_json["controller_steps"][0]
                    if not step.get("observation"):
                        continue
                    assert step["observation"]["status"] == "failed"
                    assert "studio_stop" not in step["observation"]
                    decision = session.get(Run, root.metadata_json["decision_run_id"])
                    if decision.status == "succeeded":
                        assert decision.metadata_json["decision"]["tool"] == "studio.produce"
                        assert decision.metadata_json["decision"]["arguments"]["outcome_index"] == 0
                        stale_decision_id = decision.id
                        break
            else:
                pytest.fail("The legacy fixture did not save its stale Studio retry decision")
    advance(movie)
    with integration_session(app, token, write=True) as (session, control, identity):
        wrappers = session.scalars(select(Run).where(Run.executor_type == "assistant_studio")).all()
        assert sorted(wrapper.parameters["outcome_index"] for wrapper in wrappers) == (
            [0, 1] if second_film else [0]
        )
        assert all(len(child_tasks(session, wrapper)) == 2 for wrapper in wrappers)
        root = session.get(Run, operation.run_id)
        if stale_decision_id is not None:
            stale = session.get(Run, stale_decision_id)
            assert stale.status == "succeeded" and stale.metadata_json["decision"]["tool"] == "studio.produce"
            assert (root.metadata_json["decision_run_id"] != stale_decision_id) == text_reply
        with pytest.raises(ValueError, match="was stopped"):
            request_parameters(session, root, {"instruction": "Restart the first film", "outcome_index": 0})
        result = get_operation(session, control, identity, operation.id)
        stopped_status = "interrupted" if cleanup_unconfirmed else "canceled"
        terminal = "partially_completed" if cleanup_unconfirmed and second_film else stopped_status
        assert result["terminal"] and result["status"] == terminal, result["error"]
        assert enqueue_chat(session, control, identity, body).id == operation.id
        assert shot_id in result["run_ids"]
        assert [item["type"] for item in result["artifacts"]] == (["video"] if second_film else [])
        assert result["remaining_outcomes"] == [{"kind": "studio_material", "remaining": 1}]
        [failed] = result["failed_steps"]
        assert failed["tool"] == "studio.produce" and failed["run_id"] == shot_id
        [error] = failed["errors"]
        assert error["status"] == stopped_status
        if cleanup_unconfirmed:
            assert result["error"]["run_id"] == shot_id
            assert result["error"]["message"] == "Fixture could not confirm Studio cleanup"
        else:
            assert result["error"] is None
        if text_reply:
            assert result["assistant_message"] == director["studio_stop_reply"]
        else:
            assert "Studio production" in result["assistant_message"]

    if scenario == "queued-stop":
        with integration_session(app, token, write=True) as (session, control, identity):
            restarted = enqueue_chat(
                session,
                control,
                identity,
                Chat(
                    conversation_id=operation.conversation_id,
                    message="Please start the film again now.",
                    preferences={"model": "test-model"},
                    idempotency_key="chat-studio-explicit-restart",
                ),
            )
        assert restarted.id != operation.id
        advance(movie)
        with integration_session(app, token) as (session, control, identity):
            resumed = get_operation(session, control, identity, restarted.id)
            assert resumed["status"] == "succeeded", resumed["error"]
            original = get_operation(session, control, identity, operation.id)
            assert original["status"] == "canceled"


@pytest.mark.parametrize(
    "stage",
    [
        "before-plan",
        "queued-shot",
        "running-shot",
        "interrupted-shot",
        "running-shot-with-text",
        "saved-stop",
        "shared-startup",
    ],
)
def test_stopping_chat_studio_coordinator_cancels_its_registered_work(
    accounts, director, movie, stage, monkeypatch
):
    from app import studio_assistant, task_control
    from app.dependencies import depend_on
    from app.models import RunEvent
    from app.recovery import _interrupt
    from app.runs import create_run, create_task, transition
    from app.state import RunStatus
    from app.studio_production import all_runs

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice)
    token = grant["token"]
    director["studio_retry_title"] = "Prism demonstration"
    message = "Make a complete film"
    if stage == "running-shot-with-text":
        message = "Make a film and write a separate explanation of a prism."
        director["immediate"] = [
            {"kind": "studio_material", "description": "A complete film", "studio": director["studio"]},
            {"kind": "text", "description": "A separate explanation"},
        ]
        director["studio_stop_reply"] = "A prism separates light by wavelength."
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message=message, preferences={"model": "test-model"}),
        )
    running = stage in {"running-shot", "interrupted-shot", "running-shot-with-text", "saved-stop"}
    shot_id = None
    plan_id = None
    for _ in range(24):
        advance(movie, count=1)
        with control_session_factory()() as session:
            wrapper = session.scalar(select(Run).where(Run.executor_type == "assistant_studio"))
            if wrapper is None:
                continue
            wrapper_id = wrapper.id
            children = child_tasks(session, wrapper)
            if stage == "before-plan":
                assert wrapper.status == "queued" and not children
                break
            if stage == "shared-startup" and children:
                [(kind, plan)] = children
                assert kind == "plan" and plan.status == "queued"
                plan_id = plan.id
                break
            if len(children) != 2:
                continue
            kind, production = children[-1]
            assert kind == "production" and wrapper.status == "waiting_for_tool"
            shot = next((r for r in all_runs(session, production) if r.executor_type == "photo_pipe"), None)
            if shot is None:
                continue
            assert shot.status == "queued"
            shot_id = shot.id
            if running:
                transition(session, shot, RunStatus.CLAIMED, event_type="fixture.claimed")
                transition(session, shot, RunStatus.PREPARING, event_type="fixture.preparing")
                transition(session, shot, RunStatus.RUNNING, event_type="fixture.running")
                session.commit()
            break
    else:
        pytest.fail("The canonical Chat film did not reach the requested stage")

    if plan_id:
        with integration_session(app, token, write=True) as (session, _, _):
            plan = session.get(Run, plan_id)
            load = create_run(
                session,
                plan.task,
                run_type="setup",
                capability="llama.load",
                executor_type="llama_load",
                parameters={"instance_id": "synthetic-shared-model"},
            )
            transition(session, load, RunStatus.CLAIMED, event_type="fixture.claimed")
            transition(session, load, RunStatus.PREPARING, event_type="fixture.preparing")
            transition(session, load, RunStatus.RUNNING, event_type="fixture.running")
            other_task = create_task(session, title="Separate consumer", prompt="", capability="test")
            consumer = create_run(
                session, other_task, run_type="test", capability="test", executor_type="synthetic_consumer"
            )
            depend_on(session, plan, load)
            depend_on(session, consumer, load)
            load_id, consumer_id = load.id, consumer.id

    def stop():
        return alice.post(f"/api/runs/{wrapper_id}/cancel").raise_for_status().json()

    if stage == "saved-stop":

        def legacy_observation(session, root, step):
            wrapper = session.get(Run, step["run_id"])
            assert wrapper.status == "canceled"
            return [], {
                "tool": "studio.produce",
                "status": "failed",
                "summaries": [],
                "responses": [],
                "errors": [
                    {"capability": "studio.produce", "status": "canceled", "error": "Film incomplete"}
                ],
                "artifacts": [],
                "produced_types": [],
                "tool_data": [],
                "agent_ids": [],
                "studio_outcome_index": wrapper.parameters["outcome_index"],
                "studio_stop": None,
            }

        with monkeypatch.context() as legacy:
            legacy.setattr(task_control, "cancel_studio_work", lambda *_: ([], []))
            legacy.setattr(studio_assistant, "observed_result", legacy_observation)
            assert stop()["status"] == "canceled"
            for _ in range(24):
                advance(movie, count=1)
                with control_session_factory()() as session:
                    root = session.get(Run, operation.run_id)
                    step = root.metadata_json["controller_steps"][0]
                    if not step.get("observation"):
                        continue
                    decision = session.get(Run, root.metadata_json["decision_run_id"])
                    if decision.status == "succeeded":
                        assert decision.metadata_json["decision"]["tool"] == "studio.produce"
                        assert step["observation"]["studio_stop"] is None
                        assert session.get(Run, shot_id).status == "running"
                        break
            else:
                pytest.fail("The legacy fixture did not save its stale Studio retry decision")
        # A fresh worker recovers and forwards the old Stop before dispatch.
        advance(movie, count=1)
    else:
        assert stop()["status"] == "canceled"
    if shot_id:
        with control_session_factory()() as session:
            assert session.get(Run, shot_id).status == ("cancel_requested" if running else "canceled")
    assert stop()["status"] == "canceled"
    with control_session_factory()() as session:
        wrapper = session.get(Run, wrapper_id)
        assert not wrapper.task.metadata_json.get("stop_requested_at")
        for kind, primary in child_tasks(session, wrapper):
            assert bool(primary.task.metadata_json.get("stop_requested_at")) == (
                kind == "production" or stage == "shared-startup"
            )
        if shot_id:
            stops = session.scalar(
                select(func.count())
                .select_from(RunEvent)
                .where(RunEvent.run_id == shot_id, RunEvent.event_type == "task.stop_requested")
            )
            assert stops == 1
    if running:
        advance(movie)
        with integration_session(app, token) as (session, control, identity):
            pending = get_operation(session, control, identity, operation.id)
            assert pending["status"] == "cancel_requested" and not pending["terminal"]
            assert pending["error"] is None
            assert {wrapper_id, shot_id} <= set(pending["run_ids"])
            assert session.get(Run, shot_id).status == "cancel_requested"
        assert (
            alice.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 1
        )
        with control_session_factory()() as session:
            shot = session.get(Run, shot_id)
            if stage == "interrupted-shot":
                shot.metadata_json = {**shot.metadata_json, "cleanup_requires_inspection": True}
                _interrupt(session, shot, "Fixture could not confirm Studio cleanup")
            else:
                transition(session, shot, RunStatus.CANCELED, event_type="fixture.stopped")
            session.commit()

    advance(movie)
    with integration_session(app, token) as (session, control, identity):
        assert session.scalars(select(Run.id).where(Run.executor_type == "assistant_studio")).all() == [
            wrapper_id
        ]
        result = get_operation(session, control, identity, operation.id)
        terminal = "interrupted" if stage == "interrupted-shot" else "canceled"
        assert result["terminal"] and result["status"] == terminal, result["error"]
        [failed] = result["failed_steps"]
        expected = shot_id if stage == "interrupted-shot" else wrapper_id
        assert failed["run_id"] == expected
        assert failed["errors"][0]["status"] == terminal
        if stage == "interrupted-shot":
            assert result["error"]["run_id"] == shot_id
            assert result["error"]["message"] == "Fixture could not confirm Studio cleanup"
        else:
            assert result["error"] is None
        if stage == "running-shot-with-text":
            assert result["assistant_message"] == director["studio_stop_reply"]
        if plan_id:
            load = session.get(Run, load_id)
            assert load.status == "running" and load.cancellation_requested_at is None
            consumer = session.get(Run, consumer_id)
            assert consumer.status == "queued" and not consumer.task.metadata_json.get("stop_requested_at")
    assert alice.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 0


@pytest.mark.parametrize("stop_scope", ["coordinator", "chat", "chat-with-text", "chat-after-cutoff"])
def test_chat_stop_after_studio_export_retains_its_completed_film(
    accounts, director, movie, studio_mp4, stop_scope
):
    from datetime import timedelta
    from hashlib import sha256

    from app.assistant_controller import controller_results
    from app.db import reset_engine
    from app.studio_assistant import final_output
    from app.studio_conversation import material_catalog, source_material

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(alice)["token"]
    message = "Make a complete film"
    if stop_scope == "chat-with-text":
        message = "Make a complete film and provide a separate description."
        director["immediate"] = [
            {"kind": "studio_material", "description": "A complete film", "studio": director["studio"]},
            {"kind": "text", "description": "A separate description"},
        ]
    body = Chat(
        message=message,
        preferences={"model": "test-model"},
        idempotency_key="late-studio-stop",
    )
    origin = "http://127.0.0.1:8765"
    clip, export = studio_mp4
    executors = {**movie, "motion_render": export}
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(session, control, identity, body)
    for _ in range(32):
        advance(executors, count=1)
        with control_session_factory()() as session:
            wrapper = session.scalar(select(Run).where(Run.executor_type == "assistant_studio"))
            if wrapper is None:
                continue
            output = final_output(session, wrapper)
            if output:
                assert wrapper.status == "waiting_for_tool"
                wrapper_id, artifact_id, export_id = wrapper.id, output.id, output.run_id
                if stop_scope == "chat-after-cutoff":
                    # Model an older record where rendering finished after its Stop.
                    session.get(Run, export_id).finished_at += timedelta(minutes=5)
                    session.commit()
                break
    else:
        pytest.fail("The canonical production did not register its completed export")

    if stop_scope == "coordinator":
        stopped = alice.post(f"/api/runs/{wrapper_id}/cancel").raise_for_status().json()
        assert stopped["status"] == "canceled"
    else:
        with integration_session(app, token, write=True) as (session, control, identity):
            stopped = cancel_operation(session, control, identity, operation.id, origin=origin)
            assert stopped["status"] == "canceled"
            assert [item["id"] for item in stopped["artifacts"]] == (
                [] if stop_scope == "chat-after-cutoff" else [artifact_id]
            )
    advance(executors)
    reset_engine()

    def receipt(*, replay=False):
        with integration_session(app, token, write=replay) as (session, control, identity):
            if replay:
                assert enqueue_chat(session, control, identity, body).id == operation.id
            return get_operation(session, control, identity, operation.id, origin=origin)

    result = receipt(replay=True)
    assert result["terminal"] and result["error"] is None
    if stop_scope == "chat-after-cutoff":
        assert result["status"] == "canceled" and result["artifacts"] == []
        assert result["remaining_outcomes"] == [{"kind": "studio_material", "remaining": 1}]
        return
    [film] = result["artifacts"]
    assert film["id"] == artifact_id and film["run_id"] == export_id
    assert film["operation_id"] == operation.id and film["mime_type"] == "video/mp4"
    assert result["status"] == ("succeeded" if stop_scope == "coordinator" else "canceled")
    assert result.get("remaining_outcomes", []) == (
        [{"kind": "text", "remaining": 1}] if stop_scope == "chat-with-text" else []
    )
    assert not result.get("failed_steps")
    assert len(director["plans"]) == 1
    with integration_session(app, token, write=True) as (session, _, _):
        root = session.get(Run, operation.run_id)
        [step] = controller_results(session, root)["controller_steps"]
        assert step["status"] == "succeeded" and step["result"]["studio_revision_id"]
        assert session.get(Run, wrapper_id).status == "canceled"
        scope = {"owner_id": root.owner_id, "conversation_id": root.conversation_id}
        [material] = material_catalog(session, location="local", **scope).values()
        assert material["export_artifact_id"] == artifact_id
        _, _, source = source_material(session, material, **scope)
        assert source.id == export_id
    original = browser()
    assert original.get(film["download_url"]).status_code == 401
    headers = {"Authorization": f"Bearer {token}"}
    fetched = original.get(film["download_url"], headers=headers).raise_for_status().content
    assert fetched == clip.read_bytes() and sha256(fetched).hexdigest() == film["sha256"]

    film_path = f"/api/artifacts/{artifact_id}"
    revision = alice.get(film_path).raise_for_status().json()["library_updated_at"]
    trashed = (
        alice.request("DELETE", film_path, json={"expected_updated_at": revision}).raise_for_status().json()
    )
    assert receipt() == {**result, "artifacts": []}
    assert original.get(film["download_url"], headers=headers).status_code == 404
    alice.post(
        f"{film_path}/restore", json={"expected_updated_at": trashed["library_updated_at"]}
    ).raise_for_status()
    assert receipt() == result


def test_mcp_chat_shows_studio_child_runs_using_the_same_registry_as_stop(
    accounts, director, movie, monkeypatch
):
    from app.runs import transition
    from app.state import RunStatus
    from app.studio_production import all_runs

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice)
    token = grant["token"]
    other_token = issue(alice)["token"]
    with integration_session(app, token, write=True) as (session, control, identity):
        operation = enqueue_chat(
            session,
            control,
            identity,
            Chat(message="Make a complete film", preferences={"model": "test-model"}),
        )
    for _ in range(15):
        advance(movie, count=1)
        with integration_session(app, token) as (session, control, identity):
            wrapper = session.scalar(select(Run).where(Run.executor_type == "assistant_studio"))
            production = (
                next((run for kind, run in child_tasks(session, wrapper) if kind == "production"), None)
                if wrapper
                else None
            )
            shot = (
                next(
                    (run for run in all_runs(session, production) if run.executor_type == "photo_pipe"), None
                )
                if production
                else None
            )
            if shot is not None:
                production_id = production.id
                shot_id = shot.id
                break
    else:
        pytest.fail("The canonical Studio planning fixture did not publish the production")
    with control_session_factory()() as session:
        running = session.get(Run, shot_id)
        assert running.status == "queued"
        transition(session, running, RunStatus.CLAIMED, event_type="fixture.claimed")
        transition(session, running, RunStatus.PREPARING, event_type="fixture.preparing")
        transition(session, running, RunStatus.RUNNING, event_type="fixture.running")
        session.commit()
    with integration_session(app, token, write=True) as (session, control, identity):
        observed = get_operation(session, control, identity, operation.id)
        assert not observed["terminal"]
        assert {production_id, shot_id} <= set(observed["run_ids"])
        assert observed["artifacts"] == []
        stopped = cancel_operation(session, control, identity, operation.id)
        assert stopped["status"] == "cancel_requested" and not stopped["terminal"]
        assert session.get(Run, shot_id).status == "cancel_requested"
        assert session.get(Run, production_id).task.metadata_json["stop_requested_at"]

    def active():
        return alice.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"]

    assert active() == 1
    monkeypatch.setattr("app.mcp_operations.MAX_ACTIVE_PER_OWNER", 1)
    new_turn = Chat(message="Another conversation", preferences={"model": "test-model"})
    with pytest.raises(HTTPException) as throttled:
        with integration_session(app, other_token, write=True) as (session, control, identity):
            enqueue_chat(session, control, identity, new_turn)
    assert throttled.value.status_code == 429
    bob_token = issue(bob)["token"]
    with integration_session(app, bob_token, write=True) as (session, control, identity):
        bob_turn = enqueue_chat(session, control, identity, new_turn)
        assert session.get(Run, bob_turn.run_id).owner_id == identity.owner_id
    with control_session_factory()() as session:
        transition(session, session.get(Run, shot_id), RunStatus.CANCELED, event_type="fixture.stopped")
        session.commit()
    with integration_session(app, token) as (session, control, identity):
        stopped = get_operation(session, control, identity, operation.id)
        assert stopped["status"] == "canceled" and stopped["terminal"]
    assert active() == 0
    with integration_session(app, other_token, write=True) as (session, control, identity):
        assert enqueue_chat(session, control, identity, new_turn).id != operation.id


@pytest.mark.parametrize("stop_via", ["mcp", "browser"])
def test_chat_admission_counts_linked_media_cleanup_until_stop_is_confirmed(
    accounts, bridge, model, monkeypatch, stop_via
):
    from uuid import uuid4

    from app.engine import tick
    from app.runs import create_run, create_task, transition
    from app.state import RunStatus

    admin, alice, bob = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice)
    token = grant["token"]
    other_token = issue(alice)["token"]
    model["decisions"] = [controller_tool("image.generate", instruction="Draw a quiet lake")]
    monkeypatch.setattr("app.mcp_operations.MAX_ACTIVE_PER_OWNER", 1)

    def submit(bearer, body):
        with integration_session(app, bearer, write=True) as (session, control, identity):
            return enqueue_chat(session, control, identity, body)

    body = Chat(
        message="Generate an image of a quiet lake.",
        preferences={"model": "test-model"},
        idempotency_key="linked-media-stop",
    )
    operation = submit(token, body)
    for _ in range(12):
        with control_session_factory()() as session:
            assert tick(session, "chat-stop-fixture") is not None
            render = session.scalar(select(Run).where(Run.executor_type == "photo_pipe"))
            if render is not None:
                render_id = render.id
                assert (
                    render.task_id != operation.task_id
                    and render.conversation_id == operation.conversation_id
                )
                break
    else:
        pytest.fail("The canonical Chat scheduler did not publish the image Run")

    with integration_session(app, token, write=True) as (session, _, _identity):
        render = session.get(Run, render_id)
        load = create_run(
            session,
            render.task,
            run_type="runtime",
            executor_type="llama_load",
            capability="model.load",
            parameters={"instance_id": str(uuid4())},
        )
        load_id = load.id
        assert load.parent_run_id is None
        for run in (render, load):
            for status in (RunStatus.CLAIMED, RunStatus.PREPARING, RunStatus.RUNNING):
                transition(session, run, status, event_type="fixture." + status)

    def current():
        with integration_session(app, token) as (session, control, identity):
            return get_operation(session, control, identity, operation.id)

    def active():
        return alice.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"]

    assert active() == 1
    if stop_via == "mcp":
        with integration_session(app, token, write=True) as (session, control, identity):
            stopped = cancel_operation(session, control, identity, operation.id)
            assert stopped["status"] == "cancel_requested" and not stopped["terminal"]
    else:
        route = f"/api/chat/conversations/{operation.conversation_id}/tasks/{operation.task_id}/cancel"
        assert render_id in alice.post(route).raise_for_status().json()["run_ids"]
    pending = current()
    assert pending["run_status"] == "canceled" and pending["status"] == "cancel_requested"
    assert not pending["terminal"] and render_id in pending["run_ids"]
    assert submit(token, body).id == operation.id
    assert active() == 1
    new_turn = Chat(message="Start a new conversation", preferences={"model": "test-model"})
    for bearer in (token, other_token):
        with pytest.raises(HTTPException) as limited:
            submit(bearer, new_turn)
        assert limited.value.status_code == 429
    bob_turn = submit(issue(bob)["token"], new_turn)
    assert bob_turn.task_id != operation.task_id

    with integration_session(app, token, write=True) as (session, control, identity):
        render = session.get(Run, render_id)
        assert render.status == "cancel_requested"
        transition(session, render, RunStatus.CANCELED, event_type="fixture.stopped")
    pending = current()
    assert pending["status"] == "cancel_requested" and not pending["terminal"]
    assert load_id in pending["run_ids"] and active() == 1

    with integration_session(app, token, write=True) as (session, control, identity):
        load = session.get(Run, load_id)
        assert load.status == "cancel_requested"
        transition(session, load, RunStatus.CANCELED, event_type="fixture.stopped")
        # A separate Task in the same conversation may still be stopping.
        unrelated = create_task(
            session,
            title="Another image",
            prompt="A synthetic image for a separate Task",
            capability="image.generate",
            intent="image.generate",
            conversation_id=operation.conversation_id,
        )
        separate = create_run(
            session, unrelated, run_type="image", executor_type="photo_pipe", capability="image.generate"
        )
        transition(session, separate, RunStatus.CLAIMED, event_type="fixture.claimed")
        transition(session, separate, RunStatus.CANCEL_REQUESTED, event_type="fixture.stop")
        separate_id = separate.id
    finished = current()
    assert finished["status"] == "canceled" and finished["terminal"]
    assert load_id in finished["run_ids"]
    assert separate_id not in finished["run_ids"]
    assert active() == 0
    assert submit(other_token, new_turn).id != operation.id


@pytest.mark.parametrize("cleanup_confirmed", [True, False])
def test_mcp_video_reports_child_cancellation_outcome(video_bridge, monkeypatch, cleanup_confirmed):  # noqa: F811
    from datetime import timedelta
    from uuid import uuid4

    from app.db import utcnow
    from app.recovery import recover_stale
    from app.runner_client import RunnerClient
    from app.runs import claim_next, transition
    from app.state import RunStatus

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="custom", capabilities=["video"])
    token = grant["token"]
    monkeypatch.setattr("app.mcp_operations.MAX_ACTIVE_OPERATIONS", 1)
    video = TOOLS["generate_video"]

    def submit(key):
        with integration_session(app, token, write=True) as (session, control, identity):
            result, _ = video.handler(
                session,
                control,
                identity,
                video.arguments(
                    prompt="A lake", duration_seconds=1, width=128, height=128, idempotency_key=key
                ),
                None,
            )
            return result

    started = submit("first")
    with control_session_factory()() as session:
        child = claim_next(session, "mcp-fixture")
        assert child is not None and child.executor_type == "wan_video" and child.id in started["run_ids"]
        transition(session, child, RunStatus.PREPARING, event_type="fixture.preparing")
        transition(session, child, RunStatus.RUNNING, event_type="fixture.running")
        child.metadata_json = {**child.metadata_json, "dispatch_attempted": True}
        child_id = child.id
        session.commit()
    with integration_session(app, token, write=True) as (session, control, identity):
        stopped = cancel_operation(session, control, identity, started["operation_id"])
        assert stopped["run_status"] == "canceled" and stopped["status"] == "cancel_requested"
        assert session.get(Run, child_id).status == "cancel_requested"
    assert submit("first")["operation_id"] == started["operation_id"]
    with pytest.raises(HTTPException) as throttled:
        submit("second")
    assert throttled.value.status_code == 429

    class CleanupObservation:
        def __init__(self, confirmed):
            self.confirmed = confirmed

        def inspect_process(self, run_id):
            assert run_id == child_id
            return {
                "run_id": run_id,
                "executor": "wan_video",
                "alive": False,
                "cleanup_confirmed": self.confirmed,
            }

    with control_session_factory()() as session:
        session.get(Run, child_id).lease_expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
        assert recover_stale(session, runner=CleanupObservation(cleanup_confirmed)) == [child_id]
        session.commit()
        child = session.get(Run, child_id)
        assert child.status == ("canceled" if cleanup_confirmed else "interrupted")
        assert bool(child.metadata_json.get("cleanup_requires_inspection")) is not cleanup_confirmed
    finished = submit("first")
    assert finished["run_status"] == "canceled" and finished["terminal"]
    if cleanup_confirmed:
        assert finished["status"] == "canceled" and finished["error"] is None
    else:
        assert finished["status"] == "interrupted"
        assert finished["error"] == {
            "type": "Interrupted",
            "run_id": child_id,
            "message": "Owned container cleanup could not be confirmed",
        }
    with integration_session(app, token, write=True) as (session, control, identity):
        assert cancel_operation(session, control, identity, started["operation_id"]) == finished
    if not cleanup_confirmed:
        with monkeypatch.context() as patch:
            patch.setattr(
                RunnerClient,
                "inspect_process",
                lambda _, run_id: CleanupObservation(True).inspect_process(run_id),
            )
            resumed = (
                client.post(
                    f"/api/media/jobs/{started['task_id']}/resume",
                    json={"expected_revision": 1, "client_request_id": str(uuid4())},
                )
                .raise_for_status()
                .json()
            )
        assert resumed["revision"] == 2 and submit("first")["status"] == "queued"
        with integration_session(app, token, write=True) as (session, control, identity):
            stopped = cancel_operation(session, control, identity, started["operation_id"])
            assert stopped["status"] == "canceled" and stopped["terminal"] and stopped["error"] is None
            assert child_id in stopped["run_ids"]
    assert submit("second")["status"] == "queued"
    assert video_bridge == []


def test_mcp_video_follows_browser_resume_with_the_original_receipt(video_bridge, monkeypatch):  # noqa: F811
    from uuid import uuid4

    from app.engine import tick
    from app.models import McpOperation

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    token = grant["token"]
    tool = TOOLS["generate_video"]
    args = tool.arguments(
        prompt="A forest", duration_seconds=5, width=128, height=128, idempotency_key="resume-film"
    )
    monkeypatch.setattr("app.mcp_operations.MAX_ACTIVE_OPERATIONS", 1)

    def submit(body):
        with integration_session(app, token, write=True) as (session, control, identity):
            result, _ = tool.handler(session, control, identity, body, None)
            return result

    accepted = submit(args)
    operation_id = accepted["operation_id"]
    original_root = accepted["run_ids"][0]
    job = f"/api/media/jobs/{accepted['task_id']}"
    with control_session_factory()() as session:
        first_segment = tick(session, "resume-video-first-segment")
        assert first_segment in accepted["run_ids"] and session.get(Run, first_segment).status == "succeeded"
    client.post(job + "/cancel").raise_for_status()
    assert submit(args)["status"] == "canceled"

    def resume(expected_revision):
        return (
            client.post(
                job + "/resume",
                json={"expected_revision": expected_revision, "client_request_id": str(uuid4())},
            )
            .raise_for_status()
            .json()
        )

    assert resume(1)["revision"] == 2
    with integration_session(app, token) as (session, control, identity):
        active = get_operation(session, control, identity, operation_id)
        assert active["status"] == "queued" and not active["terminal"]
    assert active["run_status"] == "queued" and original_root in active["run_ids"]
    assert active["next_action"]["operation_id"] == operation_id
    [progress] = active["media_jobs"]
    assert progress["revision"] == 2 and progress["completed_segments"] == 1
    assert submit(args) == active
    assert client.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 1
    with pytest.raises(HTTPException) as limited:
        submit(args.model_copy(update={"idempotency_key": "another-film"}))
    assert limited.value.status_code == 429

    with integration_session(app, token, write=True) as (session, control, identity):
        stopped = cancel_operation(session, control, identity, operation_id)
        assert stopped["status"] == "canceled" and stopped["terminal"]
        assert cancel_operation(session, control, identity, operation_id) == stopped
    assert resume(2)["revision"] == 3
    with control_session_factory()() as session:
        for worker in ("resume-video-second-segment", "resume-video-assembly"):
            assert tick(session, worker) is not None
        [receipt] = list(session.scalars(select(McpOperation)))
        assert receipt.id == operation_id and receipt.run_id == original_root
        assert session.scalar(select(func.count()).select_from(Task)) == 1

    finished = submit(args)
    assert finished["status"] == "succeeded" and finished["terminal"] and finished["error"] is None
    [artifact] = finished["artifacts"]
    [progress] = finished["media_jobs"]
    assert progress["revision"] == 3 and progress["final_artifact_id"] == artifact["id"]
    assert artifact["operation_id"] == operation_id and artifact["run_id"] in finished["run_ids"]
    assert client.get(job).raise_for_status().json()["final_artifact_id"] == artifact["id"]
    assert client.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 0
    assert len(video_bridge) == 2 and video_bridge[0] == first_segment


def test_mcp_whole_avatar_replaces_failed_attempt_after_browser_resume(whole_bridge):  # noqa: F811
    from uuid import uuid4

    from test_whole_avatar_jobs import PROFILE, drain

    sources, state = whole_bridge
    state["fail"] = True
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="extended")["token"]
    tool = TOOLS["generate_avatar"]
    args = tool.arguments(
        image_artifact_id=sources[0],
        audio_artifact_id=sources[1],
        generation_profile=PROFILE["recipe"]["id"],
        idempotency_key="resume-avatar",
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
    drain()
    operation_id = accepted["operation_id"]
    with integration_session(app, token) as (session, control, identity):
        failed = get_operation(session, control, identity, operation_id)
        assert failed["status"] == "failed" and failed["terminal"]

    job = f"/api/media/jobs/{accepted['task_id']}"
    resumed = (
        client.post(job + "/resume", json={"expected_revision": 1, "client_request_id": str(uuid4())})
        .raise_for_status()
        .json()
    )
    state["fail"] = False
    drain()
    with integration_session(app, token) as (session, control, identity):
        finished = get_operation(session, control, identity, operation_id)
        assert finished["status"] == "succeeded" and finished["terminal"] and finished["error"] is None
        assert resumed["whole_run_id"] in finished["run_ids"]
        [artifact] = finished["artifacts"]
        assert artifact["run_id"] == resumed["whole_run_id"]
    assert len(state["whole"]) == 2


@pytest.mark.parametrize(
    ("outcome", "shot"),
    [
        pytest.param("failed", False, id="failed"),
        pytest.param("interrupted", False, id="interrupted"),
        pytest.param("exit-status-unavailable", False, id="exit-status-unavailable"),
        pytest.param("exit-status-unavailable", True, id="event-only-shot"),
    ],
)
def test_mcp_video_reports_the_causal_segment_outcome(video_bridge, outcome, shot):  # noqa: F811
    from app.engine import tick
    from app.executors import EXECUTORS
    from app.runner_client import RunnerError, RunnerUnavailable
    from test_media_database_recovery import Media

    class FailedVideo:
        def execute(self, session, run):
            raise ValueError("Synthetic video segment error")

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="extended")["token"]
    tool = TOOLS["generate_video"]
    scenes = (
        {"composition_mode": "shots", "scenes": [{"prompt": "The trees bend", "duration_seconds": 1}]}
        if shot
        else {}
    )
    args = tool.arguments(
        prompt="A forest",
        duration_seconds=1,
        width=128,
        height=128,
        idempotency_key="video-segment-outcome",
        **scenes,
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
        stage_id = next(
            run_id for run_id in accepted["run_ids"] if session.get(Run, run_id).executor_type == "wan_video"
        )

    media = None
    executors = {**EXECUTORS, "wan_video": FailedVideo()}
    expected_error = ("ValueError", "Synthetic video segment error")
    status = outcome
    if outcome == "exit-status-unavailable":
        media = Media("video")
        media.status = "interrupted"
        media.hardware = lambda: {"memory": {"available_mib": 64_000}}
        executors[media.name] = media
        expected_error = ("Interrupted", "Exit status unavailable; inspect output before retrying")
        status = "interrupted"
    if outcome == "interrupted":

        def lose_observer():
            raise RunnerUnavailable("Fixture worker lost the process observation")

        def missing_process(*args, **kwargs):
            raise RunnerError(404, "Fixture Runner has no owned video process")

        media = Media("video")
        media.hardware = lambda: {"memory": {"available_mib": 64_000}}
        media.status = "running"
        media.inspect_hook = lose_observer
        executors[media.name] = media
        with control_session_factory()() as session:
            assert tick(session, "lost-video-worker", executors=executors, runner=media) == stage_id
            assert session.get(Run, stage_id).status == "running"
        media.inspect_process = missing_process
        expected_error = ("Interrupted", "Lease expired and the owned process is not running")

    with control_session_factory()() as session:
        for _ in range(4):
            if tick(session, "mcp-video-error-fixture", executors=executors, runner=media) is None:
                break
        stage, assembly = session.get(Run, stage_id), session.get(Run, accepted["run_ids"][0])
        assert stage.status == status
        if outcome == "exit-status-unavailable":
            assert not stage.error_type and not stage.error_message
        assert assembly.status == "failed" and assembly.error_type == "PrerequisiteFailed"
    with integration_session(app, token, write=True) as (session, control, identity):
        result = get_operation(session, control, identity, accepted["operation_id"])
        error_type, message = expected_error
        assert result["error"] == {"type": error_type, "message": message, "run_id": stage_id}
        assert result["status"] == status and result["terminal"]
        assert result["run_status"] == "failed" and result["artifacts"] == []
        assert result["next_action"] is None
        if shot:
            [job] = result["media_jobs"]
            [scene] = job["scenes"]
            assert scene["status"] == "failed" and scene["completed_segments"] == 0
            assert scene["error"] == result["error"]
        replayed, _ = tool.handler(session, control, identity, args, None)
        assert replayed == result
    if media is not None:
        assert media.starts == 1
    assert video_bridge == []


@pytest.mark.parametrize(
    ("reference", "scope", "expected"),
    [
        ("owned", [], 403),
        ("purging", ["artifacts"], 404),
        ("owned", ["artifacts"], None),
        ("none", [], None),
    ],
    ids=["missing-artifacts-grant", "purge-pending", "eligible-input", "source-free"],
)
def test_mcp_saved_image_agent_checks_library_input_scope(accounts, monkeypatch, reference, scope, expected):
    from uuid import uuid4

    from app.models import McpOperation
    from test_images import upload

    monkeypatch.setattr("app.agent_media.require_profile", lambda _: {"available": True})
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["agents", "images", *scope])
    image = upload(alice) if reference != "none" else None
    request = (
        {"mode": "img2img", "edit_prompt": "Make it blue", "input_artifact_ids": [image["id"]]}
        if image
        else {"mode": "t2i", "prompt": "A blue square"}
    )
    agent = (
        alice.post(
            "/api/agents",
            json={
                "name": "Fixture image helper",
                "goal": "Render one reviewed local image",
                "enabled": True,
                "tools": ["create_media"],
                "media": {"kind": "image", "request": request},
            },
        )
        .raise_for_status()
        .json()
    )
    if reference == "purging":
        with control_session_factory()() as control:
            # Model the Library's pending-purge state without dispatching a purge.
            control.get(Artifact, image["id"]).purge_run_id = str(uuid4())
            control.commit()

    launch = TOOLS["run_agent"]
    args = launch.arguments(agent_id=agent["id"], expected_updated_at=agent["updated_at"])
    if expected is None:
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            result, _ = launch.handler(session, control, identity, args, None)
            assert result["status"] == "waiting_for_approval"
            [run_id] = result["run_ids"]
            frozen = session.get(Run, run_id).parameters["media_inputs"]
            assert [item["id"] for item in frozen] == ([image["id"]] if image else [])
    else:
        with (
            pytest.raises(HTTPException) as rejected,
            integration_session(app, grant["token"], write=True) as (session, control, identity),
        ):
            launch.handler(session, control, identity, args, None)
        assert rejected.value.status_code == expected
        with control_session_factory()() as control:
            assert control.scalar(select(func.count()).select_from(Run)) == 0
            assert control.scalar(select(func.count()).select_from(McpOperation)) == 0


@pytest.mark.parametrize("resolution", ["restore-and-approve", "deny"])
def test_mcp_agent_approval_keeps_schedule_when_library_source_is_withdrawn(
    accounts, monkeypatch, resolution
):
    from datetime import timedelta

    from app.db import utcnow
    from test_images import upload

    monkeypatch.setattr("app.agent_media.require_profile", lambda _: {"available": True})
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["agents", "images", "artifacts"])
    image = upload(alice)
    agent = (
        alice.post(
            "/api/agents",
            json={
                "name": "Fixture image helper",
                "goal": "Render one reviewed local image",
                "enabled": True,
                "trigger": "datetime",
                "run_at": (utcnow() + timedelta(hours=1)).isoformat(),
                "tools": ["create_media"],
                "media": {
                    "kind": "image",
                    "request": {
                        "mode": "img2img",
                        "edit_prompt": "Make it blue",
                        "input_artifact_ids": [image["id"]],
                    },
                },
            },
        )
        .raise_for_status()
        .json()
    )
    launch = TOOLS["run_agent"]
    args = launch.arguments(agent_id=agent["id"], expected_updated_at=agent["updated_at"])
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted, _ = launch.handler(session, control, identity, args, None)
        assert accepted["status"] == "waiting_for_approval"
        [run_id] = accepted["approval_run_ids"]
    source_url = f"/api/artifacts/{image['id']}"
    trashed = (
        alice.request("DELETE", source_url, json={"expected_updated_at": image["library_updated_at"]})
        .raise_for_status()
        .json()
    )
    approval_url = f"/api/runs/{run_id}/approval"
    response = alice.post(approval_url, json={"resolution": "granted"})
    assert response.status_code == 409
    assert "Library" in response.json()["detail"]
    with integration_session(app, grant["token"]) as (session, control, identity):
        pending = get_operation(session, control, identity, accepted["operation_id"])
        assert pending["status"] == "waiting_for_approval"
        assert pending["approval_run_ids"] == [run_id]
    agent_url = f"/api/agents/{agent['id']}"
    pending_agent = alice.get(agent_url).raise_for_status().json()
    assert pending_agent["enabled"] and pending_agent["next_run_at"] == agent["next_run_at"]
    [pending_run] = pending_agent["runs"]
    assert pending_run["approval"]["resolution"] == "pending"

    if resolution == "restore-and-approve":
        alice.post(
            f"{source_url}/restore", json={"expected_updated_at": trashed["library_updated_at"]}
        ).raise_for_status()
        decision = alice.post(approval_url, json={"resolution": "granted"}).raise_for_status().json()
        assert decision["id"] == run_id and decision["status"] == "queued"
        finished = alice.get(agent_url).raise_for_status().json()
        assert not finished["enabled"] and finished["next_run_at"] is None
    else:
        decision = alice.post(approval_url, json={"resolution": "denied"}).raise_for_status().json()
        assert decision["id"] == run_id and decision["status"] == "canceled"
        finished = alice.get(agent_url).raise_for_status().json()
        assert finished["enabled"] and finished["next_run_at"] == agent["next_run_at"]
    assert [run["id"] for run in finished["runs"]] == [run_id]


@pytest.mark.parametrize("source_state", ["withdrawn", "restored", "credential-revoked", "render-failed"])
def test_mcp_approved_agent_rechecks_library_before_publishing_steps(accounts, monkeypatch, source_state):
    from app.engine import tick
    from app.executors import EXECUTORS
    from test_agent_media import create as create_media_agent
    from test_images import upload

    monkeypatch.setattr("app.agent_media.require_profile", lambda _: {"available": True})
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    credential = issue(alice, profile="custom", capabilities=["agents", "images", "artifacts"])
    image = upload(alice)
    agent = create_media_agent(
        alice,
        kind="image",
        request={"mode": "img2img", "edit_prompt": "Make it blue", "input_artifact_ids": [image["id"]]},
    )
    launch = TOOLS["run_agent"]
    args = launch.arguments(
        agent_id=agent["id"], expected_updated_at=agent["updated_at"], idempotency_key="approved-image"
    )
    with integration_session(app, credential["token"], write=True) as (session, control, identity):
        accepted, _ = launch.handler(session, control, identity, args, None)
        assert accepted["status"] == "waiting_for_approval"
        [root_id] = accepted["approval_run_ids"]

    path = f"/api/runs/{root_id}"
    approved = alice.post(path + "/approval", json={"resolution": "granted"}).raise_for_status().json()
    assert approved["approval"]["resolution"] == "granted" and approved["status"] == "queued"
    if source_state == "credential-revoked":
        alice.delete(f"/api/mcp/credentials/{credential['credential']['id']}").raise_for_status()
    elif source_state in {"withdrawn", "restored"}:
        source = f"/api/artifacts/{image['id']}"
        trashed = (
            alice.request("DELETE", source, json={"expected_updated_at": image["library_updated_at"]})
            .raise_for_status()
            .json()
        )
        if source_state == "restored":
            alice.post(
                source + "/restore", json={"expected_updated_at": trashed["library_updated_at"]}
            ).raise_for_status()

    with control_session_factory()() as session:
        assert tick(session, "approved-image-agent-fixture") == root_id
        root = session.get(Run, root_id)
        children = list(session.scalars(select(Run).where(Run.task_id == root.task_id, Run.id != root_id)))
        if source_state == "withdrawn":
            assert root.status == "failed"
            assert children == []
            assert session.scalar(select(Artifact.id).where(Artifact.run_id == root_id)) is None
        else:
            assert root.status == "succeeded"
            [child] = children
            assert child.executor_type == "agent_media" and child.status == "queued"
            assert child.started_at is None
            if source_state == "render-failed":
                assert tick(session, "approved-image-agent-fixture") == child.id
                render = session.scalar(select(Run).where(Run.parent_run_id == child.id))
                assert render is not None, child.error_message
                assert render.executor_type == "photo_pipe"
                executors = {**EXECUTORS, "photo_pipe": FailedRender()}
                assert tick(session, "approved-image-agent-fixture", executors=executors) == render.id
                assert render.status == "failed"
                prep = session.scalar(select(Artifact).where(Artifact.run_id == child.id))
                assert prep.original_filename == "media-preparation.json"

    if source_state != "credential-revoked":
        with integration_session(app, credential["token"], write=True) as (session, control, identity):
            receipt = get_operation(session, control, identity, accepted["operation_id"])
            replay, _ = launch.handler(session, control, identity, args, None)
            assert replay == receipt
        if source_state == "withdrawn":
            assert receipt["terminal"] and receipt["status"] == "failed"
            assert receipt["run_ids"] == [root_id] and receipt["artifacts"] == []
            assert receipt["error"]["run_id"] == root_id and "Library" in receipt["error"]["message"]
        elif source_state == "render-failed":
            assert receipt["terminal"] and receipt["status"] == "failed"
            assert receipt["error"]["run_id"] == render.id and receipt["artifacts"] == []
            library = alice.get("/api/artifacts", params={"run_id": child.id}).raise_for_status().json()
            assert [row["id"] for row in library] == [prep.id]
        else:
            assert receipt["status"] == "queued" and not receipt["terminal"]
    browser_run = alice.get(path).raise_for_status().json()
    assert browser_run["approval"]["resolution"] == "granted"


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "canceled"])
def test_mcp_media_agent_follows_browser_retry_on_original_task(accounts, bridge, monkeypatch, outcome):  # noqa: F811
    import hashlib
    from uuid import uuid4

    from app.agent_outcome import workflow_outcome
    from app.engine import tick
    from app.executors import EXECUTORS
    from app.models import McpOperation
    from app.runner_client import RunnerClient
    from test_agent_media import create as create_media_agent
    from test_agent_media import drain

    class FailedRetry:
        def execute(self, session, run):
            raise RuntimeError("The synthetic retry failed")

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    credential = issue(alice, profile="custom", capabilities=["agents", "images", "artifacts"])
    agent = create_media_agent(
        alice,
        kind="image",
        request={"mode": "t2i", "prompt": "Quiet green landscape", "width": 256, "height": 256, "steps": 1},
    )
    launch = TOOLS["run_agent"]
    args = launch.arguments(
        agent_id=agent["id"], expected_updated_at=agent["updated_at"], idempotency_key="agent-image-retry"
    )
    with integration_session(app, credential["token"], write=True) as (session, control, identity):
        accepted, _ = launch.handler(session, control, identity, args, None)
        [root_id] = accepted["approval_run_ids"]
    operation_id = accepted["operation_id"]

    alice.post(f"/api/runs/{root_id}/approval", json={"resolution": "granted"}).raise_for_status()
    with control_session_factory()() as session:
        assert tick(session, "agent-image-retry-fixture") == root_id
        preparation = session.scalar(select(Run).where(Run.parent_run_id == root_id))
        assert tick(session, "agent-image-retry-fixture") == preparation.id
        original = session.scalar(select(Run).where(Run.parent_run_id == preparation.id))
        original_id = original.id
        executors = {**EXECUTORS, "photo_pipe": FailedRender()}
        assert tick(session, "agent-image-retry-fixture", executors=executors) == original_id
    with integration_session(app, credential["token"], write=False) as (session, control, identity):
        failed = get_operation(session, control, identity, operation_id)
        assert failed["status"] == "failed" and failed["error"]["run_id"] == original_id
        assert failed["artifacts"] == []

    with monkeypatch.context() as patch:
        patch.setattr(RunnerClient, "inspect_process", lambda *_: {"alive": False})
        retry = (
            alice.post(f"/api/images/runs/{original_id}/retry", json={"client_request_id": str(uuid4())})
            .raise_for_status()
            .json()
        )
    retry_id = retry["id"]
    assert retry["task_id"] == accepted["task_id"] and retry["parent_run_id"] == original_id
    with integration_session(app, credential["token"], write=True) as (session, control, identity):
        queued, _ = launch.handler(session, control, identity, args, None)
        assert queued["operation_id"] == operation_id and queued["status"] == "queued"
        assert not queued["terminal"] and queued["error"] is None

    if outcome == "canceled":
        alice.post(f"/api/runs/{retry_id}/cancel").raise_for_status()
    else:
        with control_session_factory()() as session:
            if outcome == "succeeded":
                drain(session)
            else:
                executors = {**EXECUTORS, "photo_pipe": FailedRetry()}
                assert tick(session, "agent-image-retry-fixture", executors=executors) == retry_id
            finished = session.get(Run, retry_id)
            assert finished.status == outcome, finished.error_message

    with integration_session(app, credential["token"], write=True) as (session, control, identity):
        receipt = get_operation(session, control, identity, operation_id)
        replay, _ = launch.handler(session, control, identity, args, None)
        assert receipt == replay and receipt["terminal"] and receipt["status"] == outcome
        assert len(receipt["run_ids"]) == 4 and {root_id, original_id, retry_id} <= set(receipt["run_ids"])
        if outcome == "failed":
            assert receipt["error"]["run_id"] == retry_id
        else:
            assert receipt["error"] is None
        if outcome == "succeeded":
            [image] = receipt["artifacts"]
            assert image["run_id"] == retry_id and image["mime_type"] == "image/png"
            retrieve = TOOLS["get_artifact"]
            _, inline = retrieve.handler(
                session, control, identity, retrieve.arguments(artifact_id=image["id"]), None
            )
            assert hashlib.sha256(inline.data).hexdigest() == image["sha256"]
        else:
            assert receipt["artifacts"] == []
    with control_session_factory()() as session:
        root = session.get(Run, root_id)
        assert workflow_outcome(session, root) == {"status": outcome, "result_run_id": retry_id}
        assert session.get(Run, original_id).status == "failed"
        [saved] = session.scalars(select(McpOperation))
        assert saved.id == operation_id and saved.run_id == root_id


@pytest.mark.parametrize("kind", ["documents", "data"])
def test_mcp_saved_file_agent_checks_scope_before_launch(accounts, kind):
    from uuid import uuid4

    from app.models import Agent, McpOperation

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    caps = ["agents", "documents"]
    if kind == "documents":
        path = "/api/documents/uploads"
        upload = ("notes.txt", b"Fixture notes", "text/plain")
        scope_field = "artifact_ids"
        tool_name = "read_documents"
        caps.append("artifacts")
    else:
        path = "/api/data/uploads"
        upload = ("totals.csv", b"Item,Total\nApple,12\n", "text/csv")
        scope_field = "input_artifact_ids"
        tool_name = "python_data"
    grant = issue(alice, profile="custom", capabilities=caps)
    artifact_id = alice.post(path, files={"file": upload}).raise_for_status().json()["id"]
    agent = (
        alice.post(
            "/api/agents",
            json={
                "name": "Fixture file helper",
                "goal": "Summarize this local file",
                "model": "auto" if kind == "data" else "fixture-model",
                "enabled": kind == "documents",
                "tools": [tool_name],
                kind: {scope_field: [artifact_id]},
            },
        )
        .raise_for_status()
        .json()
    )
    with control_session_factory()() as control:
        if kind == "documents":
            control.get(Artifact, artifact_id).purge_run_id = str(uuid4())
        else:
            # An enabled data agent with a saved input can exist after its runtime goes offline.
            control.get(Agent, agent["id"]).enabled = True
        runs_before = control.scalar(select(func.count()).select_from(Run))
        control.commit()
    launch = TOOLS["run_agent"]
    args = launch.arguments(agent_id=agent["id"], expected_updated_at=agent["updated_at"])
    with (
        pytest.raises(HTTPException) as rejected,
        integration_session(app, grant["token"], write=True) as (session, control, identity),
    ):
        launch.handler(session, control, identity, args, None)
    assert rejected.value.status_code == (404 if kind == "documents" else 403)
    with control_session_factory()() as control:
        assert control.scalar(select(func.count()).select_from(Run)) == runs_before
        assert control.scalar(select(func.count()).select_from(McpOperation)) == 0


@pytest.mark.parametrize("field", ["goal", "system_prompt"])
def test_mcp_saved_agent_rejects_credential_text_before_queuing(accounts, field):
    from app.models import McpOperation

    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["agents", "text"])
    synthetic_secret = "ais_mcp_" + "c" * 43 if field == "goal" else "sk-" + "d" * 24
    fields = {"goal": "Summarize fixture notes", field: f"Fixture text {synthetic_secret}"}
    agent = (
        alice.post(
            "/api/agents",
            json={"name": "Fixture helper", "model": "fixture-model", "enabled": True, **fields},
        )
        .raise_for_status()
        .json()
    )
    launch = TOOLS["run_agent"]
    args = launch.arguments(agent_id=agent["id"], expected_updated_at=agent["updated_at"])
    with (
        pytest.raises(HTTPException) as conflict,
        integration_session(app, grant["token"], write=True) as (session, control, identity),
    ):
        launch.handler(session, control, identity, args, None)
    assert conflict.value.status_code == 409 and "credentials" in conflict.value.detail
    assert synthetic_secret not in conflict.value.detail
    with control_session_factory()() as control:
        assert control.scalar(select(func.count()).select_from(Run)) == 0
        assert control.scalar(select(func.count()).select_from(McpOperation)) == 0


def test_mcp_approval_rechecks_credential_text_in_a_previously_accepted_definition(accounts):
    admin, alice, _ = accounts
    admin.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(alice, profile="custom", capabilities=["agents", "text"])
    agent = (
        alice.post(
            "/api/agents",
            json={
                "name": "Fixture helper",
                "goal": "Summarize fixture notes",
                "model": "fixture-model",
                "enabled": True,
            },
        )
        .raise_for_status()
        .json()
    )
    launch = TOOLS["run_agent"]
    args = launch.arguments(agent_id=agent["id"], expected_updated_at=agent["updated_at"])
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        reply, _ = launch.handler(session, control, identity, args, None)
        [run_id] = reply["approval_run_ids"]
    synthetic_secret = "ais_mcp_" + "e" * 43
    with control_session_factory()() as control:
        # Represent an approval record created before this validation existed.
        root = control.get(Run, run_id)
        root.parameters = {
            **root.parameters,
            "definition": {**root.parameters["definition"], "system_prompt": f"Fixture {synthetic_secret}"},
        }
        control.commit()
    url = f"/api/runs/{run_id}/approval"
    conflict = alice.post(url, json={"resolution": "granted"})
    assert conflict.status_code == 409 and "Deny this request" in conflict.json()["detail"]
    assert synthetic_secret not in conflict.json()["detail"]
    with integration_session(app, grant["token"]) as (session, control, identity):
        pending = get_operation(session, control, identity, reply["operation_id"])
        assert pending["status"] == "waiting_for_approval"
    assert alice.post(url, json={"resolution": "denied"}).raise_for_status().json()["status"] == "canceled"


@pytest.mark.parametrize("tool_name", ["update_agent", "pause_agent", "run_agent"])
@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
def test_mcp_agent_replays_equivalent_version_timestamps(tool_name, legacy):
    from datetime import datetime, timedelta, timezone

    from app.mcp_operations import _request_fingerprint
    from app.models import McpMutationReceipt, McpOperation

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    agent = (
        client.post(
            "/api/agents",
            json={
                "name": "Fixture agent",
                "goal": "Write one report",
                "model": "fixture-local",
                "enabled": tool_name != "update_agent",
                "trigger": "manual",
            },
        )
        .raise_for_status()
        .json()
    )
    version = datetime.fromisoformat(agent["updated_at"])
    original_version = version.astimezone(timezone(timedelta(hours=5, minutes=30)))
    body = {
        "agent_id": agent["id"],
        "expected_updated_at": original_version.isoformat(),
        "idempotency_key": "timestamp-replay",
    }
    if tool_name == "update_agent":
        body.update(name="Renamed fixture", goal="Write one revised report")
    tool = TOOLS[tool_name]

    def submit(payload):
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            result, _ = tool.handler(session, control, identity, tool.arguments(**payload), None)
            return result

    accepted = submit(body)
    if tool_name == "run_agent":
        assert accepted["status"] == "waiting_for_approval"
        table = McpOperation
    else:
        assert not accepted["agent"]["enabled"]
        assert accepted["agent"]["updated_at"] != agent["updated_at"]
        table = McpMutationReceipt

    if legacy:
        raw = tool.arguments(**body).model_dump(mode="json", exclude={"wait_seconds", "idempotency_key"})
        with control_session_factory()() as session:
            receipt = session.scalars(select(table)).one()
            receipt.request_hash = _request_fingerprint(tool_name, raw)
            session.commit()
        assert submit(body) == accepted

    assert submit({**body, "expected_updated_at": version.isoformat()}) == accepted
    equivalent = version.astimezone(timezone(timedelta(hours=-7))).isoformat()
    assert submit({**body, "expected_updated_at": equivalent}) == accepted
    with pytest.raises(HTTPException) as conflict:
        submit({**body, "expected_updated_at": (version + timedelta(seconds=1)).isoformat()})
    assert conflict.value.status_code == 409
    with control_session_factory()() as session:
        assert session.scalar(select(func.count()).select_from(table)) == 1
        assert session.scalar(select(func.count()).select_from(Run)) == int(tool_name == "run_agent")


@pytest.mark.parametrize(
    ("resolution", "require_approval"),
    [
        ("granted", False),
        ("denied", False),
        ("denied", True),
        ("canceled", False),
        ("reactivated", False),
    ],
)
def test_mcp_one_time_agent_schedule_waits_for_manual_approval(monkeypatch, resolution, require_approval):
    from datetime import timedelta

    from app.db import utcnow
    from app.schedule import scheduler_tick

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    run_at = utcnow() + timedelta(hours=1)
    agent = (
        client.post(
            "/api/agents",
            json={
                "name": "One-time fixture",
                "goal": "Write a report",
                "model": "fixture-local",
                "enabled": True,
                "trigger": "datetime",
                "run_at": run_at.isoformat(),
                "require_approval": require_approval,
            },
        )
        .raise_for_status()
        .json()
    )
    agent_url = f"/api/agents/{agent['id']}"
    tool = TOOLS["run_agent"]
    args = tool.arguments(
        agent_id=agent["id"], expected_updated_at=agent["updated_at"], idempotency_key="one-time-agent"
    )
    with integration_session(app, grant["token"], write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
        assert accepted["status"] == "waiting_for_approval"
        [run_id] = accepted["approval_run_ids"]

    pending = client.get(agent_url).raise_for_status().json()
    assert pending["enabled"] and pending["next_run_at"] == agent["next_run_at"]
    [manual_run] = pending["runs"]
    assert manual_run["id"] == run_id
    assert manual_run["approval"]["payload"]["integration_id"] == grant["credential"]["id"]

    def schedule_due():
        with monkeypatch.context() as patch, control_session_factory()() as session:
            patch.setattr("app.schedule.utcnow", lambda: run_at + timedelta(seconds=1))
            scheduled = scheduler_tick(session)
            session.commit()
            return scheduled

    assert schedule_due() == []
    if resolution == "reactivated":
        for enabled in (False, True):
            pending = (
                client.post(
                    f"{agent_url}/enabled",
                    json={"enabled": enabled, "expected_updated_at": pending["updated_at"]},
                )
                .raise_for_status()
                .json()
            )
        assert pending["enabled"] and pending["updated_at"] != agent["updated_at"]

    if resolution == "canceled":
        with integration_session(app, grant["token"], write=True) as (session, control, identity):
            assert (
                cancel_operation(session, control, identity, accepted["operation_id"])["status"] == "canceled"
            )
    else:
        client.post(
            f"/api/runs/{run_id}/approval",
            json={"resolution": "granted" if resolution == "reactivated" else resolution},
        ).raise_for_status()

    after = client.get(agent_url).raise_for_status().json()
    [manual_run] = after["runs"]
    assert manual_run["status"] == ("canceled" if resolution in {"denied", "canceled"} else "queued")
    if resolution == "granted":
        assert after["enabled"] is False and after["next_run_at"] is None
    else:
        assert after["enabled"] and after["next_run_at"] == agent["next_run_at"]
    if resolution in {"denied", "canceled"}:
        [scheduled] = schedule_due()
        assert scheduled != run_id
        assert schedule_due() == []
        after_due = client.get(agent_url).raise_for_status().json()
        assert after_due["enabled"] is False and after_due["next_run_at"] is None


@pytest.mark.parametrize("saved_output", [False, True], ids=["no-output", "intermediate-output"])
def test_mcp_agent_workflow_without_its_final_run_does_not_report_success(
    monkeypatch, tmp_path, saved_output
):
    from app.agent_outcome import workflow_outcome
    from app.artifacts import register_file
    from app.config import clear_settings_cache
    from app.engine import tick

    monkeypatch.setenv("AI_STATION_WEB_SEARCH_URL", "http://search.fixture.invalid")
    clear_settings_cache()
    observation = tmp_path / "observation.txt"
    observation.write_text("A synthetic intermediate observation.", encoding="utf-8")

    def observe(session, run, definition, tool, deadline):
        assert tool == "web_search"
        if saved_output:
            register_file(
                session,
                source=observation,
                artifact_type="text",
                mime_type="text/plain",
                original_filename=observation.name,
                run_id=run.id,
            )
        return "A synthetic observation"

    monkeypatch.setattr("app.agent_executor.execute_context_tool", observe)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client, profile="extended")["token"]
    agent = (
        client.post(
            "/api/agents",
            json={
                "name": "Fixture",
                "goal": "Summarize research",
                "model": "fixture-local",
                "enabled": True,
                "tools": ["web_search"],
                "search_query": "synthetic research",
            },
        )
        .raise_for_status()
        .json()
    )
    tool = TOOLS["run_agent"]
    args = tool.arguments(
        agent_id=agent["id"], expected_updated_at=agent["updated_at"], idempotency_key="saved-agent-plan"
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
        assert accepted["status"] == "waiting_for_approval"
        [root_id] = accepted["run_ids"]
    client.post(f"/api/runs/{root_id}/approval", json={"resolution": "granted"}).raise_for_status()
    with control_session_factory()() as session:
        root = session.get(Run, root_id)
        # Exercise a saved workflow plan containing only an intermediate step.
        root.parameters = {**root.parameters, "steps": [{"key": "web_search", "gate": "none"}]}
        session.commit()
        assert tick(session, "mcp-agent-publish-fixture") == root_id
        [step_id] = root.metadata_json["child_run_ids"]
        assert tick(session, "mcp-agent-step-fixture") == step_id
        assert workflow_outcome(session, root) == {"status": "interrupted"}
        assert root.status == session.get(Run, step_id).status == "succeeded"

    with integration_session(app, token, write=True) as (session, control, identity):
        receipt = get_operation(session, control, identity, accepted["operation_id"])
        replay, _ = tool.handler(session, control, identity, args, None)
        assert receipt == replay and receipt["terminal"]
        assert receipt["run_status"] == "succeeded" and receipt["run_ids"] == [root_id, step_id]
        assert receipt["status"] == ("partially_completed" if saved_output else "interrupted")
        assert receipt["error"]["run_id"] == root_id
        assert "final result" in receipt["error"]["message"]
        assert [artifact["filename"] for artifact in receipt["artifacts"]] == (
            [observation.name] if saved_output else []
        )
        if saved_output:
            [saved] = receipt["artifacts"]
            retrieve = TOOLS["get_artifact"]
            _, original = retrieve.handler(
                session, control, identity, retrieve.arguments(artifact_id=saved["id"]), None
            )
            assert original.data == observation.read_bytes()


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "partially_completed", "canceled"])
def test_mcp_agent_operation_stays_active_after_approval_until_the_report_finishes(monkeypatch, outcome):
    from app.engine import tick
    from app.local_provider import LocalChatProvider

    async def complete(self, **kwargs):
        if outcome == "failed":
            raise ValueError("Synthetic report failure")
        if outcome == "partially_completed":
            yield "An unfinished report."
            raise ValueError("Synthetic report failure")
        yield "A finished report."

    monkeypatch.setattr(LocalChatProvider, "stream", complete)
    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    grant = issue(client, profile="extended")
    token = grant["token"]
    agent = (
        client.post(
            "/api/agents",
            json={
                "name": "Fixture",
                "goal": "Write a short report",
                "model": "fixture-local",
                "enabled": True,
            },
        )
        .raise_for_status()
        .json()
    )
    tool = TOOLS["run_agent"]
    args = tool.arguments(
        agent_id=agent["id"], expected_updated_at=agent["updated_at"], idempotency_key="agent-report"
    )
    with integration_session(app, token, write=True) as (session, control, identity):
        accepted, _ = tool.handler(session, control, identity, args, None)
        assert accepted["status"] == "waiting_for_approval"
        [root_id] = accepted["run_ids"]
    client.post(f"/api/runs/{root_id}/approval", json={"resolution": "granted"}).raise_for_status()
    with control_session_factory()() as session:
        assert tick(session, "mcp-agent-publish-fixture") == root_id
        root = session.get(Run, root_id)
        assert root.status == "succeeded"
        [child_id] = root.metadata_json["child_run_ids"]
        assert session.get(Run, child_id).status == "queued"
    operation_id = accepted["operation_id"]
    with integration_session(app, token, write=True) as (session, control, identity):
        replay, _ = tool.handler(session, control, identity, args, None)
        assert replay["operation_id"] == operation_id
        assert replay["status"] == "queued" and not replay["terminal"]
        assert child_id in replay["run_ids"]
        assert replay["artifacts"] == []
    assert client.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 1
    if outcome == "canceled":
        with integration_session(app, token, write=True) as (session, control, identity):
            stopped = cancel_operation(session, control, identity, operation_id)
            assert stopped["status"] == "canceled"
    else:
        with control_session_factory()() as session:
            assert tick(session, "mcp-agent-report-fixture") == child_id
    with integration_session(app, token) as (session, control, identity):
        completed = get_operation(session, control, identity, operation_id)
        assert completed["terminal"] and completed["status"] == outcome, completed["error"]
        assert session.get(Run, child_id).status == (
            "failed" if outcome == "partially_completed" else outcome
        )
        if outcome in {"failed", "partially_completed"}:
            assert completed["error"]["run_id"] == child_id
            assert "Synthetic report failure" in completed["error"]["message"]
        if outcome in {"succeeded", "partially_completed"}:
            [report] = completed["artifacts"]
            assert report["type"] == "markdown"
            assert report["partial"] == (outcome == "partially_completed")
        else:
            assert completed["artifacts"] == []
    assert client.get(SETTINGS).raise_for_status().json()["usage"][grant["credential"]["id"]]["active"] == 0
