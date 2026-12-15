"""Decode a bounded local performance, keep the source time base and produce an MP4."""

import json
from fractions import Fraction

MAX_SECONDS = 300
MAX_FRAMES = 18000
MAX_OUTPUT = 2 * 1024**3


def progress(phase, frames=0):
    print(json.dumps({"swap_phase": phase, "frames": frames}), flush=True)


def open_source(source):
    import av

    source.seek(0)
    header = source.read(12)
    source.seek(0)
    if header[4:8] == b"ftyp":
        fmt = "mov"
    elif header[:4] == b"\x1aE\xdf\xa3":
        fmt = "matroska"
    else:
        raise ValueError("Use an MP4, MOV or WebM video")
    return av.open(
        source,
        format=fmt,
        options={
            "protocol_whitelist": "pipe",
            "enable_drefs": "0",
            "use_absolute_path": "0",
            "max_pixels": str(3840 * 2160),
        },
    )


def read_audio(source, convert):
    import av
    import numpy as np

    with open_source(source) as media:
        if len(media.streams.video) != 1 or len(media.streams.audio) > 1:
            raise ValueError("Choose one video track with at most one audio track")
        if media.duration and media.duration > MAX_SECONDS * 1000000:
            raise ValueError("Choose a video up to five minutes long")
        if not media.streams.audio:
            if convert:
                raise ValueError("The clip has no sound to convert. Remove the voice reference.")
            return None
        rate = 22050 if convert else 48000
        layout = "mono" if convert else "stereo"
        resampler = av.AudioResampler(format="fltp", layout=layout, rate=rate)
        chunks = []
        count = 0
        start = None
        for frame in media.decode(audio=0):
            if start is None:
                start = frame.pts * frame.time_base if frame.pts is not None else 0
            for part in resampler.resample(frame):
                count += part.samples
                if count > rate * (MAX_SECONDS + 1):
                    raise ValueError("Audio exceeds the five minute clip limit")
                chunks.append(part.to_ndarray())
        chunks.extend(part.to_ndarray() for part in resampler.resample(None))
        if not chunks or count < 220 and convert:
            raise ValueError("No usable audio in this video")
        samples = np.concatenate(chunks, axis=1)
        if not np.isfinite(samples).all():
            raise ValueError("Invalid source samples")
        return samples, rate, layout, start


def render(source, output, engine, swap, convert=None):
    import av
    import numpy as np

    audio = read_audio(source, convert)
    if audio:
        samples, sample_rate, layout, audio_start = audio
        if convert:
            progress("voice")
            with engine("voice") as voice:
                samples = convert(voice, samples[0])[None, :]

    progress("faces")
    with open_source(source) as media, av.open(output, "w", format="mp4") as movie, engine("face") as face:
        video = media.streams.video[0]
        fps = video.average_rate or video.guessed_rate or Fraction(25)
        if not 1 <= fps <= 60 or video.frames > MAX_FRAMES:
            raise ValueError("Use a clip at 1–60 fps up to five minutes long")
        clock = Fraction(1, 90000)
        track = movie.add_stream("libx264", rate=fps)
        track.pix_fmt = "yuv420p"
        track.time_base = track.codec_context.time_base = clock
        track.options = {"crf": "16", "preset": "medium", "threads": "4"}
        movie.metadata["comment"] = "AI-generated face replacement" + (
            " and converted voice" if convert else ""
        )
        if audio:
            sound = movie.add_stream("aac", rate=sample_rate)
            sound.layout = layout
            sound.bit_rate = 128000 if convert else 192000

        def write(packets):
            for packet in packets:
                movie.mux(packet)
                if output.tell() > MAX_OUTPUT:
                    raise ValueError("Video export exceeds 2 GiB")

        def sound_until(end):
            nonlocal offset
            while offset < samples.shape[1] and offset < end:
                chunk = samples[:, offset : offset + 1024]
                af = av.AudioFrame.from_ndarray(np.ascontiguousarray(chunk), format="fltp", layout=layout)
                af.sample_rate = sample_rate
                af.pts = offset + delay
                af.time_base = Fraction(1, sample_rate)
                write(sound.encode(af))
                offset += af.samples

        frames = 0
        last = -1
        for frames, frame in enumerate(media.decode(video=0), 1):
            if frame.pts is None or frames > MAX_FRAMES:
                raise ValueError("Invalid or excessive video frames")
            if (
                min(frame.width, frame.height) < 64
                or max(frame.width, frame.height) > 3840
                or frame.width * frame.height > 3840 * 2160
            ):
                raise ValueError("Use video frames between 64 pixels and 4K")
            if frame.rotation % 90:
                raise ValueError("Use a normal or right-angle video orientation")
            bgr = np.ascontiguousarray(np.rot90(frame.to_ndarray(format="bgr24"), frame.rotation // 90))
            height, width = bgr.shape[:2]
            timestamp = frame.pts * frame.time_base
            if frames == 1:
                if width % 2 or height % 2:
                    raise ValueError("Use even source dimensions for H.264")
                origin = timestamp
                track.width, track.height = width, height
                if audio:
                    delay = round((audio_start - origin) * sample_rate)
                    if abs(delay) > MAX_SECONDS * sample_rate:
                        raise ValueError("Invalid audio offset")
                    offset = max(0, -delay)
            pts = round((timestamp - origin) / clock)
            if pts <= last or pts >= MAX_SECONDS / clock or (width, height) != (track.width, track.height):
                raise ValueError(
                    "Video must have a continuous clock, fixed resolution and last up to five minutes"
                )
            last = pts
            result = av.VideoFrame.from_ndarray(swap(face, bgr, frames), format="bgr24")
            result.time_base = clock
            result.pts = pts
            write(track.encode(result))
            if audio:
                sound_until(round(pts * clock * sample_rate) - delay)
            if frames % 10 == 0:
                progress("faces", frames)
        if not frames:
            raise ValueError("No video frames to transform")
        progress("encoding", frames)
        write(track.encode())
        if audio:
            sound_until(samples.shape[1])
            write(sound.encode())
    output.seek(0)
    with open_source(output) as check:
        if check.streams.video[0].frames != frames or bool(check.streams.audio) != bool(audio):
            raise ValueError("Incomplete rendered MP4")
    return frames
