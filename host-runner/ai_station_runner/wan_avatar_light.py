"""Estimate camera exposure from persistent surfaces, never from frame brightness."""


def meter(rgb):
    """Average small patches, preserving spatial identity even as hands enter frame."""
    import numpy as np

    h, w, c = rgb.shape
    if c != 3 or h % 16 or w % 16 or rgb.dtype != np.uint8:
        raise ValueError("Expected a complete 16-pixel RGB grid")
    return rgb.reshape(h // 16, 16, w // 16, 16, 3).mean(axis=(1, 3), dtype=np.float32).reshape(-1, 3)


def corrections(readings):
    """Robust RGB offsets from stationary patches. Abstain on ambiguous frames."""
    import numpy as np

    values = np.asarray(readings, dtype=np.float32)
    if values.ndim != 3 or values.shape[2] != 3 or not np.isfinite(values).all():
        raise ValueError("Invalid exposure measurements")
    # Reject clipped blacks, specular highlights and moving regions. A spatially
    # changing subject should not make a stable background brighten or darken.
    reference = np.median(values, axis=0)
    difference = reference - values
    motion = np.median(np.max(np.abs(difference), axis=2), axis=0)
    mask = (reference.max(axis=1) > 10) & (reference.max(axis=1) < 235) & (motion < 4)
    result = np.zeros((len(values), 3), dtype=np.float32)
    if mask.sum() < max(16, values.shape[1] // 12):
        return result
    fixed = difference[:, mask]
    estimate = np.median(fixed, axis=1)
    consensus = np.mean(np.abs(fixed - estimate[:, None, :]) < 4, axis=1)
    # Only correct a common exposure change, never localized skin or clothing.
    trusted = (consensus >= 0.60) & (np.abs(estimate) > 0.4)
    result[trusted] = np.clip(estimate[trusted], -8, 8)
    return result


def compensate(rgb, offset):
    import numpy as np

    # A monotonic per-channel curve preserves true black, white and local detail.
    x = np.arange(256, dtype=np.float32)[:, None]
    falloff = np.minimum(1, np.minimum(x / 10, (255 - x) / 72))
    lut = np.clip(np.rint(x + falloff * offset), 0, 255).astype(np.uint8)
    return lut[rgb, np.arange(3)]


def surface_offsets(readings):
    """Estimate local drift only on patches that remain still for most of the shot."""
    import numpy as np

    global_offsets = corrections(readings)
    values = np.asarray(readings, dtype=np.float32)
    reference = np.median(values, axis=0)
    difference = reference - values
    variation = np.percentile(np.max(np.abs(difference), axis=2), 90, axis=0)
    confidence = np.clip((5 - variation) / 2, 0, 1)
    if np.count_nonzero(confidence) < max(16, values.shape[1] // 12):
        confidence.fill(0)
    for offset, delta in zip(global_offsets, difference, strict=True):
        # A passing hand or a blink must immediately disqualify an otherwise still patch.
        agreement = np.clip((12 - np.max(np.abs(delta - offset), axis=1)) / 6, 0, 1)
        yield offset, np.clip(delta, -8, 10), (confidence * agreement).astype(np.float32)


def stabilize(rgb, offset, delta, weight):
    """Blend exposure estimates, never pixels from adjacent frames."""
    import numpy as np
    from PIL import Image

    base = compensate(rgb, offset)
    if not weight.any():
        return base
    height, width, _ = rgb.shape

    def expand(values):
        grid = values.reshape(height // 16, width // 16)
        return np.asarray(Image.fromarray(grid).resize((width, height), Image.Resampling.BILINEAR))

    shift = np.stack([expand(channel) for channel in delta.T], axis=-1)
    x = rgb.astype(np.float32)
    # Stable surfaces can recover a clipped shadow from their own measured baseline.
    falloff = np.minimum(1, np.minimum((x + 8) / 10, (255 - x) / 72))
    corrected = base + (x + falloff * shift - base) * expand(weight)[:, :, None]
    return np.clip(np.rint(corrected), 0, 255).astype(np.uint8)
