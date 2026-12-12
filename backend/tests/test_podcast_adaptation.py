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
from app.podcast_adaptation import CHECK, pack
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
        if messages[0]["content"] == CHECK:
            return json.dumps({"faithful": True, "feedback": ""})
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
            res = api.post(
                "/api/audio/podcast/uploads", files={"file": ("talk.mp3", compressed(), "audio/mpeg")}
            )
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
            response = api.post(
                "/api/audio/podcast/uploads", files={"file": ("source.mp4", data, "video/mp4")}
            )
            assert response.status_code == status
            if status == 201:
                assert response.json()["mime_type"] == "video/mp4"
                assert chapters(io.BytesIO(data), tmp_path, lambda: None)[0][2] >= 32000


def test_reject_abridged_or_copied_script():
    original = "The speaker tells us about a very interesting subject. " * 6
    for text in ["A brief summary.", original[:-8]]:
        with pytest.raises(ValueError):
            pack(Script(phrases=[{"style": "calm", "text": text}]), original)
