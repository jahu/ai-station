"""Decode local speech into controls for full-frame LivePortrait renders."""

from pathlib import Path

from ai_station_runner.avatar_stream import BATCH, SAMPLES

HISTORY = 8
BLOCK = SAMPLES * 2
# The axes are normalized lip opening and rounding (negative for stretch).
# Spend most of the resolution on transitions through a near-closed mouth.
SHAPES = (
    *((jaw, 0.0) for jaw in (0.0, 0.04, 0.08, 0.12, 0.16, 0.20, 0.245, 0.29, 0.34, 0.395, 0.46)),
    *((jaw, 0.86) for jaw in (0.045, 0.10, 0.155, 0.21, 0.27, 0.34, 0.415)),
    *((jaw, -0.80) for jaw in (0.06, 0.12, 0.18, 0.24, 0.305, 0.38)),
)


def window(raw):
    if len(raw) < 2 or raw[:1] not in (b"S", b"C") or not 1 <= raw[1] <= BATCH:
        raise ValueError("Invalid speech window")
    count = raw[1]
    chunks, extra = divmod(len(raw) - 2, SAMPLES * 2)
    if extra or not count <= chunks <= 2 * BATCH or count != min(BATCH, chunks):
        raise ValueError("Invalid PCM or lookahead length")
    return raw[0:1] == b"S", count, raw[2:]


def controls(v, energy):
    """Project the pinned ARKit ordering into two symmetric lip controls."""
    lower = (v[33] + v[34]) / 2
    upper = (v[47] + v[48]) / 2
    stretch = (v[45] + v[46]) / 2
    jaw = 0.54 * lower + 1.25 * v[24] - 0.92 * v[26] + 0.38 * upper - 0.086
    rounding = 8 * (v[37] + v[31]) - 18 * stretch - 0.14
    # Silence gates the low-level activations of the speech encoder.
    active = min(1.0, max(0.0, (energy - 0.001) / 0.014)) ** 0.45
    return active * min(0.46, max(0.0, jaw * 1.32)), active * min(1.0, max(-1.0, rounding))


class Expressions:
    def __init__(self, root, *, cuda=False):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        providers = ["CUDAExecutionProvider"] if cuda else ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(
            str(Path(root) / "wav2arkit_cpu.onnx"), options, providers=providers
        )
        if cuda and "CUDAExecutionProvider" not in self.session.get_providers():
            raise ValueError("Video only requires GPU expression inference")

    def blendshapes(self, wave):
        import numpy as np

        result = self.session.run(["blendshapes"], {"audio_waveform": wave[None]})[0]
        if result.shape != (1, 20, 52) or not np.isfinite(result).all():
            raise ValueError("Invalid speech expression sequence")
        return result

    def predict(self, pcm, count):
        import numpy as np

        samples = np.frombuffer(pcm, "<i2").astype("float32") / 32768
        wave = np.interp(np.arange(0, len(samples), 1.5), np.arange(len(samples)), samples)
        result = self.blendshapes(wave.astype("float32"))
        for i in range(HISTORY, HISTORY + count):
            # Sample the 30 Hz controls on the 25 Hz audio clock.
            pos = i * 30 / 25
            j = int(pos)
            vector = result[0, j] * (1 - (pos - j)) + result[0, j + 1] * (pos - j)
            segment = samples[i * SAMPLES : (i + 1) * SAMPLES]
            yield controls(vector, float(np.sqrt(np.mean(segment**2))))


class Playback:
    def __init__(self, poses, expressions):
        self.poses = poses
        self.expressions = expressions
        self.phase = 0
        self.reset()

    def reset(self):
        self.past = bytes(HISTORY * BLOCK)
        self.queue = []
        self.jaw = self.rounding = 0.0

    def choose(self, jaw, rounding):
        # Stabilize the coefficients, never the pixels. Bound instantaneous
        # opening changes, and let the lips close quickly on a stop consonant.
        self.jaw += max(-0.15, min(0.13, (jaw - self.jaw) * 0.78))
        self.rounding += (rounding - self.rounding) * 0.62
        target = self.rounding * min(1.0, self.jaw / 0.08)
        return min(
            range(len(SHAPES)),
            key=lambda k: (self.jaw - SHAPES[k][0]) ** 2 + (0.067 * (target - SHAPES[k][1])) ** 2,
        )

    def next(self, raw):
        if raw == b"P":
            self.reset()
            index = 0
        else:
            if raw != b"N":
                first, count, audio = window(raw)
                if first:
                    self.reset()
                clip = self.past + audio.ljust(2 * BATCH * BLOCK, b"\0")
                # Lookahead will arrive again as the next batch's own audio.
                self.past = clip[count * BLOCK : (HISTORY + count) * BLOCK]
                self.queue = [self.choose(*pair) for pair in self.expressions.predict(clip, count)]
            if not self.queue:
                raise ValueError("Missing speech frame")
            index = self.queue.pop(0)
        frame = self.poses[self.phase][index]
        self.phase = (self.phase + 1) % len(self.poses)
        return frame
