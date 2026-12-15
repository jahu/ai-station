"""One reviewed submission creates ordinary, independently recoverable setup jobs."""

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import embedding_models, embeddings, model_setup
from app import runtime_setup_api as runtime
from app.db import read_projection
from app.dependencies import depend_on
from app.model_setup import DB, administrator, fingerprint
from app.models import Run, Task
from app.state import TERMINAL

router = APIRouter(prefix="/api/setup/presets", tags=["guided setup"])
CUDA = "llamacpp-cuda-linux-amd64-v1"
RAM_TIERS = (16, 24, 32, 48, 64, 96, 128, 192, 256)
VRAM_TIERS = (8, 10, 12, 16, 20, 24, 32, 40, 48, 64, 80, 96, 128, 192)
RECIPES = {
    "Chat engine": CUDA,
    "Studio": runtime.MOTION_PROFILE,
    "Speech": runtime.SPEECH_PROFILE,
    "Live": runtime.LIVE_PROFILE,
    "Live portrait": runtime.PORTRAIT_PROFILE,
    "Images": runtime.IMAGE_PROFILE,
    "Music": runtime.MUSIC_PROFILE,
    "Video": runtime.VIDEO_PROFILE,
    "Continuous video": runtime.SVI_PROFILE,
    "Talking videos": runtime.AVATAR_PROFILE,
    "Sound effects": runtime.EFFECTS_PROFILE,
    "Expressive voice": runtime.FISH_PROFILE,
}
CHAT = "Chat & orchestration"
TALK_MODEL = "Avatar language model"
MEMORY = "Semantic memory"
REQUIRES = {CHAT: "Chat engine", TALK_MODEL: "Chat engine", "Live portrait": "Live"}


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: str = Field(max_length=80)
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    client_request_id: UUID
    license_accepted: StrictBool
    workload_accepted: StrictBool = False


@dataclass(frozen=True)
class Tier:
    cards: tuple[int, ...]
    ram: int

    @property
    def key(self):
        if len(self.cards) > 1 and len(set(self.cards)) == 1:
            return f"{len(self.cards)}x{self.cards[0]}-{self.ram}"
        return "+".join(map(str, self.cards)) + f"-{self.ram}"

    def hardware(self, detected):
        # A smaller selection cannot borrow unselected cards or memory. Preserve
        # physical indices so a recommendation can be compared with the loader.
        devices = model_setup.ranked_gpus(detected)
        return {
            **detected,
            "gpus": [
                dict(gpu, memory_total_mib=min(gpu["memory_total_mib"], capacity * 1024))
                for gpu, capacity in zip(devices, self.cards, strict=False)
            ],
            "memory": {"total_mib": min(detected["memory"]["total_mib"], self.ram * 1024)},
        }


def tiers(catalog):
    hw = catalog["hardware"]
    devices = model_setup.ranked_gpus(hw)
    memory = (hw.get("memory") or {}).get("total_mib")
    identities = [g["uuid"] for g in devices if isinstance(g.get("uuid"), str) and g["uuid"]]
    if (
        catalog["engine_profile"] != CUDA
        or hw.get("container_gpu_ready") is False
        or type(memory) not in (int, float)
        or not math.isfinite(memory)
        or len(devices) > 16
        or len(set(identities)) != len(identities)
        or len({d["index"] for d in devices}) != len(devices)
    ):
        return {}
    # Some drivers and firmware report slightly below the nominal capacity.
    # Actual measured limits still apply to every model and native recipe.
    cards = tuple(
        max((v for v in VRAM_TIERS if v * 1024 <= d["memory_total_mib"] + 128), default=0) for d in devices
    )
    result = {}
    for count, smallest in enumerate(cards, start=1):
        if not smallest:
            break
        # Offer smaller symmetric sets as well as the actual mixed group. The
        # last choice uses all supported devices at their detected capacities.
        groups = [(v,) * count for v in (8, 12, 16, 24) if v < smallest]
        groups.append((smallest,) * count)
        if cards[0] != smallest:
            groups.append(cards[:count])
        for group in groups:
            for ram in RAM_TIERS:
                if memory >= (ram - 1) * 1024:
                    tier = Tier(group, ram)
                    result[tier.key] = tier
    return result


