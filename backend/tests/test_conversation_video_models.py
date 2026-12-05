"""Selected conversation models reach ordinary frozen film Runs, without inference."""

from uuid import UUID, uuid4

import pytest
from app import video, video_models
from app.api import app
from app.assistant import VideoScope
from app.db import session_factory
from app.engine import tick
from app.models import ModelDefinition, Run, Task
from app.svi_executor import GEOMETRY, NAME, RAM_MIB
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from test_assistant import create, image
from test_assistant_controller import model as model
from test_assistant_controller import submit
from test_assistant_react_workflow import action as react_action
from test_assistant_react_workflow import react_model as react_model
from test_mcp_credentials import PASSWORD, SETTINGS, browser, issue
from test_svi_models import install
from test_svi_models import prepared as prepared


@pytest.fixture
def selected(session, prepared, monkeypatch):
    definition, installed = install(session, prepared)
    session.commit()
    calls = []

    def observe(_client, method, path, payload):
        assert (method, path) == ("POST", "/v1/video/svi/model-capabilities")
        assert payload["managed_runtime"] == installed["managed_runtime"]
        calls.append(payload)
        portrait = payload.get("generation_profile") == "portrait"
        return {
            "available": True,
            "backend": "wan22-svi-pro-q4",
            **GEOMETRY,
            "width": 480 if portrait else 832,
            "height": 832 if portrait else 480,
            "generation_profiles": [
                {"id": "landscape", "width": 832, "height": 480},
                {"id": "portrait", "width": 480, "height": 832},
            ],
            "managed_runtime": installed["managed_runtime"],
            "native_window_frames": 81,
            "continuation_frames": 4,
            "memory_estimate_mib": RAM_MIB,
            "eligible_gpu_indices": [7],
        }

    monkeypatch.setattr(video_models.RunnerClient, "request", observe)
    monkeypatch.setattr(
        video, "capabilities", lambda: pytest.fail("A selected model must not use the default engine")
    )
    return definition.id, calls


@pytest.mark.parametrize("width,height", [(832, 480), (480, 832)])
def test_chat_selected_recurrent_model_publishes_its_exact_recipe(selected, width, height):
    model, calls = selected
    with TestClient(app) as api:
        cid = create(api)
        source = image(api)
        response = api.post(
            f"/api/chat/conversations/{cid}/messages",
            json={
                "content": "Animate this image as one continuous ten-second film",
                "action": "video.generate",
                "image_artifact_ids": [source],
                "web_search": {"enabled": False},
                "media_translation": {"mode": "off"},
                "media": {"duration_seconds": 10, "model_id": model, "width": width, "height": height},
            },
        )
        assert response.status_code == 202, response.text
        identity = response.json()["id"]
        with session_factory()() as db:
            assert tick(db, "conversation-video-selection") == identity
        with session_factory()() as db:
            root = db.get(Run, identity)
            assert root.status == "succeeded", root.error_message
            runs = list(db.scalars(select(Run).where(Run.task_id == root.task_id)))
            assert not any(r.executor_type == "wan_video" for r in runs)
            clips = [r for r in runs if r.executor_type == NAME]
            assert len(clips) == 2
            for clip in clips:
                assert (clip.parameters["width"], clip.parameters["height"], clip.parameters["fps"]) == (
                    width,
                    height,
                    15,
                )
                assert clip.parameters["video_model"]["definition_id"] == model
                assert clip.parameters["steps"] == 20 and clip.parameters["cfg"] == 5
                assert clip.parameters["image_artifact_id"] == source
                assert clip.requested_resources["ram_mib"] == RAM_MIB
            plan = db.get(Task, root.task_id).metadata_json["media_plan"]
            assert plan["timing"]["fps"] == 15 and plan["timing"]["target_frames"] == 150
        assert calls and all((c.get("generation_profile") == "portrait") == (height > width) for c in calls)


def test_video_scope_preserves_legacy_serialization_and_requires_complete_format():
    assert VideoScope(duration_seconds=10).model_dump() == {
        "duration_seconds": 10,
        "composition_mode": "continuous",
    }
    with pytest.raises(ValidationError):
        VideoScope(duration_seconds=10, model_id=uuid4(), width=480)


