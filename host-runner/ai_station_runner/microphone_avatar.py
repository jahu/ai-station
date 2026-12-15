"""One-way local microphone to portrait stream. No speech or camera input commands."""

import asyncio
import time
from collections import deque

from ai_station_runner.avatar_stream import MAGIC, call
from ai_station_runner.live_ipc import read_async, write_async
from ai_station_runner.live_protocol import HEADER, MAX_IMAGE_BYTES

MIC = 7
PREVIEW = 19
BLOCK = 640 * 2  # 40 ms, 16 kHz, mono signed PCM16
WINDOW = 16


def validate_packet(raw, *, incoming):
    if not HEADER.size < len(raw) <= HEADER.size + MAX_IMAGE_BYTES:
        raise ValueError("Invalid microphone camera packet length")
    magic, version, kind, sequence, offset = HEADER.unpack_from(raw)
    if magic != MAGIC or version != 1 or not sequence or offset:
        raise ValueError("Invalid microphone camera header")
    body = raw[HEADER.size :]
    if incoming:
        if kind != MIC or len(body) != BLOCK + 1 or body[0] not in (0, 1):
            raise ValueError("Expected one microphone block and a label flag")
    elif kind != PREVIEW or not body.startswith(b"\xff\xd8\xff") or not body.endswith(b"\xff\xd9"):
        raise ValueError("Expected one rendered portrait")
    return sequence, body


async def animate(broker, reader, writer):
    # The model sees a sliding 640 ms window. Keep all samples but supersede
    # a stale preview if inference took more than a frame. Never queue a call.
    history = deque([bytes(BLOCK)] * WINDOW, maxlen=WINDOW)
    pending = asyncio.Queue(maxsize=1)
    publish = asyncio.Lock()
    last = started = time.monotonic()
    last -= 5
    shown = 0
    label = sequence = 0

    async def receive():
        nonlocal label, sequence
        times = deque(maxlen=32)
        while True:
            try:
                raw = await asyncio.wait_for(read_async(reader), 5)
            except asyncio.IncompleteReadError:
                return
            index, body = validate_packet(raw, incoming=True)
            now = time.monotonic()
            if index != sequence + 1 or len(times) == times.maxlen and now - times[0] < 1:
                raise ValueError("Microphone stream clock changed")
            times.append(now)
            sequence = index
            label = body[0]
            history.append(body[1:])
            broker.counts["audio_blocks"] += 1
            if pending.full():
                pending.get_nowait()
            pending.put_nowait((index, b"".join(history)))

    async def render(child):
        nonlocal shown, last
        while True:
            index, pcm = await pending.get()
            data = await call(child, b"M" + index.to_bytes(4, "big") + pcm, timeout=3)
            if data[:1] != b"F":
                raise ValueError("Missing animated portrait")
            raw = HEADER.pack(MAGIC, 1, PREVIEW, index, 0) + data[1:]
            validate_packet(raw, incoming=False)
            # A faster card can overtake a busy one. Never present an older
            # pose or let preview and virtual camera disagree on order.
            async with publish:
                if index <= shown:
                    continue
                shown = index
                await write_async(broker.meeting, bytes([label]) + data[1:])
                await write_async(writer, raw)
                broker.counts["camera_frames"] += 1
                now = time.monotonic()
                if now - last >= 5:
                    broker.statistics({**broker.counts, "elapsed_seconds": round(now - started, 2)})
                    last = now

    async with asyncio.TaskGroup() as group:
        jobs = [
            group.create_task(receive()),
            *(group.create_task(render(child)) for child in broker.camera_renderers),
            group.create_task(asyncio.sleep(max(0, broker.deadline_at - time.time()))),
        ]
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in jobs:
            job.cancel()
    broker.statistics(broker.counts)