def skipped(area, reason, ready=False):
    return dict(area=area, state="ready" if ready else "skipped", reason=reason)


def pending(area, name, digest, licenses, size, required, **extra):
    if not licenses or not all(
        item.get("name") and (item.get("url") or "").startswith("https://") for item in licenses
    ):
        return skipped(area, "Missing license information")
    return dict(
        area=area,
        name=name,
        state="install",
        manifest_sha256=digest,
        licenses=licenses,
        download_bytes=size,
        required_bytes=required,
        **extra,
    )


def runtime_item(area, observed, tier, states):
    profile = RECIPES[area]
    recipe = observed.get("recipe") or {}
    existing = [
        v for k, v in observed.items() if k.startswith(("managed_", "existing_")) and isinstance(v, dict)
    ]
    if observed.get("usable_image") or any(v.get("available") for v in existing):
        return skipped(area, "Already available", True)
    if any(v.get("readiness") == "checking" for v in existing):
        return skipped(area, "Existing installation is being checked. Refresh before installing.")
    if recipe.get("profile") != profile or fingerprint(recipe) != observed.get("manifest_sha256"):
        return skipped(area, observed.get("installation_notice") or "Refresh the runtime catalog")
    rec = observed.get("recommendation") or {}
    # Single-device workloads still require a sufficiently large individual
    # card. A separate codec (Fish) must fit on a distinct second device.
    count = rec.get("gpu_count") or 1
    minimum = max(rec.get("minimum_vram_mib") or 0, 12288 if area == "Images" else 0)
    if (
        len(tier.cards) < count
        or tier.cards[0] * 1024 < minimum
        or (count > 1 and tier.cards[count - 1] * 1024 < (rec.get("codec_vram_mib") or minimum))
        or tier.ram * 1024 < (rec.get("minimum_ram_mib") or 0)
    ):
        return skipped(area, "Requires a larger hardware profile")
    if area == "Live portrait" and states.get("Live") == "skipped":
        return skipped(area, "The Live base runtime is unavailable")
    deferred = (
        area == "Live portrait"
        and states.get("Live") == "install"
        and observed.get("eligible_after_base")
        and not observed.get("base_runtime_available")
    )
    if not (observed.get("installation_available") or deferred) or rec.get("fits") is False:
        return skipped(area, observed.get("installation_notice") or "Unavailable on this hardware")
    storage = observed.get("storage") or {}
    total = storage.get("download_bytes", recipe.get("download_bytes", 0)) or 0
    cached = storage.get("cached_bytes_estimate", storage.get("cached_model_bytes_estimate", 0))
    licenses = observed.get("licenses") or [{"name": recipe.get("license"), "url": recipe.get("license_url")}]
    if recipe.get("cuda_license_url"):
        licenses = [*licenses, dict(name="NVIDIA CUDA", url=recipe["cuda_license_url"])]
    required = storage.get("required_bytes", recipe.get("minimum_free_bytes") or total)
    return pending(
        area,
        recipe.get("name") or area,
        observed["manifest_sha256"],
        licenses,
        max(0, total - cached),
        required + (storage.get("docker_required_bytes") or 0),
        workload=profile == runtime.SVI_PROFILE,
        notice=recipe.get("license_notice") or "",
        size_unknown=recipe.get("download_size_known") is False,
    )


def model_item(area, model, fit):
    name = model["name"] + " · " + model["quantization"]
    if model["ready_to_try"]:
        item = skipped(area, name + " is registered", True)
    else:
        size = 0 if model["model_file_id"] else model["file"]["size_bytes"]
        item = pending(
            area,
            name,
            model["manifest_sha256"],
            [dict(name=model["license"], url=model["license_url"])],
            size,
            size,
            catalog_id=model["id"],
        )
    if item["state"] != "skipped":
        item["name"] = name
        item["model_role"] = "chat" if area == CHAT else "talk"
        if area == CHAT:
            item.update(gpus=fit["gpus"], context_size=fit["context_size"])
    return item


