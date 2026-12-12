"""Automatic podcast turns with real media codecs and fake native workers."""

import io
import json
import wave

import av
import pytest
from app.api import app
from app.db import session_factory
from app.executors import EXECUTORS
from app.models import Artifact, Run
from app.podcast_adaptation import CHECK, RESTORE, pack
from app.podcast_media import chapters, source_file
from app.source_media import PublicMedia
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_assistant_controller import drain, finish, submit, tool
from test_assistant_controller import model as model
from test_audio import reference
from test_avatar_adaptation import FakeMedia, Script, movie
from test_transcription import fake, wav


def compressed(seconds=1):
    raw = io.BytesIO()
    with av.open(raw, "w", format="mp3") as out:
        audio = out.add_stream("libmp3lame", rate=16000)
        audio.layout = "mono"
        frame = av.AudioFrame(format="s16", layout="mono", samples=16000 * seconds)
        frame.sample_rate = 16000
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in audio.encode(frame) + audio.encode(None):
            out.mux(packet)
    return raw.getvalue()


def setup(monkeypatch, model, tmp_path, source, voice="input:audio:1"):
    fake(monkeypatch)
    monkeypatch.setitem(EXECUTORS, "fish_speech", FakeMedia(tmp_path))
    monkeypatch.setattr(
        "app.fish_speech.capabilities",
        lambda: {
            "engines": {
                "fish_s2_pro": {
                    "available": True,
                    "profile": "fish_s2_bf16_dual_v1",
                    "ram_mib": 24576,
                    "gpu_count": 2,
                    "observation": "a" * 64,
                }
            }
        },
    )
    model["outcomes"] = [{"kind": "podcast", "description": "Retell the whole podcast"}]
    model["decisions"] = [tool("podcast.adapt", source=source, voice=voice), finish(1)]
    from app.assistant_decisions import infer

    async def review(session, run, messages, **kwargs):
        if messages[0]["content"] == RESTORE:
            return json.dumps({"topic": "Greetings", "repairs": []})
        if messages[0]["content"] == CHECK:
            return json.dumps({"attribution": "Same speaker", "discrepancies": [], "faithful": True})
        return await infer(session, run, messages, **kwargs)

    monkeypatch.setattr("app.assistant_decisions.infer", review)
    model["reply"] = json.dumps({"phrases": [{"text": "Welcome!", "style": "warm"}]})


@pytest.mark.parametrize("linked", [True, False])
def test_one_complete_mp3(model, monkeypatch, tmp_path, linked):
    setup(monkeypatch, model, tmp_path, "input:source:1" if linked else "input:audio:2")
    calls = []

    def download(self, source, *, player_allowed):
        calls.append((source, player_allowed))
        self.destination.write(compressed())

    monkeypatch.setattr(PublicMedia, "download", download)
    with TestClient(app) as api:
        voice = reference(api)["id"]
        extra = {}
        if not linked:
            res = api.post("/api/audio/podcast/uploads", content=compressed())
            assert res.status_code == 201, res.text
            extra = {"source_podcast_id": res.json()["id"]}
        result = submit(
            api,
            "Retell this podcast " + ("https://example.com/talk.mp3" if linked else ""),
            audio_artifact_id=voice,
            web_search={"enabled": linked},
            **extra,
        )
        drain()
        with session_factory()() as db:
            rows = list(db.scalars(select(Run).where(Run.task_id == result["task_id"])))
            assert all(r.status == "succeeded" for r in rows), [
                (r.executor_type, r.error_message) for r in rows
            ]
            speech = next(r for r in rows if r.executor_type == "fish_speech")
            assert speech.parameters["reference_artifact_id"] == voice
            assert speech.parameters["text"] == "[warm] Welcome!"
            step = db.get(Run, result["run"]["id"]).metadata_json["controller_steps"][0]
            assert step["observation"]["produced_types"] == ["audio"]
            assert len(step["artifacts"]) == 1
            snapshot = step["artifacts"][0]["snapshot"]
            final = db.get(Artifact, snapshot["id"])
            assert final.mime_type == "audio/mpeg"
            assert final.metadata_json["samples"] == 44100
            with source_file(snapshot) as src, av.open(src, "r", format="mp3") as mp3:
                assert sum(f.samples for f in mp3.decode(audio=0)) == 44100
            assert calls == ([("https://example.com/talk.mp3", False)] if linked else [])


