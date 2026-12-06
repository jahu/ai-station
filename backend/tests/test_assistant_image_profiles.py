from types import SimpleNamespace

import pytest
from app.assistant_decisions import Outcome
from app.assistant_image_profiles import bind_requested_render_settings, inventory, request_profile
from app.image_models import DefaultsWrite, change_default
from app.models import Artifact, ModelDefinition, Run
from app.runs import create_run, create_task
from app.state import RunStatus
from test_image_models import registered


def test_planner_default_requires_a_frozen_profile():
    from app.providers import ProviderError

    root = SimpleNamespace(parameters={"content": "Generate an image of a glass pavilion at dusk"})
    outcome = Outcome(
        kind="image",
        description="A glass pavilion at dusk",
        reference_mode="independent",
        render={"model": "default"},
    )
    with pytest.raises(ProviderError, match="Image model 'default' is unavailable or ambiguous"):
        bind_requested_render_settings(root, [outcome])


@pytest.mark.parametrize(
    "prompt",
    [
        "Generate an image using image model Default or Qwen Image.",
        'Generate an image using either Qwen Image or "Default".',
        "Use image model Default or Qwen Image. Generate an image of a glass pavilion.",
        'Generate an image using Qwen Image. Use the image model named "Default".',
    ],
)
def test_unresolved_model_clause_does_not_delegate_to_the_configured_profile(session, prompt):
    from app.providers import ProviderError

    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(
        kind="image",
        description="A glass pavilion at dusk",
        reference_mode="independent",
        render={"model": "default"},
    )
    with pytest.raises(ProviderError, match="Choose an installed model by exact name or ID"):
        bind_requested_render_settings(root, [outcome])


@pytest.mark.parametrize(
    "prompt",
    [
        "Generate an image of Warsaw without using LUSTIFY v10 with 768x1024 resolution and eight steps.",
        "Generate an image with a sign reading “using LUSTIFY v10 with 768x1024 resolution and eight steps”.",
        "Generate an image with a sign reading 'using LUSTIFY v10'.",
        "Generate an image using either Qwen or LUSTIFY v10.",
    ],
)
def test_render_binding_preserves_negated_quoted_and_alternative_model_mentions(session, prompt):
    model, _ = registered(session)
    model.name = "LUSTIFY v10"
    session.flush()
    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(
        kind="image",
        description="Warsaw",
        reference_mode="independent",
        render={"model": "qwen"},
    )
    bind_requested_render_settings(root, [outcome])
    assert outcome.render.model == "qwen"
    assert outcome.render.width is None and outcome.render.steps is None


@pytest.mark.parametrize("proposal", ["realistic", "audio", "realesrgan"])
def test_unverified_generation_proposal_uses_frozen_workspace_default(session, proposal):
    change_default(DefaultsWrite(revision=0, mode="t2i", choice="juggernaut"), session)
    prompt = "Wygeneruj realistyczne zdjęcie papierowego latawca."
    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(
        kind="image", description="A paper kite", reference_mode="independent", render={"model": proposal}
    )
    assert bind_requested_render_settings(root, [outcome]) is True
    assert outcome.render.model == "juggernaut"
    assert (
        request_profile(
            session,
            root,
            SimpleNamespace(image_model=proposal),
            "t2i",
            [],
            render=outcome.render.model_dump(),
        )["backend"]
        == "juggernaut"
    )


@pytest.mark.parametrize("reference", ["audio", "realesrgan", "llamacpp:local-text-model"])
def test_explicit_model_field_cannot_be_replaced_with_workspace_default(session, reference):
    from app.assistant_image_profiles import ImageModelSelectionError

    prompt = f"Wygeneruj realistyczne zdjęcie papierowego latawca. Model: {reference}"
    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(
        kind="image", description="A paper kite", reference_mode="independent", render={"model": "qwen"}
    )
    with pytest.raises(ImageModelSelectionError, match="unavailable or ambiguous"):
        bind_requested_render_settings(root, [outcome])


def test_only_standalone_model_fields_are_removed_from_routing_text():
    from app.assistant_image_profiles import image_instruction_without_model_fields

    instruction = 'Generate a poster reading "Test label. Model: audio". Model: qwen; Use a blue background.'
    assert image_instruction_without_model_fields(instruction) == (
        'Generate a poster reading "Test label. Model: audio". Use a blue background.'
    )


def test_explicit_model_field_preserves_an_available_generation_choice(session):
    change_default(DefaultsWrite(revision=0, mode="t2i", choice="juggernaut"), session)
    prompt = "Wygeneruj realistyczne zdjęcie papierowego latawca. Model: qwen"
    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(kind="image", description="A paper kite", reference_mode="independent")
    assert bind_requested_render_settings(root, [outcome]) is False
    assert outcome.render.model == "qwen"