def chat_items(catalog, tier, states):
    if states.get("Chat engine") == "skipped":
        return [skipped(CHAT, "No compatible CUDA engine")]
    hardware = tier.hardware(catalog["hardware"])
    entries = {x["id"]: x for x in catalog["entries"] if x["recommendation"]["fits"]}
    # Use the same RAM, equal layer split, KV cache and context estimates as
    # individual downloads. A summed VRAM threshold is unsafe on mixed cards.
    small = ["gemma4-12b-it-q4km", "qwen35-9b-q6k", "mlabonne-qwen3-8b-q4km", "huihui-qwen3-4b-2507-q4km"]
    large = "rvn-qwen38-27b-q4km"
    items = []
    for identity in [large, *small]:
        if identity not in entries:
            continue
        fit = model_setup.recommendation(model_setup.candidate(identity), hardware)
        if not fit["fits"]:
            continue
        items.append(model_item(TALK_MODEL if items else CHAT, entries[identity], fit))
        # The 27B file exceeds Talk's model limit. Keep a separate small
        # decoder for the dual-card speech, face and ASR pipeline.
        if identity != large or len(tier.cards) < 2 or tier.cards[1] < 12:
            break
    return items or [skipped(CHAT, "No compatible CUDA model")]


def memory_item(session):
    config = embeddings.load_setup(session)
    if any(config.get(k) for k in ("revision", "endpoint", "model", "model_id", "secret_ref")):
        return skipped(MEMORY, "Keep the current memory settings", config["backend"] == "local_cpu")
    if not embedding_models.dependencies_available():
        return skipped(MEMORY, "Local embedding engine unavailable")
    d = embedding_models.descriptor()
    return pending(
        MEMORY,
        d["name"],
        fingerprint(d),
        [dict(name=d["license"], url=d["source_url"])],
        d["size_bytes"],
        d["size_bytes"],
        notice="Activates local indexing for semantic memory.",
    )


def talk_item(session):
    from app.live import capabilities

    report = capabilities(session, mode="conversation")
    if report.get("available"):
        return skipped("Real-time conversation", "Voice, microphone and avatar services are available", True)
    return skipped(
        "Real-time conversation",
        report.get("reason")
        or "Requires the separately configured dual-GPU avatar, voice and microphone services",
    )


def build(session, profile):
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = dict(zip(RECIPES, pool.map(runtime.report, RECIPES.values()), strict=True))
    conversation = talk_item(session)
    catalog = model_setup.catalog(session)
    options = tiers(catalog)
    if not options:
        raise HTTPException(
            409, "Connect a supported Linux NVIDIA host with at least 8 GiB VRAM and 16 GiB RAM"
        )
    key = profile or next(reversed(options))
    if key not in options:
        raise HTTPException(409, "The selected hardware profile does not fit this station")
    tier = options[key]
    items = [memory_item(session)]
    states = {}
    for area, report in reports.items():
        row = runtime_item(area, report, tier, states)
        items.append(row)
        states[area] = row["state"]
        if area == "Chat engine":
            items.extend(chat_items(catalog, tier, states))
    items.append(conversation)
    jobs = [row for row in items if row["state"] == "install"]
    storage = catalog.get("storage") or {}
    needed = sum(x["required_bytes"] for x in jobs) + storage.get("headroom_bytes", 0)
    free = storage.get("free_bytes")
    review = [{k: v for k, v in row.items() if k not in {"download_bytes", "required_bytes"}} for row in jobs]
    return dict(
        profile=key,
        profiles=list(options),
        recommended=next(reversed(options)),
        items=items,
        manifest_sha256=fingerprint([key, review]),
        required_bytes=needed,
        free_bytes=free,
        download_bytes=sum(x["download_bytes"] for x in jobs),
        can_install=bool(jobs and free is not None and free >= needed),
    ), reports


@router.get("")
def catalog(session: DB, profile: str = ""):
    administrator(session)
    read_projection(session)
    return build(session, profile)[0]


