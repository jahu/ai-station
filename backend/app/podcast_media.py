"""Bounded streaming audio demux for long, single-source Chat podcasts."""

import os
import wave
from contextlib import contextmanager
from pathlib import Path

from app.artifacts import file_identity, open_artifact_file, verify_artifact_file
from app.config import get_settings
from app.paths import safe_join
from app.recordings import recording_format

RATE = 16000
SAMPLE_BYTES = 2
MAX_SOURCE = 4 * 1024**3
MAX_SECONDS = 4 * 60 * 60
CHAPTER_SECONDS = 120
MIN_SECONDS = 90


@contextmanager
def source_file(snapshot):
    """Keep the same pinned file open from validation through final decode."""
    relative = snapshot["relative_path"]
    if not relative.startswith("artifacts/") or not 12 <= snapshot["size_bytes"] <= MAX_SOURCE:
        raise ValueError("Choose a Library podcast of up to 4 GiB")
    path = safe_join(get_settings().data_dir, relative)
    identity = file_identity(
        verify_artifact_file(path, snapshot["size_bytes"], snapshot["sha256"], label="Podcast")
    )
    with open_artifact_file(path, label="Podcast") as handle:

        def check():
            if (
                file_identity(os.fstat(handle.fileno())) != identity
                or path.resolve() != path
                or file_identity(path.stat(follow_symlinks=False)) != identity
            ):
                raise ValueError("The podcast changed during decoding")

        check()
        yield handle
        check()


def boundary(pcm):
    """Prefer a quiet 200 ms interval and avoid a break inside a spoken word."""
    import numpy as np

    first = MIN_SECONDS * RATE
    stop = CHAPTER_SECONDS * RATE
    # Mean energy across the whole interval resists isolated zero crossings.
    blocks = np.frombuffer(pcm, dtype="<i2", count=stop - first, offset=first * 2).reshape(-1, RATE // 5)
    energy = np.square(blocks, dtype=np.float32).mean(axis=1)
    # Choose the latest equally quiet pause.
    index = len(energy) - 1 - int(energy[::-1].argmin())
    return first + index * (RATE // 5) + RATE // 10


def chapters(source, directory, check):
    """Decode lazily. Parts are contiguous and never exceed Whisper's input bounds."""
    import av

    source.seek(0)
    fmt = recording_format(source.read(32))
    source.seek(0)
    pcm = bytearray()
    outputs = []
    cursor = 0
    received = 0

    def emit(samples):
        nonlocal cursor
        check()
        path = Path(directory) / f"chapter-{len(outputs):04d}.wav"
        with path.open("xb") as file, wave.open(file, "wb") as target:
            target.setparams((1, SAMPLE_BYTES, RATE, 0, "NONE", ""))
            target.writeframes(pcm[: samples * SAMPLE_BYTES])
        del pcm[: samples * SAMPLE_BYTES]
        outputs.append((path, cursor, samples))
        cursor += samples

    with av.open(
        source,
        mode="r",
        format=fmt,
        options={"enable_drefs": "0", "use_absolute_path": "0", "protocol_whitelist": "pipe"},
    ) as media:
        if not media.streams.audio:
            raise ValueError("The podcast has no audio track")
        stream = media.streams.audio[0]
        if (
            stream.codec_context.channels not in (1, 2)
            or not 8000 <= stream.codec_context.sample_rate <= 96000
        ):
            raise ValueError("Use a mono or stereo podcast between 8 and 96 kHz")
        converter = av.AudioResampler(format="s16", layout="mono", rate=RATE)

        def write(frame):
            nonlocal received
            for part in converter.resample(frame):
                received += part.samples
                if received > RATE * MAX_SECONDS:
                    raise ValueError("This podcast exceeds four hours")
                pcm.extend(memoryview(part.planes[0])[: part.samples * SAMPLE_BYTES])
                # Keep at least five seconds for the last part.
                while len(pcm) >= (CHAPTER_SECONDS + 5) * RATE * SAMPLE_BYTES:
                    emit(boundary(pcm))

        for frame in media.decode(stream):
            check()
            write(frame)
        write(None)
    if received < RATE // 10:
        raise ValueError("No usable podcast speech")
    emit(len(pcm) // SAMPLE_BYTES)
    if cursor != received:
        raise ValueError("Incomplete podcast timeline")
    return outputs


def encode_episode(sources, destination, check):
    """Gapless MP3 stream with one encoder, sample clock and gapless header for all takes."""
    import av
    import numpy as np

    rate = 44100
    total = 0
    count = 0
    with av.open(str(destination), "w", format="mp3") as media:
        track = media.add_stream("libmp3lame", rate=rate)
        track.layout = "mono"
        track.bit_rate = 128000

        def write(samples):
            nonlocal total
            for offset in range(0, len(samples), rate):
                check()
                frame = av.AudioFrame.from_ndarray(
                    samples[None, offset : offset + rate], format="s16", layout="mono"
                )
                frame.sample_rate = rate
                frame.pts = total
                total += frame.samples
                for packet in track.encode(frame):
                    media.mux(packet)

        for snapshot in sources:
            if snapshot["size_bytes"] > 20 * 1024**2:
                raise ValueError("Oversized podcast take")
            with source_file(snapshot) as handle, wave.open(handle, "rb") as audio:
                actual = audio.getframerate()
                length = audio.getnframes()
                if (
                    audio.getnchannels() != 1
                    or audio.getsampwidth() != 2
                    or not 8000 <= actual <= 96000
                    or not 0 < length <= actual * 300
                ):
                    raise ValueError("Expected a complete mono PCM voice take")
                pcm = np.frombuffer(audio.readframes(length), dtype="<i2").copy()
                if len(pcm) != length:
                    raise ValueError("Incomplete podcast voice take")
            # Very short ramps remove discontinuities without cutting words.
            ramp = min(actual // 200, length // 2)
            if ramp:
                envelope = np.linspace(0, 1, ramp)
                pcm[:ramp] = pcm[:ramp] * envelope
                pcm[-ramp:] = pcm[-ramp:] * envelope[::-1]
            if count:
                write(np.zeros(rate * 18 // 100, dtype=np.int16))
            frame = av.AudioFrame.from_ndarray(pcm[None], format="s16", layout="mono")
            frame.sample_rate = actual
            converter = av.AudioResampler(format="s16", layout="mono", rate=rate)
            for part in converter.resample(frame) + converter.resample(None):
                write(part.to_ndarray()[0])
            count += 1
        if not count:
            raise ValueError("No narrated podcast takes")
        for packet in track.encode(None):
            media.mux(packet)
    decoded = 0
    with av.open(str(destination), "r", format="mp3") as result:
        for frame in result.decode(audio=0):
            check()
            decoded += frame.samples
    if decoded != total:
        raise ValueError("Incomplete podcast export")
    return {"sample_rate": rate, "samples": total, "takes": count, "duration_seconds": total / rate}
