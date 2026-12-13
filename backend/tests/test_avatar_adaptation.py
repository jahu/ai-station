"""One automatic user turn, fake native jobs, real coordinator and speech bindings."""

import io
import json
import wave
from pathlib import Path

import pytest
from app.api import app
from app.artifacts import register_file
from app.avatar_adaptation import Script, takes, verify_animation
from app.db import session_factory
from app.executors import EXECUTORS
from app.models import Artifact, Run
from app.runs import transition
from app.source_media import PublicMedia, extract_audio, unwrap
from app.state import RunStatus
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_assistant_controller import drain, finish, submit, tool
from test_assistant_controller import model as model
from test_audio import reference
from test_images import upload
from test_transcription import fake, wav
from test_whole_avatars import PROFILE


class FakeMedia:
    def __init__(self, tmp_path):
        self.root = tmp_path

    def execute(self, session, run):
        transition(session, run, RunStatus.PREPARING, event_type="executor.preparing")
        transition(session, run, RunStatus.RUNNING, event_type="executor.started")
        sound = run.executor_type == "fish_speech"
        if run.executor_type == "sonic_whole":
            verify_animation(session, run)
        path = Path(self.root) / (run.id + (".wav" if sound else ".mp4"))
        path.write_bytes(wav() if sound else b"final")
        register_file(
            session,
            source=path,
            artifact_type="audio" if sound else "video",
            mime_type="audio/wav" if sound else "video/mp4",
            original_filename=path.name,
            run_id=run.id,
            metadata={} if sound else {"frames": 25, "width": 512, "height": 384, "fps": 25},
        )
        transition(session, run, RunStatus.SUCCEEDED, event_type="run.completed")


def movie():
    import av

    raw = io.BytesIO()
    with av.open(raw, "w", format="mp4") as out:
        video = out.add_stream("mpeg4", rate=25)
        video.width = video.height = 64
        audio = out.add_stream("aac", rate=16000)
        audio.layout = "mono"
        for packet in video.encode(av.VideoFrame(64, 64, "yuv420p")) + video.encode(None):
            out.mux(packet)
        frame = av.AudioFrame(format="s16", layout="mono", samples=32000)
        frame.sample_rate = 16000
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in audio.encode(frame) + audio.encode(None):
            out.mux(packet)
    return raw.getvalue()