def test_reviewed_scene_plan_is_preserved_and_validated_before_dispatch(session):
    from types import SimpleNamespace

    from app.assistant_controller_tools import Video
    from app.assistant_video_profiles import request_scope

    scenes = [
        {"prompt": "Morning fog among trees", "duration_seconds": 3},
        {"prompt": "A stream in a clearing", "duration_seconds": 2},
    ]
    scope = VideoScope(duration_seconds=5, composition_mode="shots", scenes=scenes).model_dump(mode="json")
    root = SimpleNamespace(parameters={"controller_request": {"media": scope}})
    args = {"instruction": "A quiet forest in natural light", "duration_seconds": 5}
    assert request_scope(session, root, Video(**args), []) == scope
    with pytest.raises(ValueError, match="selected video composition"):
        request_scope(session, root, Video(**args, composition_mode="continuous"), [])
    with pytest.raises(ValueError, match="selected video scenes"):
        request_scope(session, root, Video(**args, scenes=list(reversed(scenes))), [])

    unreviewed = SimpleNamespace(parameters={"controller_request": {}})
    assert request_scope(session, unreviewed, Video(**args, scenes=scenes), []) == scope
    with pytest.raises(ValueError, match="Scene durations must add up"):
        request_scope(session, unreviewed, Video(**args, scenes=scenes[:1]), [])


def test_closed_selected_model_never_falls_back_to_default(selected, monkeypatch):
    model, _ = selected
    monkeypatch.setattr(
        video_models.RunnerClient,
        "request",
        lambda *args: {"available": False, "reason": "Portrait qualification is closed"},
    )
    with TestClient(app) as api:
        cid = create(api)
        response = api.post(
            f"/api/chat/conversations/{cid}/messages",
            json={
                "content": "Animate this image for ten seconds",
                "action": "video.generate",
                "image_artifact_ids": [image(api)],
                "web_search": {"enabled": False},
                "media": {"duration_seconds": 10, "model_id": model, "width": 480, "height": 832},
            },
        )
        assert response.status_code == 202, response.text
        with session_factory()() as db:
            tick(db, "closed-conversation-video")
        with session_factory()() as db:
            root = db.get(Run, response.json()["id"])
            assert root.metadata_json["plan"]["action"] == "clarify"
            assert "Portrait qualification is closed" in root.metadata_json["plan"]["reason"]
            assert not db.scalar(
                select(Run).where(Run.task_id == root.task_id, Run.executor_type.in_([NAME, "wan_video"]))
            )