@pytest.mark.parametrize("selection", ["built-in", "registered"])
def test_exact_image_id_takes_priority_over_another_models_display_name(session, selection):
    model, file = registered(session)
    if selection == "built-in":
        identifier = "qwen"
        model.name = identifier
    else:
        identifier = model.id
        session.add(
            ModelDefinition(
                name=identifier,
                category="image",
                file_id=file.id,
                binding_key="fixture-alternate-definition",
                status="registered",
                metadata_json=model.metadata_json,
            )
        )
    session.flush()
    reference = identifier if selection == "built-in" else identifier.upper()
    prompt = f"Generate an image of Warsaw using {reference} with 768x1024 and eight steps."
    root = SimpleNamespace(
        parameters={"content": prompt, "controller_image_catalog": inventory(session, prompt)}
    )
    outcome = Outcome(kind="image", description="Warsaw", reference_mode="independent")

    bind_requested_render_settings(root, [outcome])
    assert outcome.render.model == identifier
    assert (outcome.render.width, outcome.render.height, outcome.render.steps) == (768, 1024, 8)


@pytest.mark.parametrize("recorded", [True, False], ids=["registry-intake", "frozen-fallback"])
@pytest.mark.parametrize("steps", [8, 9], ids=["consistent-settings", "conflicting-settings"])
def test_repeated_image_model_identity_preserves_explicit_settings(session, recorded, steps):
    from app.providers import ProviderError

    model, _ = registered(session)
    prompt = (
        f"Generate an image of Warsaw. Use model {model.name} with 768x1024 resolution and eight steps. "
        f"Use image model {model.id} with {steps} steps."
    )
    root = SimpleNamespace(
        parameters={
            "content": prompt,
            "controller_image_catalog": inventory(session, prompt if recorded else ""),
        }
    )
    outcome = Outcome(
        kind="image", description="Warsaw", reference_mode="independent", render={"model": "qwen"}
    )

    if steps != 8:
        with pytest.raises(ProviderError, match="The requested image choices conflict"):
            bind_requested_render_settings(root, [outcome])
        return

    bind_requested_render_settings(root, [outcome])
    assert outcome.render.model == model.id
    assert (outcome.render.width, outcome.render.height, outcome.render.steps) == (768, 1024, 8)


def test_explicit_model_overrides_workspace_default_without_sampling_regression(session):
    model, _ = registered(session)
    change_default(DefaultsWrite(revision=0, mode="recompose", choice=model.id), session)
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    selected = request_profile(session, root, SimpleNamespace(image_model="qwen"), "recompose", [])
    assert selected == {"backend": "qwen"}
    assert (
        request_profile(session, root, SimpleNamespace(image_model=None), "recompose", [])["model_id"]
        == model.id
    )


def test_model_fit_policy_freezes_a_capable_edit_choice_without_replacing_a_manual_choice(session):
    model, _ = registered(session)
    change_default(DefaultsWrite(revision=0, mode="img2img", choice=model.id), session)
    catalog = inventory(session)
    assert catalog["models"]["qwen"]["edit_capabilities"]["conditioning"] == "instruction-native"
    assert "caution" in catalog["models"][model.id]["edit_capabilities"]
    root = SimpleNamespace(
        parameters={
            "controller_image_catalog": catalog,
            "controller_image_policy": "model-fit-v3",
            "controller_verified_edits": True,
        }
    )
    assert request_profile(session, root, SimpleNamespace(image_model="qwen"), "recompose", []) == {
        "backend": "qwen"
    }
    chosen = request_profile(session, root, SimpleNamespace(image_model=model.id), "recompose", [])
    assert chosen["model_id"] == model.id and chosen["backend"] == "krea2"


def source(session):
    task = create_task(session, title="Cabinet", prompt="A cabinet", capability="image.recompose")
    run = create_run(
        session,
        task,
        run_type="image",
        capability="image.recompose",
        executor_type="photo_pipe",
        execution_target="host",
        parameters={
            "mode": "recompose",
            "backend": "qwen",
            "width": 832,
            "height": 1216,
            "steps": 30,
            "cfg": 6,
            "seed": None,
        },
    )
    run.status = RunStatus.SUCCEEDED.value
    image = Artifact(
        artifact_type="image",
        mime_type="image/png",
        relative_path="artifacts/example.png",
        size_bytes=100,
        sha256="a" * 64,
        run_id=run.id,
    )
    session.add(image)
    session.flush()
    return image


def test_followup_preserves_actual_source_profile_over_different_workspace_default(session):
    image = source(session)
    model, _ = registered(session)
    change_default(DefaultsWrite(revision=0, mode="recompose", choice=model.id), session)
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    values = request_profile(session, root, SimpleNamespace(image_model=None), "recompose", [image.id])
    assert values == {"backend": "qwen", "width": 832, "height": 1216, "steps": 30, "cfg": 6}


@pytest.mark.parametrize("backend", ["qwen", "krea2"])
def test_new_image_followup_does_not_inherit_the_sources_noise_seed(session, backend):
    image = source(session)
    original = session.get(Run, image.run_id)
    original.parameters = {**original.parameters, "seed": 123}
    if backend == "krea2":
        model, _ = registered(session)
        original.parameters = {**original.parameters, "backend": backend, "model_id": model.id}
    session.flush()
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    values = request_profile(session, root, SimpleNamespace(image_model=None), "recompose", [image.id])
    assert "seed" not in values
    assert values["steps"] == 30


