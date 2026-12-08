"""Frozen image choices and compatible rendering settings for conversation tools."""

import hashlib
import json
import re
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from app.image_control_contract import CONTROL_FIELDS, CURRENT_IMAGE_POLICIES, validate_controls
from app.image_models import LEGACY, choice, defaults, frozen_model
from app.image_schema import ImageDimension, ImageRenderIntent, ImageSteps, validate_krea_render_limits
from app.model_selection import (
    REGISTRY_ID,
    definition_reference_ids,
    model_aliases,
    model_directive,
    named_definition_ids,
    prompt_choices,
)
from app.models import Artifact, ModelDefinition, Run
from app.providers import ProviderError

PROFILE_FIELDS = {
    "backend",
    "model_id",
    "width",
    "height",
    "steps",
    "cfg",
    "seed",
    "max_side",
    "reference_strength",
    "reference_layout",
    "grounding_px",
}
DIMENSION_VALIDATOR = TypeAdapter(ImageDimension)
STEPS_VALIDATOR = TypeAdapter(ImageSteps)
MAX_REGISTERED_CHOICES = 29
POLISH_IMAGE_MODEL_DIRECTIVE = re.compile(
    r"^\s*(?:proszę\s+)?(?:wygeneruj|utwórz|stwórz|narysuj|wyrenderuj)\b"
    r"""(?P<subject>[^;\n"“”„'‘’]*)\b(?:używając|przy\s+użyciu|za\s+pomocą)\s+"""
    r"(?P<label>modelu\s+)?(?P<selection>[^;\n]{1,512})\s*$",
    re.IGNORECASE,
)
IMAGE_MODEL_FIELD = re.compile(
    r"^\s*(?:(?:image\s+)?model|modelu?\s+obrazu)\s*:\s*(?=\S)",
    re.IGNORECASE,
)
IMAGE_MODEL_LABEL = r"(?:the\s+)?(?:image\s+)?model\s+"
IMAGE_MODEL_INSTRUCTION = re.compile(
    r"^\s*(?:(?:please\s+)?(?:use|choose|select)\s+(?:"
    r"""(?:the\s+)?(?:image\s+model\s+|model\s+(?=named\b|called\b|default\b|["“„'‘]))"""
    r"(?:(?:named|called)\s+)?"
    r"|(?P<bare_model>(?:the\s+)?model\s+))"
    r"|(?:proszę\s+)?(?:użyj|wybierz)\s+modelu\s+)",
    re.IGNORECASE,
)
IMAGE_INSTRUCTION_BOUNDARY = re.compile(
    r""""[^"]*(?:"|\Z)|[“„][^”]*(?:”|\Z)|(?<!\w)'[^']*(?:'|\Z)|‘[^’]*(?:’|\Z)"""
    r"|(?P<separator>[.!?](?=\s|$)|[;\n])"
)
DELEGATED_IMAGE_MODEL = re.compile(r"(?:the\s+)?default\s+(?:image\s+)?model", re.IGNORECASE)
MODEL_NAME_QUOTES = "\"“”„'‘’"
EXPLICIT_IMAGE_RENDER = re.compile(
    rf"(?P<label>{IMAGE_MODEL_LABEL})?"
    r"(?P<model>[^;\n]{1,200}?)"
    r"(?:\s+(?:with|at)\s+(?P<width>[0-9]{1,5})\s*[x×]\s*(?P<height>[0-9]{1,5})"
    r"(?:\s+(?:resolution|pixels?))?)?"
    r"(?:\s+(?:and|with|at)\s+(?P<steps>[0-9]{1,5}|[a-z]+(?:[ -][a-z]+){0,3})"
    r"\s+(?:inference\s+)?steps?)?\s*[.!?]?\s*$",
    re.IGNORECASE,
)
STEP_UNITS = {
    word: index
    for index, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
        "sixteen seventeen eighteen nineteen".split()
    )
}
STEP_TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))


class ImageModelSelectionError(ProviderError):
    """The explicitly requested image model cannot be used for this request."""


@dataclass(frozen=True)
class UserImageRender:
    """A recorded selection, with a null model for deliberate delegation."""

    model: str | None
    settings: dict[str, int]