@pytest.mark.parametrize(
    "selection",
    [
        "name",
        "long-name",
        "id",
        "reviewed-form",
        "crowded-name",
        "crowded-id",
        "removed-name",
        "avatar-name",
        "duplicate-name-exact-id",
    ],
)
def test_orchestrator_binds_only_a_frozen_registered_model_and_keeps_reviewed_format(
    selected, model, selection
):
    from app.assistant_controller_tools import wrapper_parameters
    from app.assistant_video_profiles import public_catalog

    identifier, _ = selected
    reviewed = selection == "reviewed-form"
    scope = {"duration_seconds": 10, "model_id": identifier, "width": 480, "height": 832}
    with session_factory()() as db:
        definition = db.get(ModelDefinition, identifier)
        if selection == "long-name":
            definition.name = "Émeraude Motion " + "Edition " * 22 + "Q4"
            assert 180 < len(definition.name) <= 200
        if selection.startswith("crowded-"):
            definition.name = "Émeraude Motion"
            db.add_all(
                ModelDefinition(
                    name=identifier if selection == "crowded-id" else "Warsaw",
                    category="video",
                    file_id=definition.file_id,
                    binding_key=f"fixture-alternate-{index}",
                    status="registered",
                    metadata_json=definition.metadata_json,
                )
                for index in range(20)
            )
        if selection in {"removed-name", "avatar-name", "duplicate-name-exact-id"}:
            definition.name = "Émeraude Motion"
            db.add(
                ModelDefinition(
                    name=definition.name.upper(),
                    category="video",
                    status="removed" if selection == "removed-name" else "registered",
                    metadata_json={"avatar": {}} if selection == "avatar-name" else {},
                )
            )
        name = definition.name
        reference = identifier.upper() if selection.endswith("-id") or selection == "id" else name
        if not reviewed:
            db.add_all(
                [
                    ModelDefinition(name=f"AAA unrelated {index:02}", category="video", status="registered")
                    for index in range(20)
                ]
            )
            db.commit()
    with TestClient(app) as api:
        result = submit(
            api,
            f"Make a continuous ten-second portrait film of a Warsaw hiker using {reference}"
            if not reviewed
            else "Make a continuous ten-second portrait film",
            image_artifact_ids=[image(api)],
            **({"media": scope} if reviewed else {}),
        )
        with session_factory()() as db:
            root = db.get(Run, result["run"]["id"])
            offered = root.parameters["controller_video_catalog"]
            if selection.startswith("crowded-"):
                assert len(offered) == 16 and identifier in offered
            assert offered[identifier]["image_required"] is True
            assert offered[identifier]["name"] == name
            assert "identity" not in public_catalog(offered)[identifier]
            arguments = {
                "instruction": "The hiker takes two natural steps",
                "images": ["input:image:1"],
                "duration_seconds": 10,
                "video_model": identifier,
                "video_format": "portrait",
            }
            bound = wrapper_parameters(db, root, "video.generate", arguments)
            assert all(bound["media"][key] == value for key, value in scope.items())
            if not reviewed:
                omitted = {key: value for key, value in arguments.items() if key != "video_model"}
                recovered = wrapper_parameters(db, root, "video.generate", omitted)
                assert all(recovered["media"][key] == value for key, value in scope.items())
                original = root.parameters
                root.parameters = {
                    **{
                        key: value
                        for key, value in original.items()
                        if key != "controller_video_model_reference"
                    },
                    "content": "Animate this portrait using video model Missing v2.",
                }
                with pytest.raises(ValueError, match="Missing v2.*unavailable"):
                    wrapper_parameters(db, root, "video.generate", omitted)
                root.parameters = original
            if reviewed:
                with pytest.raises(ValueError, match="selected video duration"):
                    wrapper_parameters(db, root, "video.generate", {**arguments, "duration_seconds": 20})
            with pytest.raises(ValueError, match="selected video format|selected video model"):
                wrapper_parameters(
                    db,
                    root,
                    "video.generate",
                    {
                        **arguments,
                        **({"video_format": "landscape"} if reviewed else {"video_model": str(uuid4())}),
                    },
                )
            definition = db.get(ModelDefinition, identifier)
            definition.status = "unavailable"
            db.flush()
            with pytest.raises(ValueError, match="unavailable or changed"):
                wrapper_parameters(db, root, "video.generate", arguments)


def test_mcp_freezes_video_name_ambiguity_even_if_a_duplicate_is_removed(selected, react_model):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from app.mcp_results import get_operation

    identifier, _ = selected
    with session_factory()() as db:
        model = db.get(ModelDefinition, identifier)
        model.name = "Émeraude Motion"
        reference = model.name.casefold()
        duplicate = ModelDefinition(name=model.name.upper(), category="video", status="registered")
        db.add(duplicate)
        db.flush()
        duplicate_id = duplicate.id
        db.commit()

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    input_id = UUID(image(client))
    react_model["immediate"] = [{"kind": "video", "description": "A five-second film of Warsaw"}]
    react_model["actions"] = [
        react_action(
            "video_generate", instruction="Warsaw at night", duration_seconds=5, images=["input:image:1"]
        )
    ]
    with integration_session(app, token, write=True) as (db, control, identity):
        accepted = enqueue_chat(
            db,
            control,
            identity,
            Chat(
                message=f"Animate this image as a five-second video using {reference}.",
                input_artifact_ids=[input_id],
                preferences={"model": "test-model"},
            ),
        )
    with session_factory()() as db:
        db.get(ModelDefinition, duplicate_id).status = "removed"
        db.commit()
    for _ in range(10):
        with session_factory()() as db:
            setup = select(Run.id).where(Run.executor_type == "assistant_tool_setup")
            assert db.scalar(setup) is None, "An ambiguous video model name queued a setup Run"
            if tick(db, "ambiguous MCP video model") is None:
                break
    with integration_session(app, token) as (db, control, identity):
        result = get_operation(db, control, identity, accepted.id)
    assert result["status"] == "failed" and result["terminal"]
    error = result["error"]["message"]
    assert reference in error and "ambiguous" in error and "exact ID" in error
    assert result["media_models"] == []