def receipt(session, task):
    saved = task.metadata_json.get("setup_preset") if task else None
    if not saved:
        raise HTTPException(404, "Installation not found")
    jobs = []
    for job in saved["jobs"]:
        run = session.get(Run, job["run_id"])
        if run is None or run.task_id != job["task_id"] or run.owner_id != task.owner_id:
            raise HTTPException(404, "Installation job not found")
        jobs.append({**job, "status": run.status})
    return {
        "id": task.id,
        "profile": saved["profile"],
        "jobs": jobs,
        "finished": all(j["status"] in TERMINAL for j in jobs),
    }


@router.get("/latest")
def latest(session: DB):
    administrator(session)
    row = session.scalar(
        select(Task)
        .where(Task.metadata_json["setup_preset"]["profile"].as_string().is_not(None))
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(1)
    )
    return receipt(session, row) if row else None


def enqueue(session, item, identity, reports, body, base):
    area = item["area"]
    if area == MEMORY:
        task = Task(
            id=str(identity),
            title="Prepare local semantic memory",
            prompt="Prepare local semantic memory",
            capability="memory.embed.prepare",
            intent="",
            metadata_json={},
        )
        session.add(task)
        session.flush()
        run = embeddings.enqueue_local(
            embeddings.PrepareBody(expected_revision=0, confirm_download=True), session, task=task
        )
    elif area in {CHAT, TALK_MODEL}:
        task = model_setup.enqueue(
            model_setup.Download(
                client_request_id=identity,
                catalog_id=item["catalog_id"],
                manifest_sha256=item["manifest_sha256"],
                license_accepted=body.license_accepted,
            ),
            session,
        )
        run = session.get(Run, task.metadata_json["model_download"]["run_id"])
    else:
        observed = reports[area]
        task = runtime.enqueue(
            runtime.Prepare(
                client_request_id=identity,
                profile=RECIPES[area],
                manifest_sha256=item["manifest_sha256"],
                license_accepted=body.license_accepted,
                workload_accepted=body.workload_accepted,
            ),
            session,
            observed,
            base=base,
        )
        run = session.get(Run, task.metadata_json["runtime_preparation"]["run_id"])
    return task, run


@router.post("", status_code=202)
def prepare(body: Submission, session: DB):
    administrator(session)
    if not body.license_accepted:
        raise HTTPException(422, "Review and accept the component licenses first")
    key = str(body.client_request_id)
    read_projection(session)
    previous = session.get(Task, key)
    request = body.model_dump(mode="json")
    if previous:
        if (previous.metadata_json.get("setup_preset") or {}).get("request") != request:
            raise HTTPException(409, "This submission ID belongs to another request")
        return receipt(session, previous)
    # Release the read snapshot before probing the Runner. The subsequent
    # catalog reads start a normal serialized setup transaction.
    session.rollback()
    plan, reports = build(session, body.profile)
    if plan["manifest_sha256"] != body.manifest_sha256 or not plan["can_install"]:
        raise HTTPException(409, "Installation requirements changed. Refresh and review the plan.")
    items = [x for x in plan["items"] if x["state"] == "install"]
    if any(x.get("workload") for x in items) and not body.workload_accepted:
        raise HTTPException(422, "Review the recurrent video CPU offload and memory requirements")
    try:
        # Only one active submission per owner. The first Task is also the
        # durable receipt, with no synthetic executor or background HTTP work.
        previous = session.get(Task, key)
        if previous and (previous.metadata_json.get("setup_preset") or {}).get("request") == request:
            return receipt(session, previous)
        active = latest(session)
        if active and not active["finished"]:
            raise HTTPException(409, "A preset installation is already in progress")
        jobs = []
        runs = {}
        last = None
        for item in items:
            area = item["area"]
            task, run = enqueue(
                session, item, uuid4() if jobs else body.client_request_id, reports, body, runs.get("Live")
            )
            if not jobs:
                first = task
            required = runs.get(REQUIRES.get(area))
            if last is not None:
                depend_on(session, run, last, require_success=last is required)
            if required is not None and required is not last:
                depend_on(session, run, required)
            runs[area] = last = run
            jobs.append(dict(area=area, task_id=task.id, run_id=run.id))
        first.metadata_json = {
            **first.metadata_json,
            "setup_preset": dict(profile=body.profile, request=request, jobs=jobs),
        }
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This submission is already in use") from exc
    return receipt(session, first)