@pytest.mark.parametrize("linked,long", [(True, False), (False, False), (False, True)])
def test_one_turn(model, tmp_path, monkeypatch, linked, long):
    fake(monkeypatch)
    media = FakeMedia(tmp_path)
    for name in ("fish_speech", "sonic_whole", "timeline_render"):
        monkeypatch.setitem(EXECUTORS, name, media)
    monkeypatch.setattr("app.whole_avatars.capabilities", lambda: PROFILE)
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
    monkeypatch.setattr(
        "app.timelines.capabilities", lambda: {"ram_mib": 4096, "available": True, "observation": "f" * 64}
    )
    calls = []

    def download(self, source, *, player_allowed):
        calls.append((source, player_allowed))
        return movie()

    monkeypatch.setattr(PublicMedia, "download", download)
    model["outcomes"] = [{"kind": "avatar_adaptation", "description": "Retell the clip"}]
    model["decisions"] = [
        tool(
            "avatar.adapt",
            source="input:source:1" if linked else "input:video:1",
            portrait="input:image:1",
            voice="input:audio:1",
            first_seconds=1,
        ),
        finish(1),
    ]
    text = "A sentence. " * 26 if long else "Welcome!"
    from app.assistant_decisions import infer
    from app.avatar_adaptation import REVIEW

    async def review(session, run, messages, **kwargs):
        if messages[0]["content"] == REVIEW:
            return json.dumps({"faithful": True, "feedback": ""})
        return await infer(session, run, messages, **kwargs)

    monkeypatch.setattr("app.assistant_decisions.infer", review)
    model["reply"] = json.dumps({"phrases": [{"text": text, "style": "excited"}] * (2 if long else 1)})
    with TestClient(app) as api:
        portrait = upload(api)["id"]
        voice = reference(api)["id"]
        extra = (
            {}
            if linked
            else {
                "source_video_id": api.post(
                    "/api/video/uploads", files={"file": ("test.mp4", movie(), "video/mp4")}
                ).json()["id"]
            }
        )
        result = submit(
            api,
            "Retell this video "
            + ("https://l.messenger.com/l.php?u=https%3A%2F%2Fyoutu.be%2Fabcdefghijk" if linked else ""),
            image_artifact_ids=[portrait],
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
            assert speech.parameters["text"] == "[excited] " + text.strip()
            assert speech.parameters["pace"] == "fast"
            video = next(r for r in rows if r.executor_type == "sonic_whole")
            ids = video.parameters["parent_artifact_ids"]
            assert ids[0] == portrait and db.get(Artifact, ids[1]).run_id == speech.id
            assert calls == ([("https://youtu.be/abcdefghijk", True)] if linked else [])
            step = db.get(Run, result["run"]["id"]).metadata_json["controller_steps"][0]
            assert step["observation"]["produced_types"] == ["video"]
            final = db.get(Artifact, step["artifacts"][0]["snapshot"]["id"])
            if long:
                timeline = next(r for r in rows if r.executor_type == "timeline_render")
                assert final.run_id == timeline.id
                assert [c["start_frame"] for c in timeline.parameters["manifest"]["clips"]] == [0, 25]
            else:
                assert final.run_id == video.id


def test_demux_limit_and_untrusted_inputs():
    audio = extract_audio(movie(), 1, lambda: None, video_required=True)
    with wave.open(io.BytesIO(audio)) as reader:
        assert reader.getframerate() == reader.getnframes() == 16000
    with pytest.raises(ValueError):
        unwrap("https://l.messenger.com/l.php?u=http://127.0.0.1")
    with pytest.raises(ValueError):
        extract_audio(b"#EXTM3U\nfile:///etc/hosts", 1, lambda: None, video_required=True)
    with pytest.raises(ValueError):
        takes(Script(phrases=[{"style": "happy", "text": "Hello!"}]), "hello")


def test_public_read_pins_each_hop_and_discards_headers(monkeypatch):
    import httpx

    seen = []

    async def resolve(host):
        if host == "hidden.example.org":
            raise ValueError("non-public")
        return ["93.184.216.34"]

    def send(self, request, **kwargs):
        seen.append(
            (
                request.url.host,
                request.headers["host"],
                request.extensions["sni_hostname"],
                request.headers.get("origin"),
            )
        )
        dest = "https://second.example.org/video" if len(seen) == 1 else "https://hidden.example.org/video"
        return httpx.Response(302, headers={"Location": dest}, request=request)

    monkeypatch.setattr("app.source_media.public_addresses", resolve)
    monkeypatch.setattr(httpx.Client, "send", send)
    with pytest.raises(ValueError, match="non-public"):
        PublicMedia(lambda: None).read(
            "https://first.example.org/video", headers={"Origin": "https://first.example.org"}
        )
    assert seen == [
        ("93.184.216.34", "first.example.org", "first.example.org", "https://first.example.org"),
        ("93.184.216.34", "second.example.org", "second.example.org", None),
    ]
    with pytest.raises(ValueError, match="player metadata"):
        PublicMedia(lambda: None).read("https://second.example.org/video", player=b"{}")


def test_failed_adaptation_cannot_substitute_search_or_recording(model, monkeypatch):
    def unavailable(*a, **kw):
        raise ValueError("private signed URL")

    monkeypatch.setattr(PublicMedia, "download", unavailable)
    model["outcomes"] = [{"kind": "avatar_adaptation", "description": "A retelling"}]
    model["decisions"] = [
        tool("avatar.adapt", source="input:source:1", portrait="input:image:1", voice="input:audio:1")
    ]
    with TestClient(app) as api:
        result = submit(
            api,
            "Adapt https://video.example.org/1.mp4",
            image_artifact_ids=[upload(api)["id"]],
            audio_artifact_id=reference(api)["id"],
            web_search={"enabled": True},
        )
        drain()
        with session_factory()() as db:
            root = db.get(Run, result["run"]["id"])
            assert root.status == "failed" and root.error_type == "AvatarAdaptationFailed"
            assert "private signed URL" not in root.error_message
            assert "Attach an MP4" in root.error_message
            assert [step["tool"] for step in root.metadata_json["controller_steps"]] == ["avatar.adapt"]
            decision = db.scalar(select(Run).where(Run.executor_type == "assistant_decision"))
            assert list(decision.parameters["decision_context"]["tools"]) == ["avatar.adapt"]


@pytest.mark.parametrize(
    "executor,expected",
    [
        ("avatar_source", "interrupted"),
        ("avatar_adaptation", "queued"),
        ("avatar_script", "queued"),
        ("podcast_source", "interrupted"),
        ("podcast_adaptation", "queued"),
        ("podcast_script", "queued"),
    ],
)
def test_lost_worker_keeps_stage_identity_without_replaying_network(session, executor, expected):
    from datetime import timedelta

    from app.db import utcnow
    from app.recovery import recover_stale
    from app.runs import create_run, create_task

    task = create_task(session, title="Retelling", prompt="Test", capability="assistant.orchestrate")
    stage = create_run(
        session,
        task,
        run_type="tool",
        executor_type=executor,
        execution_target="container",
        capability="assistant.tool",
        parameters={"location": "local"},
        metadata={"current": "prior-stage"},
    )

    def lose():
        transition(session, stage, RunStatus.CLAIMED, event_type="run.claimed")
        stage.lease_expires_at = utcnow() - timedelta(seconds=30)
        session.commit()
        assert stage.id in recover_stale(session)
        assert stage.metadata_json["current"] == "prior-stage"

    lose()
    assert stage.status == expected
    if expected == "queued":
        lose()
        assert stage.status == "interrupted"


def test_review_corrects_false_attribution_before_speech(monkeypatch):
    from types import SimpleNamespace

    from app.avatar_adaptation import REVIEW, compose

    drafts = []
    reviews = []

    async def infer(session, run, messages):
        body = json.loads(messages[1]["content"])
        if messages[0]["content"] == REVIEW:
            reviews.append(body["draft"])
            return json.dumps({"faithful": len(reviews) == 2, "feedback": "Avoid naming a speaker."})
        drafts.append(body)
        return json.dumps(
            {
                "phrases": [
                    {
                        "text": "They say so." if "correction" in body else "The manager says so.",
                        "style": "curious",
                    }
                ]
            }
        )

    monkeypatch.setattr("app.assistant_decisions.infer", infer)
    monkeypatch.setattr("app.events.append_event", lambda *a: None)
    result = compose(None, SimpleNamespace(id="script"), {"transcript": "Someone said it."})
    assert reviews == ["The manager says so.", "They say so."]
    assert drafts[1]["correction"] == "Avoid naming a speaker."
    assert result == ["[curious] They say so."]


def test_stop_during_media_read_starts_no_transcription(model, monkeypatch):
    from app.runs import request_cancel

    def stop(self, source, *, player_allowed):
        with session_factory()() as db:
            request_cancel(db, db.scalar(select(Run).where(Run.executor_type == "assistant_controller")))
            db.commit()
        return movie()

    monkeypatch.setattr(PublicMedia, "download", stop)
    model["outcomes"] = [{"kind": "avatar_adaptation", "description": "A retelling"}]
    model["decisions"] = [
        tool("avatar.adapt", source="input:source:1", portrait="input:image:1", voice="input:audio:1")
    ]
    with TestClient(app) as api:
        result = submit(
            api,
            "Adapt https://video.example.org/1.mp4",
            image_artifact_ids=[upload(api)["id"]],
            audio_artifact_id=reference(api)["id"],
            web_search={"enabled": True},
        )
        drain()
        with session_factory()() as db:
            assert db.get(Run, result["run"]["id"]).status == "canceled"
            assert db.scalar(select(Run).where(Run.executor_type == "avatar_source")).status == "canceled"
            assert not db.scalar(select(Run).where(Run.executor_type == "whisper_transcribe"))


def test_upload_size_limit_precedes_multipart_parsing():
    with TestClient(app) as api:
        response = api.post("/api/video/uploads", headers={"Content-Length": str(97 * 1024**2)})
        assert response.status_code == 413 and "96 MiB" in response.text
        assert api.post("/api/video/uploads", files={"file": ("file.mp4", b"not a video")}).status_code == 422


def test_public_metadata_uses_only_permitted_transport(monkeypatch):
    from yt_dlp.extractor.youtube import YoutubeIE
    from yt_dlp.networking import Request
    from yt_dlp.networking.exceptions import TransportError

    requests = []

    def read(self, url, **kwargs):
        requests.append((url, kwargs))
        return url, {}, b"data"

    def extract(self, url):
        self._downloader.urlopen(
            Request(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                data=b"{}",
                headers={"Authorization": "secret", "Cookie": "secret", "Content-Type": "application/json"},
            )
        )
        return {
            "formats": [
                {"url": "https://media.example.org/other", "acodec": "none", "ext": "mp4"},
                {"url": "http://127.0.0.1/audio", "vcodec": "none", "ext": "webm", "abr": 256},
                {"url": "https://media.example.org/audio", "vcodec": "none", "ext": "webm", "filesize": 4},
            ]
        }

    monkeypatch.setattr(YoutubeIE, "extract", extract)
    monkeypatch.setattr(PublicMedia, "read", read)
    reader = PublicMedia(lambda: None)
    source = "https://youtu.be/abcdefghijk"
    with pytest.raises(TransportError):
        reader.download(source, player_allowed=False)
    assert not requests
    assert reader.download(source, player_allowed=True) == b"data"
    assert len(requests) == 2
    assert requests[0][1]["player"] == b"{}"
    assert {key.lower() for key in requests[0][1]["headers"]} == {"content-type"}
    assert requests[1] == ("https://media.example.org/audio", {"headers": {"Range": "bytes=0-3"}})


def test_platform_access_denial_does_not_retry_or_publish_private_url(monkeypatch):
    from app.source_media import MediaUnavailable
    from yt_dlp.extractor.vimeo import VimeoIE
    from yt_dlp.utils import ExtractorError

    calls = []

    def extract(self, url):
        calls.append(url)
        raise ExtractorError("Sign in at https://example.org/private-info", expected=True)

    monkeypatch.setattr(VimeoIE, "extract", extract)
    source = "https://vimeo.com/1234567"
    with pytest.raises(MediaUnavailable, match="access verification") as failure:
        PublicMedia(lambda: None).download(source, player_allowed=False)
    assert calls == [source] and "private-info" not in str(failure.value)
