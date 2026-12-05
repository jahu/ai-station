"""Explicit installed video choices over shared definitions and native readiness."""

from copy import deepcopy
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_scope
from app.hub_video_candidates import PROFILE, SLOT
from app.models import ModelDefinition, ModelFile
from app.runner_client import RunnerClient, RunnerError, RunnerUnavailable
from app.runtime_readiness import valid_managed_model_binding
from app.svi_models import CHECKPOINT_PROFILE as SVI_CHECKPOINT_PROFILE
from app.svi_models import checked_binding

router = APIRouter(prefix="/api/video/models", tags=["video"])
DB = Annotated[Session, Depends(session_scope, scope="function")]


class VideoProfileUnobserved(HTTPException):
    """The Runner could not return a video capability report."""


def recurrent_recipe(report=None):
    from app.svi_executor import RAM_MIB, RESOLUTIONS, geometry

    recipe = {
        "label": "SVI Pro",
        **geometry(report),
        "image_required": True,
        "memory_mib": RAM_MIB,
    }
    if report is None:
        recipe["candidate_resolutions"] = [
            {"width": width, "height": height} for width, height in RESOLUTIONS.values()
        ]
    elif report.get("generation_profiles") is not None:
        recipe["resolutions"] = [
            {"width": p["width"], "height": p["height"]} for p in report["generation_profiles"]
        ]
    return recipe


def frozen_model(session, identity, *, recheck=False):
    definition = session.get(ModelDefinition, str(identity))
    file = session.get(ModelFile, definition.file_id) if definition and definition.file_id else None
    video = definition.metadata_fields.get("video") if definition else None
    binding = video.get("binding") if isinstance(video, dict) else None
    if (
        definition is None
        or definition.category != "video"
        or (definition.status != "registered" and not recheck)
        or file is None
        or file.availability != "present"
        or not isinstance(binding, dict)
        or file.sha256 != video.get("sha256")
        or not file.sha256
        or file.relative_path != "models/store/" + file.sha256
        or binding.get("checkpoint_profile") not in (SLOT, SVI_CHECKPOINT_PROFILE)
        or (binding["checkpoint_profile"] == SLOT and not valid_managed_model_binding(binding, PROFILE))
        or binding.get("cpu_offload") is not True
        or binding.get("workload_accepted") is not True
    ):
        raise HTTPException(409, "Selected video model is unavailable or needs its reviewed workload")
    if binding["checkpoint_profile"] == SVI_CHECKPOINT_PROFILE:
        try:
            binding = checked_binding(session, file, binding)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(
                409, "The complete recurrent video model changed; inspect its installation"
            ) from exc
    return {
        "definition_id": definition.id,
        "name": definition.name,
        "binding": deepcopy(binding),
        "checkpoint": {
            "profile": binding["checkpoint_profile"],
            "relative_path": file.relative_path,
            "sha256": file.sha256,
            "size_bytes": file.size_bytes,
            "mtime": file.mtime,
            "schema_sha256": binding["schema_sha256"],
        },
    }


def same_model(first, second):
    return (
        isinstance(first, dict)
        and isinstance(second, dict)
        and {k: v for k, v in first.items() if k != "name"}
        == {k: v for k, v in second.items() if k != "name"}
    )


def validate_recurrent_observation(report, selected):
    from app.svi_executor import RAM_MIB, RESOLUTIONS, checked_recipe, generation_profile

    if (
        report.get("backend") != "wan22-svi-pro-q4"
        or report.get("native_window_frames") != 81
        or report.get("continuation_frames") != 4
    ):
        raise ValueError("The recurrent native window changed")
    checked_recipe(
        {
            **report,
            "frames": selected["frames"],
            "managed_video_gpu_indices": report.get("eligible_gpu_indices"),
        },
        {"ram_mib": RAM_MIB},
    )
    if report.get("memory_estimate_mib") != RAM_MIB:
        raise ValueError("The recurrent resource profile changed")
    if any(report.get(key) != selected[key] for key in ("width", "height")):
        raise ValueError("The recurrent output format differs from its requested profile")
    profiles = report.get("generation_profiles")
    if profiles is not None:
        allowed = [
            {"id": name, "width": width, "height": height} for name, (width, height) in RESOLUTIONS.items()
        ]
        if (
            not isinstance(profiles, list)
            or not 1 <= len(profiles) <= 2
            or any(p not in allowed for p in profiles)
            or len({p["id"] for p in profiles}) != len(profiles)
            or not any(
                p["width"] == selected["width"] and p["height"] == selected["height"] for p in profiles
            )
        ):
            raise ValueError("The advertised recurrent formats changed")
    elif generation_profile(selected) != "landscape":
        raise ValueError("Portrait requires an explicitly qualified native format")


