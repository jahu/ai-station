"""One private speech turn and its synchronized PCM/JPEG presentation stream."""

import asyncio
import json
import time
from collections import deque

from ai_station_runner.live_ipc import read_async, write_async
from ai_station_runner.live_protocol import HEADER, MAX_IMAGE_BYTES

# The browser never supplies a driving face, URL, host path or model identifier.
MAGIC = b"AVTR"
LISTEN, SAY, INTERRUPT, PING, PRESENT, APPEND = 1, 2, 3, 4, 5, 6
FRAME, IDLE = 17, 18
BATCH = 4
RATE = 24000
MAX_REPLY_SAMPLES = RATE * 300
SAMPLES = RATE // 25
LANGUAGES = (b"pl", b"en", b"de", b"fr", b"it", b"es", b"pt", b"**")


def packet(raw, *, incoming):
    if not HEADER.size < len(raw) <= HEADER.size + MAX_IMAGE_BYTES:
        raise ValueError("Invalid live avatar message length")
    magic, version, kind, turn, offset = HEADER.unpack_from(raw)
    limit = MAX_REPLY_SAMPLES if not incoming and kind == FRAME else RATE * 60
    if magic != MAGIC or version != 1 or offset > limit:
        raise ValueError("Invalid live avatar header")
    body = raw[HEADER.size :]
    if incoming:
        if offset:
            raise ValueError("Only the renderer sets playback positions")
        if kind == LISTEN:
            if body[:2] not in LANGUAGES or not 6400 <= len(body) - 2 <= 480000 or len(body) % 2:
                raise ValueError("Supply 0.2–15 seconds of mono PCM16 speech at 16 kHz")
        elif kind in (SAY, APPEND):
            if len(body) > 1400 or not 1 <= len(body.decode("utf8").strip()) <= 340 or b"\0" in body:
                raise ValueError("Supply one short phrase of speech")
        elif kind == PRESENT:
            if (
                turn
                or len(body) not in (4, 5)
                or body[4:] not in (b"", b"\0", b"\1")
                or not int.from_bytes(body[:4], "big")
            ):
                raise ValueError("Expected one rendered frame number")
        elif kind not in (INTERRUPT, PING) or body != b".":
            raise ValueError("Invalid live avatar control")
    else:
        if kind not in (FRAME, IDLE):
            raise ValueError("Not a rendered frame")
        picture = body[SAMPLES * 2 :] if kind == FRAME else body
        if not picture.startswith(b"\xff\xd8\xff") or not picture.endswith(b"\xff\xd9"):
            raise ValueError("Missing or incomplete rendered face")
    return kind, turn, body


async def call(child, data, timeout=12):
    async with asyncio.timeout(timeout):
        await write_async(child.stdin, data)
        return await read_async(child.stdout)


class MeetingFrames:
    """Match the browser audio clock to recent renderer JPEGs, never browser pixels."""

    def __init__(self, output):
        self.output = output
        self.recent = deque(maxlen=160)
        self.sent = 0
        self.shown = 0
        self.updates = deque(maxlen=60)

    def offer(self, jpeg):
        self.sent += 1
        self.recent.append(jpeg)

    async def present(self, index, label=True):
        now = time.monotonic()
        if len(self.updates) == self.updates.maxlen and now - self.updates[0] < 1:
            raise ValueError("Excessive meeting updates")
        self.updates.append(now)
        if not 1 <= index <= self.sent:
            raise ValueError("Unknown meeting frame")
        if index < self.shown or index <= self.sent - len(self.recent):
            return
        self.shown = index
        jpeg = self.recent[index - self.sent - 1]
        await asyncio.wait_for(write_async(self.output, bytes([label]) + jpeg), 1)


