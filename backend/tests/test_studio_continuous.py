"""One recorded speaker, one take, independent visual cuts."""

from uuid import uuid4

import numpy as np
import pytest
from app.api import app
from app.db import session_factory
from app.engine import tick
from app.models import Run
from app.state import TERMINAL
from app.studio_audio_production import ProduceAudio, continuous_script
from app.studio_schema import Storyboard
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_studio_audio_production import generators as generators
from test_studio_audio_production import submit
from test_studio_narration import finish, read, request
from test_studio_render import draft
from test_studio_soundtrack import tone


def graphics(client):
    row, revision = draft(client, audio="voice_music")
    board = revision["storyboard"]
    shot = board["scenes"][0]
    shot.update(visual_kind="graphics", layout="title", title="Sound")
    board["scenes"] = [
        shot,
        {
            **shot,
            "narration": "Here is a waveform.",
            "narration_segments": [{"style": "curious", "text": "Here is a waveform."}],
        },
        {**shot, "narration": "Listen."},
    ]
    reply = client.post(
        f"/api/studio/materials/{row['id']}/revisions",
        json={
            "client_request_id": str(uuid4()),
            "expected_version": 2,
            "parent_revision_id": revision["id"],
            "storyboard": board,
        },
    )
    assert reply.status_code == 201, reply.text
    return row, reply.json()


def test_reference_fish_is_a_single_durable_child_with_score_and_reusable_narration(generators):
    speech, music, executors = generators
    with TestClient(app) as client:
        row, revision = graphics(client)
        sample = tone(client, 1)
        settings = dict(voice={"reference_artifact_id": sample}, timing_policy="speech")
        queued = submit(client, row, revision, **settings)
        assert queued.status_code == 202, queued.text

        def produce(queued):
            with session_factory()() as session:
                for _ in range(16):
                    tick(session, "one-take", executors=executors)
                    runs = list(session.scalars(select(Run).where(Run.task_id == queued.json()["task_id"])))
                    if all(r.status in TERMINAL for r in runs):
                        break
                assert all(r.status == "succeeded" for r in runs), [
                    (r.executor_type, r.error_message) for r in runs
                ]
                (mix,) = [r for r in runs if r.executor_type == "studio_soundtrack"]
                assert mix.parameters["request"]["timing_policy"] == "continuous"
                assert set(mix.parameters["voices"]) == {"0"}
                scenes = mix.parameters["storyboard"]["scenes"]
                assert sum(s["duration_frames"] for s in scenes) == 8 * 30 + 12
                assert scenes[1]["duration_frames"] > scenes[0]["duration_frames"]
                return mix.metadata_json["studio_revision_id"]

        measured = produce(queued)
        done = finish(client, request(client, row, measured))
        assert done["status"] == "succeeded", done.get("error_message")
        assert read(done["metadata"]["narration_artifact_id"])[0].nframes == 252 * 1600
        assert len(speech) == len(music) == 1
        assert speech[0]["text"] == "Look closer. [curious] Here is a waveform. Listen."
        assert speech[0]["reference_artifact_id"] == sample
        reuse = queued.json()["id"]
        assert (
            submit(
                client, row, revision, reuse_from_run_id=reuse, voice=settings["voice"], timing_policy="fit"
            ).status_code
            == 409
        )
        again = submit(client, row, revision, reuse_from_run_id=reuse, **settings)
        assert again.status_code == 202, again.text
        produce(again)
        assert len(speech) == len(music) == 1


def test_single_take_never_inserts_silence_between_scenes_or_drops_a_tail():
    with TestClient(app) as client:
        row, revision = graphics(client)
        voice = tone(client, 6, extra_samples=123)
        score = tone(client, 8)

        def queue(indices):
            return client.post(
                f"/api/studio/materials/{row['id']}/soundtrack",
                json={
                    "revision_id": revision["id"],
                    "client_request_id": str(uuid4()),
                    "timing_policy": "continuous",
                    "narration": [{"scene": i, "artifact_id": voice} for i in indices],
                    "music_artifact_id": score,
                },
            )

        assert queue([0, 1]).status_code == 422
        queued = queue([0])
        assert queued.status_code == 202, queued.text
        mix = finish(client, queued)
        assert mix["status"] == "succeeded", mix.get("error_message")
        done = finish(client, request(client, row, mix["metadata"]["studio_revision_id"]))
        _, clean = read(done["metadata"]["narration_artifact_id"])
        assert len(clean) == 193 * 1600
        assert not clean[:9600].any()
        assert np.min(np.abs(clean[9600 : 9600 + 6 * 48000, 0]).reshape(-1, 480).max(axis=1)) > 10000
        assert np.max(np.abs(clean[9600 + 6 * 48000 :, 0])) > 10000


@pytest.mark.parametrize("case", ["long", "fit", "no_sample", "chatterbox", "silent", "footage"])
def test_other_requests_keep_independent_cues(case):
    with TestClient(app) as client:
        _, revision = graphics(client)
    plan = Storyboard.model_validate(revision["storyboard"])
    body = ProduceAudio(
        client_request_id=uuid4(),
        revision_id=revision["id"],
        timing_policy="fit" if case == "fit" else "speech",
        voice={
            "engine": "chatterbox" if case == "chatterbox" else "fish_s2_pro",
            "reference_artifact_id": None if case == "no_sample" else uuid4(),
        },
    )
    if case == "long":
        plan.scenes[0].narration = plan.scenes[-1].narration = "a" * 750
    if case == "silent":
        plan.scenes[-1].narration = ""
    if case == "footage":
        plan.scenes[-1].visual_kind = "video"
    assert continuous_script(body, plan) is None