def profile_for(
    session, identity, observed=None, *, recheck=False, requested_geometry=None, probe_timeout=20
):
    if identity is None:
        from app.video import capabilities

        return observed if observed is not None else capabilities()
    model = frozen_model(session, identity, recheck=recheck)
    recurrent = model["binding"]["checkpoint_profile"] == SVI_CHECKPOINT_PROFILE
    selected = None
    if recurrent:
        from app.executors import EXECUTORS
        from app.svi_executor import NAME

        if NAME not in EXECUTORS:
            raise HTTPException(409, "Recurrent video execution is still being qualified")
        from app.svi_executor import generation_profile, geometry

        try:
            selected = geometry(
                None
                if requested_geometry is None
                else dict(zip(("width", "height"), requested_geometry, strict=True))
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "Choose a fixed recurrent video format") from exc
    cached = observed is not None and same_model(observed.get("video_model"), model)
    if cached and recurrent:
        cached = all(observed.get(key) == selected[key] for key in ("width", "height"))
    if cached and not recurrent:
        return observed
    try:
        report = (
            observed
            if cached
            else RunnerClient(timeout=probe_timeout).request(
                "POST",
                "/v1/video/svi/model-capabilities" if recurrent else "/v1/video/model-capabilities",
                {
                    **({} if recurrent else {"checkpoint": model["checkpoint"]}),
                    "managed_runtime": model["binding"]["managed_runtime"],
                    "permissions": ["filesystem_read"],
                    **(
                        {"generation_profile": "portrait"}
                        if recurrent and generation_profile(selected) == "portrait"
                        else {}
                    ),
                },
            )
        )
    except (RunnerError, RunnerUnavailable, ValueError):
        raise VideoProfileUnobserved(
            409, "Connect the Host Runner to inspect the selected video model"
        ) from None
    if not isinstance(report, dict):
        raise VideoProfileUnobserved(409, "Connect the Host Runner to inspect the selected video model")
    if not report.get("available") or report.get("managed_runtime") != model["binding"]["managed_runtime"]:
        raise HTTPException(
            409, report.get("reason") or "The selected video model's fixed engine is unavailable"
        )
    if recurrent:
        try:
            validate_recurrent_observation(report, selected)
        except ValueError as exc:
            raise HTTPException(409, "The recurrent video recipe changed; refresh its capabilities") from exc
    return {
        **report,
        "video_model": model,
        "recommended_memory_profile": "default" if recurrent else "bounded_11g",
        **(
            {
                "configuration_source": "managed",
                "operation_recipe": recurrent_recipe(report),
            }
            if recurrent
            else {}
        ),
    }


@router.get("")
def choices(session: DB):
    items = []
    for row in session.scalars(
        select(ModelDefinition).where(ModelDefinition.category == "video").order_by(ModelDefinition.name)
    ):
        video = row.metadata_fields.get("video")
        if not isinstance(video, dict):
            continue
        current_profile = None
        try:
            model = frozen_model(session, row.id)
            if model["binding"]["checkpoint_profile"] == SVI_CHECKPOINT_PROFILE:
                current_profile = profile_for(session, row.id)
            available = True
        except HTTPException:
            available = False
        recurrent = (video.get("binding") or {}).get("checkpoint_profile") == SVI_CHECKPOINT_PROFILE
        items.append(
            {
                "id": row.id,
                "name": row.name,
                "available": available,
                "cpu_offload": True,
                **(
                    {"operation_recipe": current_profile["operation_recipe"]}
                    if recurrent and available
                    else {}
                ),
                "profile": (
                    " / ".join(
                        f"{size['width']}×{size['height']}"
                        for size in (current_profile or {})
                        .get("operation_recipe", {})
                        .get("resolutions", [{"width": 832, "height": 480}])
                    )
                    + " · 15 fps · 12 GiB GPU · 24 GiB RAM"
                )
                if recurrent
                else "1280×704 · 12 GiB GPU · 24 GiB RAM",
            }
        )
    return {"items": items}


@router.get("/{identity}/capabilities")
def selected_capabilities(identity: UUID, session: DB):
    return profile_for(session, identity)