@pytest.mark.parametrize("recording", [lambda: compressed(126), lambda: wav(126)])
def test_contiguous_chapters(tmp_path, recording):
    parts = chapters(io.BytesIO(recording()), tmp_path, lambda: None)
    assert len(parts) == 2
    cursor = 0
    for path, offset, length in parts:
        assert offset == cursor
        with wave.open(str(path)) as clip:
            assert clip.getnframes() == length
        cursor += length
    assert cursor == 126 * 16000


def test_mp4_and_invalid_upload(tmp_path):
    with TestClient(app) as api:
        for data, status in [(movie(), 201), (b"not a podcast", 422)]:
            response = api.post("/api/audio/podcast/uploads", content=data)
            assert response.status_code == status
            if status == 201:
                assert response.json()["mime_type"] == "video/mp4"
                assert chapters(io.BytesIO(data), tmp_path, lambda: None)[0][2] >= 32000


def test_reject_abridged_or_copied_script():
    original = "The speaker tells us about a very interesting subject. " * 6
    for text in ["A brief summary.", original[:-8]]:
        with pytest.raises(ValueError):
            pack(Script(phrases=[{"style": "calm", "text": text}]), original)


def test_podcast_download_cancellation_stops_before_transcription(model, monkeypatch, tmp_path):
    from app.runs import request_cancel

    setup(monkeypatch, model, tmp_path, "input:source:1")

    def cancel(self, source, *, player_allowed):
        with session_factory()() as db:
            request_cancel(db, db.scalar(select(Run).where(Run.executor_type == "assistant_controller")))
            db.commit()
        self.destination.write(compressed())

    monkeypatch.setattr(PublicMedia, "download", cancel)
    with TestClient(app) as api:
        result = submit(
            api,
            "Retell https://example.com/podcast.mp3",
            audio_artifact_id=reference(api)["id"],
            web_search={"enabled": True},
        )
        drain()
        with session_factory()() as db:
            assert db.get(Run, result["run"]["id"]).status == "canceled"
            assert not db.scalar(
                select(Run).where(Run.executor_type.in_(["whisper_transcribe", "fish_speech"]))
            )
            assert not db.scalar(
                select(Artifact).where(Artifact.metadata_json["operation"].as_string() == "podcast.chapter")
            )


def test_wrong_voice_sample_or_speech_text_cannot_be_published(model, monkeypatch, tmp_path):
    from app.podcast_adaptation import verify_speech

    setup(monkeypatch, model, tmp_path, "input:audio:2")

    class WrongVoice(FakeMedia):
        def execute(self, session, run):
            verify_speech(session, run)
            run.parameters = {**run.parameters, "text": "Unreviewed replacement"}
            with pytest.raises(ValueError, match="ordered script"):
                verify_speech(session, run)
            super().execute(session, run)

    monkeypatch.setitem(EXECUTORS, "fish_speech", WrongVoice(tmp_path))
    with TestClient(app) as api:
        source = api.post("/api/audio/podcast/uploads", content=compressed()).json()
        result = submit(
            api, "Retell the podcast", audio_artifact_id=reference(api)["id"], source_podcast_id=source["id"]
        )
        drain()
        with session_factory()() as db:
            root = db.get(Run, result["run"]["id"])
            assert root.status == "failed" and root.error_type == "PodcastAdaptationFailed"
            assert not db.scalar(
                select(Artifact).where(Artifact.metadata_json["operation"].as_string() == "podcast.adapt")
            )


def test_large_podcast_size_check_and_truncated_body():
    from app.podcast_media import MAX_SOURCE

    with TestClient(app) as api:
        response = api.post("/api/audio/podcast/uploads", headers={"Content-Length": str(MAX_SOURCE + 1)})
        assert response.status_code == 413
        response = api.post(
            "/api/audio/podcast/uploads", content=wav(), headers={"Content-Length": str(1024**3)}
        )
        assert response.status_code == 422
        with session_factory()() as db:
            assert not db.scalar(
                select(Artifact).where(Artifact.metadata_json["operation"].as_string() == "podcast.input")
            )


