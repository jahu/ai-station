"""Two-pass exposure correction with bounded memory and one continuous presentation clock."""

import tempfile

from ai_station_runner.wan_avatar_decode import FPS
from ai_station_runner.wan_avatar_light import meter, stabilize, surface_offsets


def encode(frames, output, observed):
    import av
    import numpy as np

    width, height = observed["width"], observed["height"]
    size = width * height * 3
    readings = []
    with tempfile.TemporaryFile(dir=output.parent) as spool:
        for frame in frames:
            if len(readings) >= observed["target_frames"] or frame.shape != (height, width, 3):
                raise ValueError("Unexpected Wan frame count or geometry")
            readings.append(meter(frame))
            spool.write(frame.tobytes())
        if len(readings) != observed["target_frames"]:
            raise ValueError("Incomplete Wan frames")
        offsets = surface_offsets(readings)
        spool.seek(0)
        with av.open(str(output), "w", format="mp4") as movie:
            stream = movie.add_stream("libx264", rate=FPS)
            stream.width = width
            stream.height = height
            stream.pix_fmt = "yuv420p"
            stream.options = {"crf": "14"}
            for index, offset in enumerate(offsets):
                rgb = np.frombuffer(spool.read(size), dtype=np.uint8).reshape(height, width, 3)
                frame = av.VideoFrame.from_ndarray(stabilize(rgb, *offset), format="rgb24")
                frame.pts = index
                movie.mux(stream.encode(frame))
            movie.mux(stream.encode())


def render(selected, models, work, portrait, audio, request, progress):
    from ai_station_runner.wan_avatar_inference import generate

    observed = request["observed_input"]
    batches = generate(
        source=selected["comfy_dir"],
        work=work,
        models=models,
        portrait=portrait,
        audio=audio,
        width=observed["width"],
        height=observed["height"],
        seed=request["seed"],
        progress=progress,
    )
    frames = ((frame.numpy() * 255).round().astype("uint8") for batch in batches for frame in batch)
    encode(frames, work / "silent.mp4", observed)
