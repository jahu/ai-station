import contextlib
import hashlib
import io
import os
from fractions import Fraction

import av
import pytest
from ai_station_runner.video_swap_contract import Film
from ai_station_runner.video_swap_job import snapshot
from ai_station_runner.video_swap_render import render


def test_snapshot_rejects_replaced_or_linked_sources(tmp_path):
    (tmp_path / "artifacts").mkdir()
    path = tmp_path / "artifacts/sample.mp4"
    raw = b"x" * 64
    path.write_bytes(raw)
    item = Film(relative_path="artifacts/sample.mp4", size_bytes=64, sha256=hashlib.sha256(raw).hexdigest())
    with snapshot(tmp_path, item, tmp_path) as source:
        path.write_bytes(b"y" * 64)
        assert source.read() == raw
    with pytest.raises(ValueError), snapshot(tmp_path, item, tmp_path):
        pytest.fail()
    path.write_bytes(raw)
    other = tmp_path / "source"
    os.link(path, other)
    with pytest.raises(ValueError), snapshot(tmp_path, item, tmp_path):
        pytest.fail()
    path.unlink()
    path.symlink_to(other)
    with pytest.raises(ValueError), snapshot(tmp_path, item, tmp_path):
        pytest.fail()


def test_silent_film_preserves_variable_frame_timing_and_requires_audio_for_voice():
    source = io.BytesIO()
    with av.open(source, "w", format="mp4") as clip:
        video = clip.add_stream("mpeg4", rate=25)
        video.width = video.height = 64
        for pts in [0, 1, 3]:
            frame = av.VideoFrame(64, 64, "yuv420p")
            frame.time_base = Fraction(1, 25)
            frame.pts = pts
            clip.mux(video.encode(frame))
        clip.mux(video.encode())
    output = io.BytesIO()
    with pytest.raises(ValueError, match="no sound"):
        render(source, output, None, None, lambda proc, data: data)
    assert render(source, output, contextlib.nullcontext, lambda proc, image, i: image) == 3
    output.seek(0)
    with av.open(output) as file:
        assert not file.streams.audio
        assert [f.pts * f.time_base for f in file.decode(video=0)] == [0, Fraction(1, 25), Fraction(3, 25)]
        assert "AI-generated" in file.metadata["comment"]


def test_face_failure_cannot_pass_through_unmodified_pixels():
    from types import SimpleNamespace

    import numpy as np
    from ai_station_runner.video_swap_job import swap

    frame = np.zeros((64, 64, 3), np.uint8)
    for reply, expected in [(b"X", "Frame 7"), (b"F", "complete frame"), (b"", "failed")]:
        worker = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(reply))
        with pytest.raises(ValueError, match=expected):
            swap(worker, frame, 7)


def test_voice_blocks_compensate_delay_and_drop_padding():
    from types import SimpleNamespace

    import numpy as np
    from ai_station_runner.live_ipc import CLOCK, write_sync
    from ai_station_runner.video_swap_job import convert_voice

    original = np.zeros(6507, np.float32)
    original[440:1100] = 0.5
    original[5100:5640] = 0.9
    delayed = np.pad(original, (660, 3 * 4410 - len(original) - 660))
    replies = io.BytesIO()
    for i, chunk in enumerate(np.split(delayed, 3)):
        write_sync(replies, b"A" + CLOCK.pack(i, i * 200000) + chunk.astype("<f4").tobytes())
        write_sync(replies, b"J{}")
    replies.seek(0)
    worker = SimpleNamespace(stdin=io.BytesIO(), stdout=replies)
    np.testing.assert_array_equal(convert_voice(worker, original), original)