def test_voice_and_episode_cannot_be_swapped(model, monkeypatch, tmp_path):
    from app.podcast_adaptation import request_parameters

    setup(monkeypatch, model, tmp_path, "input:audio:2")
    with TestClient(app) as api:
        source = api.post("/api/audio/podcast/uploads?filename=source.mp3", content=compressed()).json()
        result = submit(
            api, "Retell the podcast", audio_artifact_id=reference(api)["id"], source_podcast_id=source["id"]
        )
        with session_factory()() as db:
            root = db.get(Run, result["run"]["id"])
            with pytest.raises(ValueError, match="separate voice"):
                request_parameters(db, root, {"source": "input:audio:1", "voice": "input:audio:2"})
            with pytest.raises(ValueError):
                request_parameters(db, root, {"source": "input:source:1", "voice": "input:audio:1"})


def test_two_sections_show_progress_and_publish_only_complete_audio(model, monkeypatch, tmp_path):
    from app.assistant_controller import controller_results
    from app.engine import tick
    from app.runner_client import RunnerClient

    setup(monkeypatch, model, tmp_path, "input:audio:2")
    original = RunnerClient.request
    durations = {}

    def request(self, method, path, payload=None):
        data = original(self, method, path, payload)
        if path == "/v1/runs/transcription":
            with source_file(payload["source"]) as src, wave.open(src, "rb") as sound:
                durations[payload["run_id"]] = sound.getnframes() / sound.getframerate()
        if path.endswith("/report"):
            data["duration_seconds"] = durations[data["run_id"]]
            data["segments"][0]["end"] = min(1, data["duration_seconds"])
        return data

    monkeypatch.setattr(RunnerClient, "request", request)
    with TestClient(app) as api:
        source = api.post("/api/audio/podcast/uploads", content=compressed(126)).json()
        result = submit(
            api, "Retell the podcast", audio_artifact_id=reference(api)["id"], source_podcast_id=source["id"]
        )
        seen = []
        for index in range(50):
            with session_factory()() as db:
                if tick(db, f"podcast-{index}") is None:
                    break
            with session_factory()() as db:
                root = db.get(Run, result["run"]["id"])
                view = controller_results(db, root)
                if view["controller_steps"]:
                    current = view["controller_steps"][0]["result"]
                    if progress := current.get("podcast_progress"):
                        assert not current["artifacts"]
                        if not seen or progress != seen[-1]:
                            seen.append(progress)
        with session_factory()() as db:
            assert not (
                errors := [
                    (row.executor_type, row.error_message)
                    for row in db.scalars(select(Run).where(Run.task_id == result["task_id"]))
                    if row.status != "succeeded"
                ]
            ), errors
        assert seen == [
            {"stage": "extract"},
            *(
                {"stage": stage, "done": done, "total": 2}
                for stage in ("transcribe", "rewrite", "narrate")
                for done in range(2)
            ),
        ]
        assert view["task_status"] == "succeeded"
        assert len(view["artifacts"]) == 1
        assert view["artifacts"][0]["metadata"]["takes"] == 2


def test_unresolved_discrepancies_block_a_positive_verdict():
    from app.podcast_adaptation import PodcastReview

    review = PodcastReview(
        attribution="The speaker heard a claim. The draft states it as established fact.",
        discrepancies=["Preserve the uncertainty."],
        faithful=True,
    )
    assert not review.approved
    assert review.feedback == "Preserve the uncertainty."


def test_speech_repairs_apply_once_and_never_renumber_or_overlap():
    from app.podcast_adaptation import prepare_transcript

    def repair(_, context, schema):
        return schema.model_validate(
            {
                "topic": "Delivery",
                "repairs": [
                    {"original": "par cel", "replacement": "parcel"},
                    {"original": "par cel arrived", "replacement": "message arrived"},
                    {"original": "32", "replacement": "42"},
                    {"original": "was", "replacement": "is"},
                    {"original": "parcel", "replacement": "box"},
                ],
            }
        )

    raw = "He was told the par cel arrived. It was 32 days late."
    value = prepare_transcript(repair, {"transcript": raw, "language": "en"})
    assert value["raw_asr"] == raw
    assert value["transcript"] == "He was told the parcel arrived. It was 32 days late."
