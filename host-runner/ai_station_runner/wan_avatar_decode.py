"""One causal Wan 2.1 decode for an entire speaking performance.

The stock tiled path restarts the decoder's temporal convolutions at every
tile. Keep the feature cache alive across all sampling windows, and move only
the finished RGB frames to the CPU. No imports of the model SDK at discovery.
"""

from dataclasses import dataclass

FPS = 16
STRIDE = 4
MAX_POSITIONS = 22
MAX_SECONDS = 60


@dataclass(frozen=True)
class Window:
    offset: int
    positions: int

    @property
    def length(self):
        # The API describes the first position as a single frame. In the
        # combined sequence every position after priming contributes four.
        return 1 + (self.positions - 1) * STRIDE


def timeline(samples, sample_rate):
    """Align the audio once, then balance segments to avoid tiny final takes."""
    if (
        type(samples) is not int
        or type(sample_rate) is not int
        or not 8000 <= sample_rate <= 96000
        or not sample_rate * 68 <= samples * 100 <= MAX_SECONDS * sample_rate * 100
    ):
        raise ValueError("Invalid Wan recording duration or sample rate")
    frames = (samples * FPS + sample_rate - 1) // sample_rate
    positions = (frames + STRIDE - 1) // STRIDE
    count = (positions + MAX_POSITIONS - 1) // MAX_POSITIONS
    width, extra = divmod(positions, count)
    windows = []
    offset = 0
    for index in range(count):
        size = width + (index < extra)
        windows.append(Window(offset, size))
        offset += size * STRIDE
    return frames, tuple(windows)


def chunks(positions):
    # The first, duplicated latent only primes the causal VAE. Never repeat
    # a visible frame or reset the cache at a sampling boundary.
    yield 0, 1
    for start in range(1, positions + 1, 2):
        yield start, min(start + 2, positions + 1)


def decode(vae, parts, frames):
    """Yield normalized CPU RGB batches in timestamp order, dropping only padding."""
    import comfy.model_management as mm
    import torch
    from comfy.ldm.wan.vae import WanVAE, count_cache_layers

    net = vae.first_stage_model
    if not isinstance(net, WanVAE) or not torch.is_inference_mode_enabled():
        raise ValueError("Wan avatar decoding requires the fixed inference-only VAE")
    positions = (frames + STRIDE - 1) // STRIDE
    if (
        not 0 < frames <= FPS * MAX_SECONDS
        or not parts
        or any(
            x.ndim != 5
            or tuple(x.shape[:2]) != (1, 16)
            or not 0 < x.shape[2] <= MAX_POSITIONS
            or x.shape[3:] != parts[0].shape[3:]
            or x.shape[3] * x.shape[4] > 512 * 768 // 64
            or not torch.isfinite(x).all()
            for x in parts
        )
        or sum(x.shape[2] for x in parts) != positions
    ):
        raise ValueError("Wan latent coverage does not match the complete speech")
    mm.load_models_gpu([vae.patcher], force_full_load=True)
    state = [None] * count_cache_layers(net.decoder)
    latents = torch.cat([parts[0][:, :, :1], *parts], dim=2)
    projected = net.conv2(latents.to(device=vae.device, dtype=vae.vae_dtype))
    written = 0
    for start, end in chunks(positions):
        outputs = net.decoder(projected[:, :, start:end], feat_cache=state, feat_idx=[0])
        batch = torch.cat(outputs, dim=2)
        expected = 1 if start == 0 else (end - start) * STRIDE
        if tuple(batch.shape) != (1, 3, expected, latents.shape[3] * 8, latents.shape[4] * 8):
            raise ValueError("Unexpected Wan decode geometry")
        if not start:
            continue
        take = min(frames - written, expected)
        rgb = batch[0, :, :take].permute(1, 2, 3, 0).float().cpu()
        if not torch.isfinite(rgb).all():
            raise ValueError("Non-finite Wan avatar frame")
        yield rgb.mul_(0.5).add_(0.5).clamp_(0, 1)
        written += take
    if written != frames:
        raise ValueError("Incomplete Wan recording")


@dataclass(frozen=True)
class WanTiming:
    samples: int
    sample_rate: int

    @property
    def target_frames(self):
        return timeline(self.samples, self.sample_rate)[0]

    @property
    def base_frames(self):
        return self.target_frames

    @property
    def endpoint_frames(self):
        return 0