@pytest.mark.parametrize(("kind", "change"), [("image", "binding"), ("video", "binding"), ("image", "name")])
def test_mcp_rechecks_the_selected_binding_after_media_setup(selected, react_model, kind, change):
    from app.mcp_operations import Chat, enqueue_chat, integration_session
    from test_image_models import registered

    client = browser()
    client.put("/api/operator-auth", json={"password": PASSWORD}).raise_for_status()
    client.put(SETTINGS, json={"enabled": True}).raise_for_status()
    token = issue(client)["token"]
    if kind == "image":
        with session_factory()() as db:
            image_model, _ = registered(db)
            model_id = image_model.id
            db.commit()
        message = f"Generate an image of Warsaw using {model_id} with 768x1024 and eight steps."
        inputs = []
        outcome = {"kind": "image", "description": "Warsaw at night", "reference_mode": "independent"}
        action = react_action("image_generate", instruction="Warsaw at night")
        renderers = {"photo_pipe"}
    else:
        model_id, _ = selected
        message = f"Animate this image as a five-second video using {model_id}."
        inputs = [UUID(image(client))]
        outcome = {"kind": "video", "description": "A five-second film of Warsaw"}
        action = react_action(
            "video_generate", instruction="Warsaw at night", duration_seconds=5, images=["input:image:1"]
        )
        renderers = {NAME, "wan_video"}
    react_model["immediate"] = [outcome]
    react_model["actions"] = [action]
    with integration_session(app, token, write=True) as (db, control, identity):
        enqueue_chat(
            db,
            control,
            identity,
            Chat(message=message, input_artifact_ids=inputs, preferences={"model": "test-model"}),
        )
    for _ in range(10):
        with session_factory()() as db:
            routing = db.scalar(select(Run).where(Run.executor_type == "orchestrator"))
            if routing is not None:
                assert routing.status == "queued"
                assert db.get(Run, routing.parent_run_id).status == "succeeded"
                routing_id = routing.id
                definition = db.get(ModelDefinition, model_id)
                media = dict(definition.metadata_json[kind])
                if change == "name":
                    definition.name = "Renamed Warsaw image model"
                elif kind == "image":
                    media["profile_sha256"] = "c" * 64
                else:
                    binding = media["binding"]
                    media["binding"] = {
                        **binding,
                        "minimum_physical_ram_mib": binding["minimum_physical_ram_mib"] + 1024,
                    }
                definition.metadata_json = {**definition.metadata_json, kind: media}
                db.commit()
                break
            assert tick(db, "frozen media setup fixture") is not None
    else:
        pytest.fail("The canonical setup stage did not enqueue its orchestrator Run")

    for _ in range(10):
        with session_factory()() as db:
            executed = tick(db, "frozen media publication fixture")
            assert executed is not None
            if executed == routing_id:
                break
    else:
        pytest.fail("The scheduler did not claim the queued orchestrator Run")
    with session_factory()() as db:
        routing = db.get(Run, routing_id)
        renderer = db.scalar(select(Run).where(Run.executor_type.in_(renderers)).limit(1))
        if change == "name":
            assert routing.status == "succeeded", routing.error_message
            assert renderer is not None
            assert renderer.parameters["image_model"]["definition_id"] == model_id
            assert renderer.parameters["image_model"]["name"] == "Renamed Warsaw image model"
            assert [renderer.parameters[k] for k in ("width", "height", "steps")] == [768, 1024, 8]
        else:
            assert renderer is None
            assert routing.status == "failed" and "model changed" in routing.error_message
    if kind == "video":
        assert selected[1] == []
