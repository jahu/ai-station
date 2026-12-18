"""Generate silent, full-frame listening gestures once per private Talk session."""

import math

FPS = 25
# Each forward-only gesture returns to the same neutral pose. Durations,
# direction, gaze lead and blink timing differ across the three breaths.
GESTURES = (
    (108, 1.65, 0.58, 0.5, 0.68),
    (124, -1.95, 0.44, -0.75, 0.34),
    (96, 1.1, 0.32, -0.38, 0.77),
)
FRAMES = sum(row[0] for row in GESTURES)


def next_rest(index):
    start = 0
    for gesture in GESTURES:
        if index <= start:
            return start
        start += gesture[0]
    return 0


def motion(gesture, frame):
    duration, turn, peak, tilt, blink_at = gesture
    t = frame / duration

    def ease(x):
        return 0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, x)))

    def pulse(start, apex, end):
        return ease((t - start) / (apex - start)) * ease((end - t) / (end - apex))

    inhale = pulse(0, 0.38, 1)
    look = pulse(0, peak, 1)
    nod = pulse(peak - 0.09, peak + 0.035, peak + 0.23)
    blink = pulse(blink_at - 0.10 * FPS / duration, blink_at, blink_at + 0.18 * FPS / duration)
    gaze = pulse(0, peak * 0.68, 0.88) * turn * 0.0019 * (1 - blink)
    return 0.72 * inhale - 1.42 * nod, turn * look, tilt * pulse(0, 0.61, 1), blink, gaze, inhale


def prepare(body, framed):
    """Apply thoracic expansion inside LivePortrait's 3D feature volume."""
    from ai_station_runner.avatar_portrait import Speaker

    speaker = Speaker(body, framed=framed)
    face = speaker.face
    torch = face.torch
    expansion = None
    amount = 0

    def breathe(_network, _inputs, result):
        nonlocal expansion
        grid = result["deformation"]
        if expansion is None:
            # Grid coordinates are normalized. Lift and widen the shoulders
            # around the neck, attenuating at the jaw, frame edges and base.
            axes = [torch.linspace(-1, 1, n, device=grid.device) for n in grid.shape[1:4]]
            z, y, x = torch.meshgrid(*axes, indexing="ij")
            chest = torch.exp(-((y - 0.52) / 0.31).square() - (x / 0.75).pow(6))
            chest *= torch.clamp((1 - y) * 5, 0, 1) * torch.clamp((y - 0.06) * 5, 0, 1)
            expansion = torch.stack(
                (-0.009 * x * chest, 0.013 * chest, 0.005 * chest * (1 - z.square())), dim=-1
            ).to(grid)
        return {**result, "deformation": grid + amount * expansion}

    handle = face.networks["warping_module"].dense_motion_network.register_forward_hook(breathe)
    try:
        for gesture in GESTURES:
            for index in range(gesture[0]):
                pitch, yaw, roll, blink, gaze, amount = motion(gesture, index)
                yield speaker.render(pitch, yaw, roll, blink, gaze=gaze)
    finally:
        handle.remove()
