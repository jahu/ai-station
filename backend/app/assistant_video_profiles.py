"""Bounded registered video choices for conversation planning; no runtime loading."""

import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import or_

from app.model_selection import (
    REGISTRY_ID,
    definition_reference_ids,
    model_aliases,
    model_directive,
    named_definition_ids,
    prompt_choices,
)
from app.models import ModelDefinition
from app.svi_models import CHECKPOINT_PROFILE
from app.video_models import frozen_model

VIDEO_MODEL_REFERENCE = re.compile(
    r"(?P<label>(?:the\s+)?(?:video\s+)?model\s+)?(?P<name>.{1,200}?)\s*[.!?]?", re.I
)


def identity(model):
    return hashlib.sha256(
        json.dumps(
            {key: value for key, value in model.items() if key != "name"},
            sort_keys=True,
        ).encode()
    ).hexdigest()


def inventory(session, selected=None, *, prompt=""):
    """Registry metadata only; HTTP enqueue never probes hardware or loads a model."""
    result = {}
    preferred = [str(selected)] if selected else []
    name, ambiguous = None, False
    if not selected:
        name, matches = _explicit_reference(session, prompt)
        ambiguous = len(matches) > 1
        if len(matches) == 1:
            preferred = matches
    identifiers = prompt_choices(session, "video", prompt, preferred=preferred, limit=16)
    for identifier in identifiers:
        try:
            model = frozen_model(session, identifier)
        except HTTPException:
            continue
        recurrent = model["binding"]["checkpoint_profile"] == CHECKPOINT_PROFILE
        result[identifier] = {
            "name": model["name"][:200],
            "identity": identity(model),
            "conditioning": "original-image anchor and recurrent motion"
            if recurrent
            else "last-frame continuation",
            "image_required": recurrent,
            "preferred_for": (
                "Longer image-based continuous films where retaining the original subject and scene matters."
                if recurrent
                else "Short previews or video from text without an original image."
            ),
            "workload": "One 12-GiB GPU and 18-GiB RAM; generation can take hours."
            if recurrent
            else "Use its reviewed native workload.",
            "native_readiness": "Checked before dispatch; registry presence is not inference readiness.",
        }
    return result, name, ambiguous


def public_catalog(catalog):
    return {
        key: {name: value for name, value in item.items() if name != "identity"}
        for key, item in catalog.items()
    }


def _model_reference(instruction):
    match = VIDEO_MODEL_REFERENCE.fullmatch(model_directive(instruction))
    if match is None:
        return None, False
    name = match["name"].strip().strip("\"“”'").strip()
    labelled = (
        match["label"]
        and re.fullmatch(r"[\w .-]+", name)
        and not re.search(r"\b(?:and|or|with|at)\b", name, re.I)
    )
    return name, bool(labelled or REGISTRY_ID.fullmatch(name))


def _explicit_reference(session, instruction):
    name, explicit = _model_reference(instruction)
    if not name:
        return None, []
    # Avatar definitions share the registry category but have a separate workflow.
    video = or_(
        ModelDefinition.metadata_json["video"].as_string().is_not(None),
        ModelDefinition.metadata_json["avatar"].as_string().is_(None),
    )
    matches = definition_reference_ids(session, "video", name, video)
    # A known name with no compatible binding still needs an actionable error.
    if explicit or matches or named_definition_ids(session, "video", name, include_removed=True, limit=1):
        return name, matches
    return None, []


def requested_model(root):
    selection = (root.parameters["controller_request"].get("media") or {}).get("model_id")
    if selection:
        return selection
    name = root.parameters.get("controller_video_model_reference")
    if name:
        explicit = True
    else:
        name, explicit = _model_reference(root.parameters.get("content", ""))
    if not name:
        return None
    if root.parameters.get("controller_video_model_ambiguous"):
        raise ValueError(f"Video model {name!r} is ambiguous. Choose an installed model by its exact ID.")
    catalog = root.parameters.get("controller_video_catalog", {})
    if REGISTRY_ID.fullmatch(name):
        identifier = name.lower()
        aliases = [identifier] if identifier in catalog else []
    else:
        aliases = model_aliases(catalog, name)
    if len(aliases) == 1:
        return aliases[0]
    if aliases or explicit:
        raise ValueError(
            f"Video model {name!r} is unavailable or ambiguous. Choose an installed model by exact name or ID."
        )
    return None


def request_scope(session, root, args, images):
    from app.assistant import VideoScope

    scope = dict(root.parameters["controller_request"].get("media") or {})
    if scope.get("duration_seconds") not in (None, args.duration_seconds):
        raise ValueError("Keep the user's selected video duration or clarify the conflicting request")
    scenes = args.scenes
    composition = args.composition_mode or ("shots" if scenes is not None else None)
    if composition is not None:
        if scope.get("composition_mode", composition) != composition:
            raise ValueError("Keep the user's selected video composition")
        scope["composition_mode"] = composition
    if scenes is not None:
        plan = [scene.model_dump(mode="json") for scene in scenes]
        if scope.get("scenes", plan) != plan:
            raise ValueError("Keep the user's selected video scenes")
        scope["scenes"] = plan
    chosen = getattr(args, "video_model", None)
    catalog = root.parameters.get("controller_video_catalog", {})
    explicit = requested_model(root)
    if chosen and explicit and chosen != explicit:
        raise ValueError("Keep the user's selected video model")
    chosen = explicit or chosen
    if chosen:
        offered = catalog.get(chosen)
        if offered is None:
            raise ValueError("Choose an exact registered video_models alias")
        try:
            model = frozen_model(session, chosen)
        except HTTPException as exc:
            raise ValueError("The selected video model is unavailable or changed") from exc
        if identity(model) != offered["identity"]:
            raise ValueError("The frozen video model changed; start a new request")
        if offered["image_required"] and len(images) != 1:
            raise ValueError("The recurrent video model needs exactly one original image")
        scope["model_id"] = chosen
    selected_format = getattr(args, "video_format", None)
    if selected_format:
        if not chosen:
            raise ValueError("Choose a registered video model before selecting its format")
        recurrent = model["binding"]["checkpoint_profile"] == CHECKPOINT_PROFILE
        dimensions = (480, 832) if selected_format == "portrait" else (832, 480)
        if not recurrent:
            dimensions = (704, 1280) if selected_format == "portrait" else (1280, 704)
        if scope.get("width") is not None and (scope["width"], scope["height"]) != dimensions:
            raise ValueError("Keep the user's selected video format")
        scope.update(zip(("width", "height"), dimensions, strict=True))
    scope["duration_seconds"] = args.duration_seconds
    VideoScope.model_validate(scope)
    return scope
