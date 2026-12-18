"""Private full-resolution BGR pipe. Runs only inside the prepared Live Python."""

import contextlib
import os
import struct
import sys
from pathlib import Path

from ai_station_runner.live_face_engine import FaceEngine, FaceTrackingError
from ai_station_runner.live_face_job import image
from ai_station_runner.live_ipc import bind_parent, snapshot_bytes, write_sync

SIZE = struct.Struct("!II")


class FilmFace(FaceEngine):
    """Use four interleaved samples per aligned patch and a feathered, stable mask."""

    previous = None

    def render(self, frame):
        cv, np = self.cv, self.np
        height, width = frame.shape[:2]
        scale = min(1.0, 960 / max(width, height))
        small = (
            cv.resize(frame, (round(width * scale), round(height * scale)), interpolation=cv.INTER_AREA)
            if scale < 1
            else frame
        )
        points = self._landmarks(small) / scale
        # Smooth small detector jitter without dragging the mask behind large movements.
        if self.previous is not None:
            eye_distance = max(1.0, np.linalg.norm(points[0] - points[1]))
            motion = np.linalg.norm(points - self.previous, axis=1).mean() / eye_distance
            points += max(0.0, 0.55 - motion * 6) * (self.previous - points)
        self.previous = points
        matrix = self._align(points, 128) * 2
        patch = cv.warpAffine(
            frame, matrix, (256, 256), flags=cv.INTER_CUBIC, borderMode=cv.BORDER_REFLECT_101
        )
        output = np.empty(patch.shape, np.float32)
        for i in range(2):
            for j in range(2):
                output[i::2, j::2] = self.swap_crop(np.ascontiguousarray(patch[i::2, j::2]))
        # Adjacent samples come from independent model passes. A binomial
        # filter cancels the alternating grid, including in close-up facial hair.
        output = cv.GaussianBlur(output, (3, 3), 0)
        detail = output - cv.GaussianBlur(output, (0, 0), 1.6)
        output += 0.32 * detail
        # Stay inside the temples and hairline as the head turns.
        if not hasattr(self, "matte"):
            y, x = np.mgrid[:256, :256]
            radius = ((x - 127) / 92) ** 2 + ((y - 136) / 109) ** 2
            t = np.clip((1 - radius) * 2.35, 0, 1).astype(np.float32)
            self.matte = t * t * (3 - 2 * t)
        inverse = cv.invertAffineTransform(matrix)
        corners = cv.transform(np.array([[[0, 0], [256, 0], [0, 256], [256, 256]]], np.float32), inverse)[0]
        x, y = np.maximum(0, np.floor(corners.min(0)).astype(int))
        endx, endy = np.minimum([width, height], np.ceil(corners.max(0)).astype(int))
        if x >= endx or y >= endy:
            raise FaceTrackingError("Face outside frame")
        inverse[:, 2] -= [x, y]
        size = (int(endx - x), int(endy - y))
        converted = cv.warpAffine(output, inverse, size, flags=cv.INTER_CUBIC)
        mask = cv.warpAffine(self.matte, inverse, size)[:, :, None]
        region = frame[y:endy, x:endx]
        region[:] = np.clip(converted * mask + region * (1 - mask), 0, 255).astype(np.uint8)
        return frame


def serve(body, source, target):
    bind_parent(body["parent_pid"])
    if not os.environ["CUDA_VISIBLE_DEVICES"].isdigit():
        raise ValueError("Select exactly one GPU")
    engine = FilmFace(*(Path(body[k]) for k in ("face_detector", "face_recognizer", "face_swapper")), gpu=0)
    engine.set_reference(
        image(snapshot_bytes(body["reference_fd"], body["reference_sha256"]), reference=True)
    )
    write_sync(target, b'J{"ready":true}')
    while header := source.read(SIZE.size):
        width, height = SIZE.unpack(header)
        if not 64 <= min(width, height) <= max(width, height) <= 3840 or width * height > 3840 * 2160:
            raise ValueError("Unsupported frame geometry")
        pixels = bytearray(source.read(width * height * 3))
        frame = engine.np.frombuffer(pixels, dtype=engine.np.uint8).reshape(height, width, 3)
        try:
            result = engine.render(frame)
        except FaceTrackingError:
            target.write(b"X")
            target.flush()
            return
        target.write(b"F")
        target.write(result)
        target.flush()


if __name__ == "__main__":
    from ai_station_runner.environment_files import read_json

    target = sys.stdout.buffer
    with contextlib.redirect_stdout(sys.stderr):
        serve(read_json(Path(sys.argv[1])), sys.stdin.buffer, target)
