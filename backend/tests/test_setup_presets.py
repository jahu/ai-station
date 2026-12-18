from uuid import uuid4

import pytest
from app import setup_presets as presets
from app.api import app
from app.db import control_session_factory
from app.models import Run, RunDependency
from app.runner_client import RunnerClient
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_account_private_api import accounts as accounts
from test_account_private_api import private_app as private_app

URL = "/api/setup/presets"


@pytest.fixture
def reports(monkeypatch):
    hardware = {
        "memory": {"total_mib": 31800},
        "gpus": [{"index": i, "memory_total_mib": 12288} for i in range(2)],
        "container_gpu_ready": True,
    }
    monkeypatch.setattr(RunnerClient, "hardware", lambda _: hardware)
    monkeypatch.setattr(presets.model_setup, "storage_info", lambda hardware: {"free_bytes": 512 * 1024**3})
    monkeypatch.setattr(presets.embedding_models, "dependencies_available", lambda: True)
    monkeypatch.setattr("app.live.capabilities", lambda session, mode: {"available": True})
    result = {}
    for area, profile in presets.RECIPES.items():
        recipe = {
            "name": area,
            "profile": profile,
            "license": "Test",
            "license_url": "https://example.org/license",
            "download_bytes": 800,
        }
        portrait = area == "Live portrait"
        if portrait:
            recipe["base_manifest_sha256"] = result[presets.runtime.LIVE_PROFILE]["manifest_sha256"]
        result[profile] = dict(
            recipe=recipe,
            manifest_sha256=presets.fingerprint(recipe),
            installation_available=not portrait,
            eligible_after_base=portrait,
            base_runtime_available=False,
            recommendation=dict(
                fits=True,
                minimum_vram_mib=12288 if area == "Music" else 0,
                minimum_ram_mib=24576 if area == "Video" else 0,
            ),
        )
    monkeypatch.setattr(presets.runtime, "report", result.get)
    return result


def request(plan):
    return dict(
        client_request_id=str(uuid4()),
        profile=plan["profile"],
        manifest_sha256=plan["manifest_sha256"],
        license_accepted=True,
        workload_accepted=True,
    )


def station(cards, ram=32):
    return dict(
        engine_profile=presets.CUDA,
        hardware=dict(
            memory={"total_mib": ram * 1024 - 680},
            gpus=[dict(index=i, memory_total_mib=v * 1024) for i, v in enumerate(cards)],
        ),
    )


@pytest.mark.parametrize(
    "cards,ram,expected",
    [
        ([8], 16, "8-16"),
        ([12], 32, "12-32"),
        ([24], 32, "24-32"),
        ([8, 8], 16, "2x8-16"),
        ([12, 12], 32, "2x12-32"),
        ([16, 16], 64, "2x16-64"),
        ([12, 16], 48, "16+12-48"),
        ([8, 12, 16], 32, "16+12+8-32"),
        ([24] * 4, 128, "4x24-128"),
        ([32] * 2, 96, "2x32-96"),
        ([48], 256, "48-256"),
    ],
)
def test_matching_uses_individual_cards(cards, ram, expected):
    options = presets.tiers(station(cards, ram))
    assert next(reversed(options)) == expected
    assert all(len(t.cards) <= len(cards) and t.ram <= ram for t in options.values())
    assert all(t.cards[0] <= max(cards) for t in options.values())


def test_rank_devices_conservatively():
    host = station([8, 12, 12])
    hw = host["hardware"]
    hw["gpus"][1]["memory_total_mib"] -= 16
    options = presets.tiers(host)
    assert "24-32" not in options and "3x12-32" not in options
    limited = options["2x12-32"].hardware(hw)
    assert [g["index"] for g in limited["gpus"]] == [2, 1]
    assert limited["gpus"][1]["memory_total_mib"] == 12272
    for gpu in hw["gpus"]:
        gpu["uuid"] = "same-physical-device"
    assert not presets.tiers(host)
    for gpu in hw["gpus"]:
        gpu.pop("uuid")
    hw["gpus"][1]["index"] = 2
    assert not presets.tiers(host)
    assert not presets.tiers(station([4, 4]))
    assert not presets.tiers(station([12], 8))


def test_model_fit_respects_the_selected_profile(reports):
    with TestClient(app) as api:

        def choices(profile):
            result = api.get(URL, params={"profile": profile})
            assert result.status_code == 200
            return {i["area"]: i for i in result.json()["items"]}

        dual = choices("2x12-32")
        assert dual[presets.CHAT]["catalog_id"] == "rvn-qwen38-27b-q4km"
        assert dual[presets.CHAT]["gpus"] == [0, 1]
        assert dual[presets.CHAT]["context_size"] >= 4096
        assert dual[presets.TALK_MODEL]["catalog_id"] == "gemma4-12b-it-q4km"
        single = choices("12-32")
        assert single[presets.CHAT]["catalog_id"] == "gemma4-12b-it-q4km"
        assert single[presets.CHAT]["gpus"] == [0]
        assert presets.TALK_MODEL not in single
        assert choices("2x12-16")[presets.CHAT]["catalog_id"] == "gemma4-12b-it-q4km"
        assert choices("8-16")[presets.CHAT]["catalog_id"] == "mlabonne-qwen3-8b-q4km"
        small = choices("2x8-32")
        assert small[presets.CHAT]["gpus"] == [0, 1]
        assert small[presets.CHAT]["catalog_id"] == "gemma4-12b-it-q4km"
        assert small["Music"]["state"] == small["Images"]["state"] == "skipped"