def identity(session, identifier, mode, *, accepted_name=None):
    _, frozen = frozen_model(session, identifier, mode)
    # Older queued catalogs include their original display label in the digest.
    if frozen is not None and accepted_name is not None:
        frozen["name"] = accepted_name
    return hashlib.sha256(json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _image_model_matches(catalog, reference, *, session=None):
    """Find exact IDs and names. At intake the registry extends the built-in catalog."""
    if reference in LEGACY or REGISTRY_ID.fullmatch(reference):
        identifier = reference.lower()
        return [identifier] if session is not None or identifier in catalog else []
    matches = model_aliases(catalog, reference)
    if session is not None:
        matches.extend(definition_reference_ids(session, "image", reference))
    return matches


def _same_selectable_image_model(catalog, first, second, *, session=None):
    matches = _image_model_matches(catalog, first, session=session)
    if len(matches) != 1 or matches != _image_model_matches(catalog, second, session=session):
        return False
    if session is None:
        return True
    try:
        return choice(session, matches[0])["available"]
    except HTTPException:
        return False


def inventory(session, prompt=""):
    configured = defaults(session)
    preferred = [value for value in configured["choices"].values() if value not in LEGACY]
    explicit = _requested_render(prompt, LEGACY, session=session)
    if (name := explicit.get("model")) is not None and name not in LEGACY:
        matches = _image_model_matches(LEGACY, name, session=session)
        if len(matches) > 1:
            explicit["ambiguous_model"] = True
        elif matches and matches[0] not in LEGACY:
            preferred = [*matches, *preferred]
    registered = prompt_choices(
        session,
        "image",
        prompt,
        preferred=preferred,
        limit=MAX_REGISTERED_CHOICES,
    )
    models = {}
    for identifier in (*LEGACY, *registered):
        try:
            item = choice(session, identifier)
            fingerprint = identity(session, identifier, item["modes"][0]) if item["available"] else None
        except HTTPException:
            continue
        if item["available"]:
            models[identifier] = {
                key: item[key]
                for key in (
                    "id",
                    "name",
                    "backend",
                    "modes",
                    "definition_id",
                    "maximum_references",
                    "presets",
                )
                if key in item
            }
            models[identifier]["identity"] = fingerprint
            if item["backend"] == "qwen":
                models[identifier]["edit_capabilities"] = {
                    "conditioning": "instruction-native",
                    "preferred_for": "Changes to the shape or relative proportions of the subject itself, even in identical framing; changed arrangement, visible extent, and arbitrary multi-reference instructions.",
                }
            elif item["backend"] == "krea2":
                models[identifier]["edit_capabilities"] = {
                    "conditioning": "reference-conditioned identity/general-edit LoRAs",
                    "preferred_for": "Surface, texture and style variations where the existing subject geometry should carry over.",
                    "caution": "Strong reference conditioning can also copy the original proportions. Preserving recognizable features does not require copying all geometry; not the preferred automatic choice for structural reconstruction or expanding visible extent. Two-reference training uses scene plus identity, not arbitrary independent views.",
                }
    catalog = {"models": models, "defaults": configured}
    if explicit:
        catalog["requested_render"] = explicit
    return catalog


def source_profile(session, artifact_ids):
    if not artifact_ids:
        return {}
    seen = set()
    aid = artifact_ids[0]
    for _ in range(8):
        if aid in seen:
            return {}
        seen.add(aid)
        artifact = session.get(Artifact, aid)
        source = session.get(Run, artifact.run_id) if artifact and artifact.run_id else None
        if (
            source is None
            or artifact.owner_id != source.owner_id
            or source.status != "succeeded"
            or source.executor_type != "photo_pipe"
        ):
            return {}
        if source.parameters.get("mode") != "upscale":
            break
        parents = source.parameters.get("parent_artifact_ids", [])
        if not parents:
            return {}
        aid = parents[0]
    else:
        return {}
    return {
        **{key: value for key, value in source.parameters.items() if key in PROFILE_FIELDS},
        "source_mode": source.parameters.get("mode"),
    }


def _step_count(value):
    if value.isdecimal():
        return int(value)
    words = value.casefold().replace("-", " ")
    hundred, separator, remainder = words.partition(" hundred")
    base = 0
    if separator:
        if not 1 <= STEP_UNITS.get(hundred, 0) <= 9:
            return None
        base = STEP_UNITS[hundred] * 100
        words = remainder.strip().removeprefix("and ") or "zero"
    if words in STEP_UNITS:
        return base + STEP_UNITS[words]
    tens, _, unit = words.partition(" ")
    if tens in STEP_TENS and (not unit or 1 <= STEP_UNITS.get(unit, 0) <= 9):
        return base + STEP_TENS[tens] + STEP_UNITS.get(unit, 0)
    return None


def _image_model_clause(instruction):
    clause = model_directive(instruction)
    if clause:
        return clause
    match = POLISH_IMAGE_MODEL_DIRECTIVE.fullmatch(instruction)
    if match is None or re.search(r"\b(?:nie|bez|zamiast)\s*$", match["subject"], re.IGNORECASE):
        return ""
    selection = match["selection"].strip()
    return f"model {selection}" if match["label"] else selection


def _standalone_image_model_clause(sentence, catalog, *, session=None):
    field = IMAGE_MODEL_FIELD.match(sentence)
    if field is not None:
        return f"model {sentence[field.end() :].strip()}"
    match = IMAGE_MODEL_INSTRUCTION.match(sentence)
    if match is None:
        return ""
    reference = sentence[match.end() :].strip()
    clause = f"model {reference}"
    if match["bare_model"]:
        render = EXPLICIT_IMAGE_RENDER.fullmatch(clause)
        if render is None:
            return ""
        has_settings = render["width"] is not None or (
            render["steps"] is not None and _step_count(render["steps"]) is not None
        )
        # A settings-free abbreviated command needs an exact known model reference.
        if not (
            has_settings
            or model_aliases(catalog, reference)
            or (
                session is not None
                and named_definition_ids(
                    session, "image", reference, ModelDefinition.status == "registered", limit=1
                )
            )
        ):
            return ""
    return clause


def _instruction_clauses(instruction):
    start = 0
    for token in IMAGE_INSTRUCTION_BOUNDARY.finditer(instruction):
        if token["separator"]:
            yield instruction[start : token.start()], token["separator"]
            start = token.end()
    yield instruction[start:], ""


def image_instruction_without_model_fields(instruction):
    """Keep labelled model options out of the planner's semantic instruction."""
    routed = "".join(
        text + separator
        for text, separator in _instruction_clauses(instruction)
        if IMAGE_MODEL_FIELD.match(text) is None
    )
    return (routed.strip() or instruction) if routed != instruction else instruction


def _image_model_clauses(instruction, catalog, *, session=None):
    sentences = [text for text, _ in _instruction_clauses(instruction)]
    standalone = [
        _standalone_image_model_clause(sentence, catalog, session=session) for sentence in sentences
    ]
    if not any(standalone):
        # Keep the original inline grammar, including unquoted model names with periods.
        return [_image_model_clause(instruction)]
    return [
        clause or _image_model_clause(sentence)
        for sentence, clause in zip(sentences, standalone, strict=True)
    ]


def _explicit_render(clause, catalog, *, session=None):
    match = EXPLICIT_IMAGE_RENDER.fullmatch(clause)
    if match is None:
        return {}
    supplied = match["model"].strip()
    delegated = not match["label"] and DELEGATED_IMAGE_MODEL.fullmatch(supplied) is not None
    name = supplied.strip(MODEL_NAME_QUOTES).strip()
    known = model_aliases(catalog, name)
    versioned = match["width"] and re.fullmatch(r"[\w.-]+\s+v[0-9]+(?:\.[0-9]+)*", name, re.I)
    labelled = (
        match["label"] and re.fullmatch(r"[\w .:-]+", name) and not re.search(r"\b(?:and|or)\b", name, re.I)
    )
    if not (
        delegated
        or known
        or name.casefold() == "default"
        or versioned
        or labelled
        or REGISTRY_ID.fullmatch(name)
        or session is not None
        and named_definition_ids(session, "image", name, include_removed=True, limit=1)
    ):
        return {}
    explicit = {"model": None if delegated else name}
    if match["width"]:
        explicit.update(width=int(match["width"]), height=int(match["height"]))
    if match["steps"] and (steps := _step_count(match["steps"])) is not None:
        explicit["steps"] = steps
    return explicit


def _unresolved_model_clause(clause, catalog):
    if re.match(IMAGE_MODEL_LABEL, clause, re.IGNORECASE):
        return True
    alternatives = re.split(
        r"\s+(?:and|or)\s+", re.sub(r"^either\s+", "", clause, flags=re.IGNORECASE), flags=re.IGNORECASE
    )
    if len(alternatives) < 2:
        return False
    names = [item.strip().rstrip(".!?").strip(MODEL_NAME_QUOTES).strip() for item in alternatives]
    return any(name.casefold() == "default" or model_aliases(catalog, name) for name in names)


def _requested_render(instruction, catalog, *, session=None):
    requested = {}
    unresolved = False
    for clause in _image_model_clauses(instruction, catalog, session=session):
        settings = _explicit_render(clause, catalog, session=session)
        if not settings:
            unresolved = unresolved or _unresolved_model_clause(clause, catalog)
            continue
        previous_model, model = requested.get("model"), settings["model"]
        if (
            previous_model is not None
            and model is not None
            and previous_model != model
            and _same_selectable_image_model(catalog, previous_model, model, session=session)
        ):
            settings["model"] = previous_model
        if any(key in requested and requested[key] != value for key, value in settings.items()):
            return {"conflicting_choices": True}
        requested.update(settings)
    if unresolved:
        return {"conflicting_choices": True} if requested else {"unresolved_model": True}
    return requested


def bind_requested_render_settings(root, outcomes):
    snapshot = root.parameters.get("controller_image_catalog") or {}
    catalog = snapshot.get("models", {})
    images = [item for item in outcomes if item.kind == "image"]
    independent_generation = (
        len(images) == 1
        and images[0].reference_mode == "independent"
        and all(item.kind in {"text", "image"} for item in outcomes)
    )
    requested = {}
    default_model = None
    if independent_generation:
        image = images[0]
        instruction = root.parameters.get("content", "")
        requested = snapshot.get("requested_render") or _requested_render(instruction, catalog)
        default_model = snapshot.get("defaults", {}).get("choices", {}).get("t2i")
        if requested.get("conflicting_choices"):
            raise ImageModelSelectionError(
                "The requested image choices conflict. Choose an installed model by exact name or ID "
                "and one set of render settings."
            )
        user_render = (
            UserImageRender(
                model=requested["model"],
                settings={key: requested[key] for key in ("width", "height", "steps") if key in requested},
            )
            if "model" in requested
            else None
        )
        if user_render is not None and (user_render.model is not None or snapshot.get("defaults")):
            if requested.get("ambiguous_model"):
                raise ImageModelSelectionError(
                    f"Image model {user_render.model!r} is ambiguous. Choose an installed model by its exact ID."
                )
            proposed = image.render.model_dump() if image.render is not None else {}
            image.render = ImageRenderIntent.model_validate(
                {**proposed, "model": user_render.model, **user_render.settings}
            )
        elif snapshot.get("defaults") and image.render is not None and image.render.model == "default":
            if requested.get("unresolved_model"):
                raise ImageModelSelectionError(
                    "Could not verify the requested image model. Choose an installed model by exact name or ID."
                )
            # Only the planner's placeholder can delegate selection to the configured profile.
            image.render.model = None
    automatic_model_replaced = False
    for outcome in outcomes:
        render = outcome.render
        if render is None:
            continue
        # Reject unsupported explicit values outside the planner's schema repair loop.
        for field, validator in (
            ("width", DIMENSION_VALIDATOR),
            ("height", DIMENSION_VALIDATOR),
            ("steps", STEPS_VALIDATOR),
        ):
            value = getattr(render, field)
            if value is not None:
                try:
                    validator.validate_python(value)
                except ValidationError as exc:
                    rule = exc.errors(include_input=False)[0]["msg"]
                    raise ProviderError(f"Image {field} {value} is unsupported. {rule}.") from exc
        if render.model is None:
            continue
        name = render.model
        matches = _image_model_matches(catalog, name)
        if len(matches) != 1 or (
            independent_generation and "t2i" not in catalog[matches[0]].get("modes", ())
        ):
            if (
                independent_generation
                and requested.get("model") is None
                and not requested.get("unresolved_model")
                and "t2i" in catalog.get(default_model, {}).get("modes", ())
            ):
                # A planner guess is not an explicit user model selection. Bind
                # the captured default so a later tool proposal cannot replace it.
                matches = [default_model]
                automatic_model_replaced = True
            else:
                error_type = ImageModelSelectionError if independent_generation else ProviderError
                raise error_type(
                    f"Image model {name!r} is unavailable or ambiguous. "
                    "Choose an installed model by exact name or ID."
                )
        [alias] = matches
        if catalog[alias]["backend"] == "krea2":
            try:
                validate_krea_render_limits(width=render.width, height=render.height, steps=render.steps)
            except ValueError as exc:
                raise ProviderError(str(exc)) from exc
        render.model = alias
    return automatic_model_replaced


def request_profile(session, root, args, mode, artifact_ids, *, inherit_source=False, render=None):
    catalog = root.parameters.get("controller_image_catalog")
    controls = {
        key: getattr(args, key, None) for key in CONTROL_FIELDS if getattr(args, key, None) is not None
    }
    if not catalog:
        if controls:
            raise ValueError("Reference controls require a current frozen image model catalog")
        return {}
    verified = bool(
        root.parameters.get("controller_verified_edits")
        and mode in {"img2img", "recompose"}
        and not inherit_source
    )
    default_mode = "img2img" if verified else mode
    inherited = source_profile(session, artifact_ids)
    selected = (render or {}).get("model") or getattr(args, "image_model", None)
    if selected is None and (
        inherit_source or root.parameters.get("controller_image_policy") not in CURRENT_IMAGE_POLICIES
    ):
        proposed = inherited.get("model_id") or inherited.get("backend")
        if proposed and proposed not in catalog["models"]:
            raise ValueError(
                "The source image model is unavailable; choose a compatible installed image_model"
            )
        selected = (
            proposed
            if proposed in catalog["models"] and mode in catalog["models"][proposed]["modes"]
            else catalog["defaults"]["choices"][mode]
        )
    if selected is None:
        selected = catalog["defaults"]["choices"][default_mode]
    item = catalog["models"].get(selected)
    if item is None or mode not in item["modes"]:
        raise ValueError("Choose an available compatible image_model alias from image_models")
    validate_controls(
        item["backend"],
        mode,
        controls,
        required=root.parameters.get("controller_image_policy") in CURRENT_IMAGE_POLICIES
        and not inherit_source
        and not verified,
    )
    if len(artifact_ids) > item["maximum_references"]:
        raise ValueError(
            "The selected image model does not support this many references; choose a compatible image_model"
        )
    try:
        current = choice(session, selected)
        fingerprint = (
            identity(session, selected, mode, accepted_name=item.get("name"))
            if current["available"]
            else None
        )
    except HTTPException as exc:
        raise ValueError("The selected image model became unavailable; review the model choice") from exc
    if (not current["available"] or fingerprint != item["identity"]) or any(
        current.get(key) != item.get(key)
        for key in ("backend", "definition_id", "modes", "presets", "maximum_references")
    ):
        raise ValueError("The selected image model changed or became unavailable; review the model choice")
    values = {"backend": item["backend"]}
    values.update(item.get("presets", {}).get(mode, {}))
    if item.get("definition_id"):
        values["model_id"] = item["definition_id"]
    if (
        inherited.get("source_mode") == mode
        and inherited.get("backend") == item["backend"]
        and inherited.get("model_id") == values.get("model_id")
    ):
        values.update(
            {key: value for key, value in inherited.items() if key in PROFILE_FIELDS and key != "seed"}
        )
    if verified:
        for key in ("width", "height", "reference_layout"):
            values.pop(key, None)
    if controls:
        values.update(controls)
    if render:
        requested = {key: value for key, value in render.items() if key != "model" and value is not None}
        if requested and (mode not in {"t2i", "recompose"} or verified):
            raise ValueError(
                "This image operation cannot apply exact render settings. Choose a supported image generation or recompose workflow."
            )
        values.update(requested)
    return values