def test_changed_model_is_not_silently_replaced(session):
    model, _ = registered(session)
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    model.metadata_json = {"image": {**model.metadata_json["image"], "presets": {"recompose": {"steps": 9}}}}
    with pytest.raises(ValueError, match="changed"):
        request_profile(session, root, SimpleNamespace(image_model=model.id), "recompose", [])


def test_legacy_root_keeps_original_wrapper_shape(session):
    assert (
        request_profile(
            session, SimpleNamespace(parameters={}), SimpleNamespace(image_model=None), "recompose", []
        )
        == {}
    )


def test_same_definition_with_replaced_weights_is_rejected(session):
    model, _ = registered(session)
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    model.metadata_json = {"image": {**model.metadata_json["image"], "sha256": "c" * 64}}
    with pytest.raises(ValueError, match="changed"):
        request_profile(session, root, SimpleNamespace(image_model=model.id), "recompose", [])


def test_reference_limit_is_checked_before_dispatch(session):
    model, _ = registered(session)
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    with pytest.raises(ValueError, match="many references"):
        request_profile(
            session, root, SimpleNamespace(image_model=model.id), "recompose", ["one", "two", "three"]
        )


def test_deleted_definition_is_a_correctable_model_choice(session):
    model, _ = registered(session)
    selected = model.id
    root = SimpleNamespace(parameters={"controller_image_catalog": inventory(session)})
    session.delete(model)
    session.flush()
    with pytest.raises(ValueError, match="unavailable"):
        request_profile(session, root, SimpleNamespace(image_model=selected), "recompose", [])


def test_new_transform_uses_configured_editor_instead_of_reference_generator(session):
    image = source(session)
    model, _ = registered(session)
    change_default(DefaultsWrite(revision=0, mode="recompose", choice=model.id), session)
    root = SimpleNamespace(
        parameters={
            "controller_image_catalog": inventory(session),
            "controller_image_policy": "configured-default-v2",
        }
    )
    with pytest.raises(ValueError, match="Choose reference_layout explicitly"):
        request_profile(session, root, SimpleNamespace(image_model=None), "recompose", [image.id])
    values = request_profile(
        session,
        root,
        SimpleNamespace(image_model=None, reference_layout="beside"),
        "recompose",
        [image.id],
    )
    assert values["backend"] == "krea2" and values["model_id"] == model.id
    assert values["reference_layout"] == "beside"
    explicit = request_profile(session, root, SimpleNamespace(image_model="qwen"), "recompose", [image.id])
    assert explicit["backend"] == "qwen" and explicit["steps"] == 30 and explicit["cfg"] == 6
    recurring = request_profile(
        session, root, SimpleNamespace(image_model=None), "recompose", [image.id], inherit_source=True
    )
    assert recurring["backend"] == "qwen" and recurring["steps"] == 30


def test_reference_layout_is_explicit_bounded_and_not_confused_with_quality(session):
    from app.assistant_controller_tools import ImageOperation

    model, _ = registered(session)
    root = SimpleNamespace(
        parameters={
            "controller_image_catalog": inventory(session),
            "controller_image_policy": "configured-default-v2",
        }
    )
    args = ImageOperation(
        instruction="Show the object from a higher viewpoint",
        image_model=model.id,
        reference_layout="beside",
    )
    values = request_profile(session, root, args, "recompose", [])
    assert values["reference_layout"] == "beside"
    args.image_model = "qwen"
    with pytest.raises(ValueError, match="only to Krea2"):
        request_profile(session, root, args, "recompose", [])
    for layout in ("unknown", "../escape"):
        with pytest.raises(ValueError):
            ImageOperation(instruction="A new view", reference_layout=layout)


def test_recurring_definition_retains_selected_reference_controls(session):
    from uuid import uuid4

    from app.assistant_agent_media import image_definition

    model, _ = registered(session)
    image_id = str(uuid4())
    settings = image_definition(
        {
            "plan": {
                "goal": "Different views of the reference object",
                "media_kind": "image",
                "image_source": "supplied",
                "source_images": ["input:image:1"],
                "vary_results": True,
                "schedule": {"trigger": "interval", "interval_seconds": 900},
            },
            "images": [{"snapshot": {"id": image_id}}],
            "profile": {
                "backend": "krea2",
                "model_id": model.id,
                "reference_layout": "beside",
                "reference_strength": 2,
                "steps": 8,
                "cfg": 1,
            },
        },
        "test-model",
    )
    assert not settings.enabled and settings.interval_seconds == 900
    assert settings.media.request.reference_layout == "beside"
    assert settings.media.request.reference_strength == 2
    assert [str(value) for value in settings.media.request.input_artifact_ids] == [image_id]