async def converse(broker, reader, writer, recognizer):
    """Stop admitting old material immediately. Always drain the active child reply."""
    commands = asyncio.Queue(maxsize=3)
    meeting = MeetingFrames(broker.meeting) if broker.meeting is not None else None
    speaking = False
    idle_index = 0
    current = 0
    extension = None
    accepting = False
    started = time.monotonic()
    count = 0
    last_stats = started - 5

    async def receive():
        nonlocal current, count, extension, accepting
        while True:
            raw = await asyncio.wait_for(read_async(reader), 25)
            kind, turn, body = packet(raw, incoming=True)
            if kind == PRESENT:
                if meeting is None:
                    raise ValueError("Meeting output is disabled")
                await meeting.present(int.from_bytes(body[:4], "big"), label=body[4:] != b"\0")
                continue
            count += 1
            if count > 24 + 8 * (time.monotonic() - started):
                raise ValueError("Live conversation input exceeds rate limit")
            if kind == PING:
                continue
            if kind == APPEND:
                # A late extension can race the final complete notice. The
                # browser retains it until acknowledged and can start a new SAY.
                if turn != current or not broker.flashhead or not turn:
                    raise ValueError("Invalid speech continuation")
                if accepting:
                    extension = body
                    accepting = False
                continue
            if turn <= current:
                raise ValueError("Stale conversation command")
            current = turn
            extension = None
            accepting = False
            while not commands.empty():
                commands.get_nowait()
            if kind != INTERRUPT:
                commands.put_nowait((kind, turn, body))

    async def send(payload):
        await asyncio.wait_for(write_async(writer, payload), 3)

    async def notice(turn, **fields):
        raw = json.dumps({"turn": turn, **fields}, ensure_ascii=False).encode()
        if len(raw) > 4096:
            raise ValueError("Transcription exceeded the observation limit")
        await send(raw)

    async def route_status():
        while True:
            line = await broker.meeting_status.readline()
            if line not in {b"speaker connected\n", b"speaker disconnected\n", b"speaker unknown\n"}:
                raise ValueError("Invalid meeting speaker status")
            await notice(0, meeting_speaker=line.split()[1].decode("ascii"))

    async def picture(kind, turn, offset, pcm, instruction=b"P", *, rendered=None):
        nonlocal last_stats
        data = rendered if rendered is not None else await call(broker.face, instruction, 5)
        if current != turn or not data.startswith(b"F"):
            if current != turn:
                return
            raise ValueError("Portrait inference did not produce a frame")
        raw = HEADER.pack(MAGIC, 1, kind, turn, offset) + pcm + data[1:]
        packet(raw, incoming=False)
        if meeting:
            meeting.offer(data[1:])
        await send(raw)
        broker.counts["camera_frames"] += 1
        now = time.monotonic()
        if now - last_stats >= 5:
            broker.statistics({**broker.counts, "elapsed_seconds": round(now - started, 2)})
            last_stats = now

    async def listening():
        # A separate clock keeps listening gestures alive during transcription,
        # language generation and the first speech synthesis window.
        from ai_station_runner.avatar_listening import FPS

        nonlocal idle_index
        tick = time.monotonic()
        while True:
            if not speaking:
                frame = broker.listening[idle_index]
                idle_index = (idle_index + 1) % len(broker.listening)
                await picture(IDLE, current, 0, b"", rendered=frame)
            tick = max(tick + 1 / FPS, time.monotonic())
            await asyncio.sleep(tick - time.monotonic())

    async def generate():
        nonlocal speaking, idle_index, accepting
        if not broker.listening:
            await picture(IDLE, 0, 0, b"")
        while True:
            if broker.listening:
                kind, turn, body = await commands.get()
            else:
                try:
                    kind, turn, body = await asyncio.wait_for(commands.get(), 0.10)
                except TimeoutError:
                    await picture(IDLE, current, 0, b"")
                    continue
            if kind == LISTEN:
                result = await call(recognizer, body, 22)
                if result[:1] != b"T":
                    raise ValueError("Invalid recognition result")
                if current == turn:
                    await notice(turn, transcript=result[1:].decode("utf8")[:850])
                continue
            if broker.flashhead:
                from ai_station_runner.flashhead_stream import speak

                async def emit(offset, pcm, frame, turn=turn):
                    nonlocal speaking
                    speaking = True
                    await picture(FRAME, turn, offset, pcm, rendered=frame)
                    broker.counts["audio_blocks"] += 1

                async def more(turn=turn):
                    nonlocal extension, accepting
                    if current != turn or extension is None:
                        return None
                    words, extension = extension, None
                    accepting = True
                    await notice(turn, can_append=True)
                    return words

                try:
                    accepting = True
                    await notice(turn, can_append=True)
                    total = await speak(broker, body, lambda turn=turn: current == turn, emit, more)
                finally:
                    accepting = False
                    if speaking and broker.listening:
                        # Rejoin at rest rather than halfway through a blink.
                        from ai_station_runner.avatar_listening import next_rest

                        idle_index = next_rest(idle_index)
                    speaking = False
                if current == turn:
                    await notice(turn, complete=True, samples=total)
                continue
            # Keep four future frames (160 ms) for coarticulation. A single
            # outstanding speech request is drained even on interruption.
            offset = 0
            chunk = SAMPLES * 2
            pending_audio = bytearray()
            async with asyncio.TaskGroup() as group:
                pending = group.create_task(call(broker.voice, b"S" + body))
                first = None
                while True:
                    data = await pending
                    ended = data == b"E"
                    if current != turn:
                        if not ended:
                            await call(broker.voice, b"X")
                        break
                    if not ended:
                        if data[:1] != b"A" or not 1 <= len(data) - 1 <= chunk * 8 or (len(data) - 1) % chunk:
                            raise ValueError("Invalid streaming speech patch")
                        pending_audio.extend(data[1:])
                        pending = group.create_task(call(broker.voice, b"N"))
                    while (
                        pending_audio
                        and (ended or len(pending_audio) >= chunk * BATCH * 2)
                        and current == turn
                    ):
                        count = min(BATCH, len(pending_audio) // chunk)
                        # Reset context on each phrase. A fresh batch also
                        # discards any cached images after an interruption.
                        window = bytes(pending_audio[: chunk * BATCH * 2])
                        command = (b"S" if offset == 0 else b"C") + bytes([count]) + window
                        for i in range(count):
                            if current != turn:
                                break
                            if first is not None:
                                await asyncio.sleep(max(0, first + offset / RATE - 0.60 - time.monotonic()))
                            if current != turn:
                                break
                            await picture(
                                FRAME,
                                turn,
                                offset,
                                window[i * chunk : (i + 1) * chunk],
                                command if i == 0 else b"N",
                            )
                            if first is None:
                                first = time.monotonic()
                            offset += SAMPLES
                            if offset > RATE * 55:
                                raise ValueError("Live speech exceeded the turn budget")
                            broker.counts["audio_blocks"] += 1
                        del pending_audio[: chunk * count]
                    if ended:
                        if current == turn:
                            await notice(turn, complete=True, samples=offset)
                        break

    async with asyncio.TaskGroup() as group:
        jobs = [
            group.create_task(receive()),
            group.create_task(generate()),
            group.create_task(asyncio.sleep(max(0, broker.deadline_at - time.time()))),
        ]
        if meeting and broker.meeting_status is not None:
            jobs.append(group.create_task(route_status()))
        if broker.listening:
            jobs.append(group.create_task(listening()))
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in jobs:
            job.cancel()
    broker.statistics(broker.counts)
