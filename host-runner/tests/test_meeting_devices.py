"""Desktop device contracts. No OS devices or browser needed."""

from pathlib import Path

import pytest
from ai_station_runner import meeting_devices as meeting


def test_audio_endpoints_are_separate_and_never_request_the_default_microphone():
    voice, inbound = (meeting.audio_pair(*pair) for pair in meeting.PAIRS)
    assert "node.name=localune_voice " in voice[-2] and "node.name=localune_mic " in voice[-1]
    assert "node.name=localune_meeting " in inbound[-2] and "node.name=localune_return " in inbound[-1]
    for pair in [voice, inbound]:
        assert "media.class=Audio/Sink" in pair[-2] and "media.class=Audio/Source" in pair[-1]


def test_both_camera_outputs_keep_the_label_and_a_bounded_queue():
    for device in [None, Path("/dev/video23")]:
        pipeline = meeting.pipeline_spec(device)
        assert "AI AVATAR" in pipeline and "max-buffers=1" in pipeline
        assert ("v4l2sink device=/dev/video23" if device else "media.class=Video/Source") in pipeline


def test_runner_worker_failure_releases_both_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    actions = []

    class Process:
        def terminate(self):
            actions.append("stop")

        def wait(self, timeout):
            actions.append("wait")

    monkeypatch.setattr(meeting, "start_audio", lambda children: children.extend([Process(), Process()]))

    def failed(*args):
        with pytest.raises(BlockingIOError):
            meeting.run("v4l2")
        raise RuntimeError("no devices")

    monkeypatch.setattr(meeting, "serve", failed)
    with pytest.raises(RuntimeError, match="no devices"):
        meeting.run("v4l2")
    assert actions == ["stop", "stop", "wait", "wait"]


def test_speaker_requires_a_live_link_into_the_meeting_sink():
    def node(key, name):
        return {
            "id": key,
            "type": "PipeWire:Interface:Node",
            "info": {"props": {"node.name": name, "media.class": "Audio/Sink"}},
        }

    def link(key, state="active"):
        return {"type": "PipeWire:Interface:Link", "info": {"input-node-id": key, "state": state}}

    graph = [node(10, "localune_meeting"), node(12, "localune_voice"), link(12), link(10, "paused")]
    assert meeting.speaker_route([]) == "unknown"
    assert meeting.speaker_route(graph) == "disconnected"
    assert meeting.speaker_route([*graph, link(10)]) == "connected"
    assert meeting.speaker_route([*graph, node(13, "localune_meeting"), link(10)]) == "unknown"


def test_speaker_watch_only_exposes_changes_and_recovers(monkeypatch, capsys):
    import json
    from threading import Event

    sink = {
        "id": 1,
        "type": "PipeWire:Interface:Node",
        "info": {"props": {"node.name": "localune_meeting", "media.class": "Audio/Sink"}},
    }
    graph = [sink, {"type": "PipeWire:Interface:Link", "info": {"input-node-id": 1, "state": "active"}}]
    samples = [[sink], [sink], graph, None, graph, [sink]]
    stop = Event()

    def probe(args, **kwargs):
        assert args == ["/usr/bin/pw-dump"] and kwargs["timeout"] <= 2
        value = samples.pop(0)
        if not samples:
            stop.set()
        if value is None:
            raise OSError("private diagnostic")
        return json.dumps(value)

    monkeypatch.setattr(meeting.subprocess, "check_output", probe)
    monkeypatch.setattr(stop, "wait", lambda timeout: None)
    meeting.watch_speaker(stop)
    assert capsys.readouterr().out.splitlines() == [
        "speaker disconnected",
        "speaker connected",
        "speaker unknown",
        "speaker connected",
        "speaker disconnected",
    ]
