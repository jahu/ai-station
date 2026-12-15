import asyncio
import time
from types import SimpleNamespace

import pytest
from ai_station_runner import microphone_avatar as camera
from ai_station_runner.live_broker import LiveBroker
from ai_station_runner.live_contract import LiveRequest
from ai_station_runner.live_ipc import read_async, write_async
from ai_station_runner.unix_sockets import unix_address
from pydantic import ValidationError
from test_live_session import request


def test_single_camera_only_contract():
    params = request(
        mode="mic_avatar", renderer="liveportrait-mic", meeting_camera="pipewire", speech_identity="b" * 64
    )
    params["managed_runtime"]["profile"] = "live-portrait-linux-x86-64-python312-v1"
    assert LiveRequest.model_validate(params).gpus == [3]
    for change in (
        dict(mode="conversation"),
        dict(renderer="flashhead-lite"),
        dict(meeting_camera=None),
        dict(recognizer="whisper-turbo-cuda"),
        dict(voice=params["image"], gpus=[3, 7]),
        dict(speech_identity=None),
        dict(gpus=[3, 3]),
    ):
        with pytest.raises(ValidationError):
            LiveRequest.model_validate({**params, **change})


def mic(index=1, kind=camera.MIC, flag=0):
    return camera.HEADER.pack(camera.MAGIC, 1, kind, index, 0) + bytes([flag]) + bytes([index]) * camera.BLOCK


def test_reject_other_avatar_commands_and_images():
    for invalid in [mic(kind=k) for k in (1, 2, 3, 4, 5, 6, 19)] + [
        mic(0),
        mic(flag=2),
        mic()[:-1],
        mic() + b"x",
        b"JPEG",
    ]:
        with pytest.raises(ValueError):
            camera.validate_packet(invalid, incoming=True)
    with pytest.raises(ValueError):
        camera.validate_packet(mic(), incoming=False)


@pytest.mark.parametrize("stale", [False, True])
def test_microphone_camera_only_delivers_rendered_pixels(tmp_path, monkeypatch, stale):
    async def scenario():
        jpeg = b"\xff\xd8\xffimage\xff\xd9"
        commands = []
        output = []

        async def draw(face, command, timeout):
            commands.append(command)
            return b"F" + jpeg

        async def publish(dest, raw):
            if dest == "camera":
                output.append(raw)
            else:
                await write_async(dest, raw)

        monkeypatch.setattr(camera, "call", draw)
        monkeypatch.setattr(camera, "write_async", publish)
        broker = LiveBroker(
            face=SimpleNamespace(),
            meeting="camera",
            camera_renderers=[SimpleNamespace()],
            secret="token",
            deadline_at=time.time() + 10,
        )
        path = tmp_path / "camera.sock"
        server = asyncio.create_task(broker.serve(path))
        while not path.exists():
            await asyncio.sleep(0.01)
        with unix_address(path) as name:
            reader, writer = await asyncio.open_unix_connection(name)
        await write_async(writer, b"token")
        assert b"ready" in await read_async(reader)
        for i in [1, 2]:
            await write_async(writer, mic(i, flag=i % 2))
            assert camera.validate_packet(await read_async(reader), incoming=False) == (i, jpeg)
        assert output == [b"\x01" + jpeg, b"\x00" + jpeg]
        assert (
            commands[-1]
            == b"M"
            + (2).to_bytes(4, "big")
            + bytes(camera.BLOCK * (camera.WINDOW - 2))
            + bytes([1]) * camera.BLOCK
            + bytes([2]) * camera.BLOCK
        )
        if stale:
            await write_async(writer, mic(2))
            assert b"invalid_media_packet" in await read_async(reader)
        writer.close()
        await writer.wait_closed()
        await server
        assert broker.finished.is_set() and not path.exists()
        assert bool(broker.error) == stale

    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_dual_camera_drops_out_of_order_results(monkeypatch):
    async def scenario():
        reader = asyncio.StreamReader()
        first = asyncio.Event()
        release = asyncio.Event()
        output = []

        async def draw(face, command, timeout):
            index = int.from_bytes(command[1:5], "big")
            if index == 1:
                first.set()
                await release.wait()
            return b"F\xff\xd8\xff" + bytes([index]) + b"\xff\xd9"

        async def write(dest, raw):
            if dest == "preview":
                output.append(camera.validate_packet(raw, incoming=False)[0])
                release.set()

        def feed(index):
            data = mic(index)
            reader.feed_data(len(data).to_bytes(4, "big") + data)

        monkeypatch.setattr(camera, "call", draw)
        monkeypatch.setattr(camera, "write_async", write)
        broker = LiveBroker(
            camera_renderers=[1, 2], meeting="camera", secret="s", deadline_at=time.time() + 3
        )
        task = asyncio.create_task(camera.animate(broker, reader, "preview"))
        feed(1)
        await first.wait()
        feed(2)
        await release.wait()
        await asyncio.sleep(0.01)
        reader.feed_eof()
        await task
        assert output == [2]

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_body_motion_survives_silence_and_gpu_interleaving():
    from ai_station_runner.microphone_motion import pose

    silence = [0.0] * 15
    frames = [pose(i, silence) for i in range(25 * 60)]
    for offset in range(2):
        assert [pose(i, silence) for i in range(offset, len(frames), 2)] == frames[offset::2]
    for attr in ("yaw", "pitch", "roll", "lift", "shift", "tilt", "gaze"):
        values = [getattr(f, attr) for f in frames]
        assert min(values) < max(values)
    assert max(f.yaw for f in frames) > 4 and min(f.yaw for f in frames) < -4
    assert max(f.lift for f in frames) > 0.8
    for a, b in zip(frames, frames[1:]):
        assert abs(b.yaw - a.yaw) < 0.6
        assert abs(b.shift - a.shift) < 0.09
        assert abs(b.lift - a.lift) < 0.06
        assert abs(b.tilt - a.tilt) < 0.08
    assert 0.9 < max(f.blink for f in frames) <= 1
    closed = [i for i, f in enumerate(frames) if f.blink > 0.95]
    assert all(abs(frames[i].gaze) < 0.0004 for i in closed)
    starts = [i for i in closed if i - 1 not in closed]
    assert 12 <= len(starts) <= 23
    assert len(set(b - a for a, b in zip(starts, starts[1:]))) >= 4
    assert all(
        i + 1 in closed
        for i in starts
        if i + 1 < len(frames) and frames[i].blink == 1 and frames[i - 1].blink < 0.95
    )


def test_camera_speech_emphasis_is_smooth_and_returns_to_rest():
    from ai_station_runner.microphone_motion import pose, prosody

    rest = [0.0] * 15
    loud = [0.18] * 15
    assert prosody(rest) == (0, 0)
    assert prosody(loud) == pytest.approx((1, 1))
    assert pose(31, rest).lift < pose(31, loud).lift
    assert pose(31, rest).pitch > pose(31, loud).pitch
    assert pose(31, rest).blink == pose(31, loud).blink
    levels = [0.0] * 14 + [0.2] + [0.0] * 15
    accents = [prosody(levels[i : i + 15])[1] for i in range(16)]
    assert accents[0] == accents[-1] == 0
    assert max(accents) == 1
    assert max(abs(b - a) for a, b in zip(accents, accents[1:])) < 0.4
