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