def test_unequal_cards_are_not_a_pool(reports, monkeypatch):
    hardware = station([8, 16])["hardware"]
    monkeypatch.setattr(RunnerClient, "hardware", lambda _: hardware)
    with TestClient(app) as api:
        plan = api.get(URL).json()
        assert plan["profile"] == "16+8-32"
        assert "24-32" not in plan["profiles"]
        model = next(i for i in plan["items"] if i["area"] == presets.CHAT)
        assert model["catalog_id"] == "gemma4-12b-it-q4km"
        assert model["gpus"] == [1]
        hardware["gpus"].pop(0)
        assert api.post(URL, json=request(plan)).status_code == 409
        assert api.get(URL + "/latest").json() is None


def test_separate_codec_needs_a_second_gpu_in_selected_profile(reports):
    rec = reports[presets.runtime.FISH_PROFILE]["recommendation"]
    rec.update(gpu_count=2, minimum_vram_mib=10240, codec_vram_mib=5120)
    with TestClient(app) as api:
        for key, state in (("2x12-32", "install"), ("12-32", "skipped"), ("2x8-32", "skipped")):
            plan = api.get(URL, params={"profile": key}).json()
            assert next(i for i in plan["items"] if i["area"] == "Expressive voice")["state"] == state


def test_storage_lost_after_review_prevents_submission(reports, monkeypatch):
    with TestClient(app) as api:
        plan = api.get(URL).json()
        assert plan["can_install"]
        free = plan["required_bytes"] - 1
        monkeypatch.setattr(presets.model_setup, "storage_info", lambda hardware: {"free_bytes": free})
        assert not api.get(URL).json()["can_install"]
        assert api.post(URL, json=request(plan)).status_code == 409
        assert api.get(URL + "/latest").json() is None


def test_plan_and_atomic_submission(reports):
    with TestClient(app) as api:
        plan = api.get(URL).json()
        assert plan["profile"] == "2x12-32" and plan["can_install"]
        assert plan["items"][-1]["state"] == "ready"
        body = request(plan)
        assert api.post(URL, json={**body, "license_accepted": False}).status_code == 422
        assert api.post(URL, json={**body, "workload_accepted": False}).status_code == 422
        assert api.post(URL, json={**body, "profile": "24-32"}).status_code == 409
        assert api.get(URL + "/latest").json() is None
        response = api.post(URL, json=body)
        assert response.status_code == 202, response.text
        result = response.json()
        assert result == api.post(URL, json=body).json() == api.get(URL + "/latest").json()
        assert result["profile"] == "2x12-32"
        assert api.post(URL, json=request(plan)).status_code == 409
        assert not result["finished"]
        runs = {x["area"]: x["run_id"] for x in result["jobs"]}
        assert set(runs) == set(presets.RECIPES) | {presets.MEMORY, presets.CHAT, presets.TALK_MODEL}
        with control_session_factory()() as s:
            for label, dependency in presets.REQUIRES.items():
                assert s.get(RunDependency, (runs[label], runs[dependency])).require_success
            assert not s.get(RunDependency, (runs["Live"], runs["Speech"])).require_success
            assert s.get(Run, runs[presets.CHAT]).parameters["entry"]["id"] == "rvn-qwen38-27b-q4km"
            assert s.get(Run, runs[presets.TALK_MODEL]).parameters["entry"]["id"] == "gemma4-12b-it-q4km"
            assert all(x.status == "queued" for x in s.scalars(select(Run)))


def test_downgrade_excludes_larger_models_and_stale_review(reports):
    with TestClient(app) as api:
        plan = api.get(URL + "?profile=8-16").json()
        included = {x["area"] for x in plan["items"] if x["state"] == "install"}
        assert not included.intersection({"Music", "Video", "Images"})
        reports[presets.runtime.SPEECH_PROFILE]["existing_speech"] = {"available": True}
        assert api.post(URL, json=request(plan)).status_code == 409
        assert api.get(URL + "/latest").json() is None


def test_only_admin_can_queue_and_view(accounts, reports):
    owner, alice, _ = accounts
    plan = owner.get(URL).json()
    assert alice.get(URL).status_code == 403
    assert alice.post(URL, json=request(plan)).status_code == 403
    result = owner.post(URL, json=request(plan))
    assert result.status_code == 202, result.text
    assert owner.get(URL + "/latest").json() == result.json()
    assert alice.get(URL + "/latest").status_code == 403
