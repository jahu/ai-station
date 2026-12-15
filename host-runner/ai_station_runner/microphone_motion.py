"""Camera gestures evaluated on the microphone sample clock, independent of GPU order."""

import math
from dataclasses import dataclass

from ai_station_runner.avatar_listening import FPS


def ease(x):
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(x, 1.0)))


def pulse(t, rise, hold, fall):
    return ease(t / rise) * ease((rise + hold + fall - t) / fall)


@dataclass(frozen=True)
class Pose:
    pitch: float
    yaw: float
    roll: float
    blink: float
    gaze: float
    lift: float
    shift: float
    tilt: float


def prosody(levels):
    """Use a smooth syllable envelope and recent prominence, not instantaneous loudness."""
    # Fifteen 40 ms blocks, newest last. The bell weights fade to zero at
    # either edge so dropping an old syllable cannot jerk the head.
    loud = [min(1.0, max(0.0, (level - 0.003) / 0.055)) ** 0.55 for level in reversed(levels)]
    activity = sum(value * pulse(age, 4, 4, 6) for age, value in enumerate(loud)) / 9
    emphasis = max(value * pulse(age, 4, 0, 8) for age, value in enumerate(loud))
    return activity, emphasis


def pose(index, levels):
    t = index / FPS
    speaking, accent = prosody(levels)

    # Different periods keep breathing, gaze shifts, blinks and posture
    # independent. Motion continues in silence, including when paused.
    def wave(seconds):
        return math.sin(math.tau * t / seconds)

    breath_phase = (t / 4.35 + 0.048 * wave(12.7)) % 1
    breath = pulse(breath_phase, 0.36, 0.04, 0.60)
    # A short look away precedes the head turn, followed by eye contact.
    cycle = int(t / 3.65)
    direction = 1 if math.sin(2.42 * cycle + 1.1) > 0 else -1
    local = t % 3.65 - 0.22 - 0.33 * (1 + math.sin(4.09 * cycle))
    glance = direction * pulse(local, 0.16, 0.35 + 0.14 * math.cos(cycle), 0.36)
    turn = direction * pulse(local - 0.12, 0.72, 0.25, 1.21)
    # Whole eyelid closure lasts two ticks even when a render is skipped.
    cycle = int(t / 3.82)
    age = t % 3.82 - 1.6 - 0.87 * math.sin(2.17 * cycle)
    blink = pulse(age, 0.115, 0.08, 0.177)
    if cycle % 7 == 3:
        blink += pulse(age - 0.47, 0.09, 0.05, 0.15)
    gaze = (-0.0038 * glance + 0.0017 * turn + 0.0009 * wave(5.2)) * (1 - blink)
    sway = 0.68 * wave(8.7) + 0.32 * wave(5.9)
    # A phrase moves the torso forward slightly. Small nods and changes
    # in tilt follow the stress pattern without bouncing on every phoneme.
    nod = accent * (1.55 + 0.85 * wave(1.62))
    pitch = 0.92 * wave(5.1) + 0.55 * wave(2.85) + 0.9 * breath - nod
    yaw = 3.0 * turn + 2.25 * wave(7.55) + 1.2 * wave(4.17) + speaking * 1.65 * wave(2.95)
    roll = 1.38 * wave(6.6) + 0.52 * wave(3.75) - 0.58 * turn + 0.64 * speaking * wave(2.71)
    lift = 0.86 * breath + 0.28 * speaking
    shift = 0.72 * sway + 0.22 * turn + 0.18 * speaking * wave(3.5)
    tilt = 0.55 * wave(6.48) + 0.36 * turn + 0.26 * speaking * wave(3.6)
    return Pose(pitch, yaw, roll, blink, gaze, lift, shift, tilt)


class UpperBody:
    """Apply breathing and weight shifts inside LivePortrait's 3D feature volume."""

    def __init__(self, face):
        self.torch = face.torch
        self.basis = None
        self.pose = None
        face.networks["warping_module"].dense_motion_network.register_forward_hook(self.apply)

    def fields(self, grid):
        torch = self.torch
        z, y, x = torch.meshgrid(
            *(torch.linspace(-1, 1, n, device=grid.device) for n in grid.shape[1:4]), indexing="ij"
        )
        # Lift the clavicles and rotate the shoulder line about the neck.
        # Taper at the image boundary so clothing stays anchored at the base.
        torso = torch.exp(-((y - 0.56) / 0.35).square() - (x / 0.84).pow(6))
        torso *= ((y - 0.1) * 5).clamp(0, 1) * ((1 - y) * 5).clamp(0, 1)
        head = torch.exp(-(x / 0.52).pow(6) - ((y + 0.14) / 0.64).pow(6))
        depth = 1 - z.square()

        def field(dx, dy, dz):
            return torch.stack((dx, dy, dz), dim=-1).to(grid)

        return (
            field(-0.02 * x * torso, 0.028 * torso + 0.006 * head, 0.012 * torso * depth),
            field(-0.024 * head - 0.012 * torso, 0.004 * x * torso, 0.009 * x * torso * depth),
            field(0.012 * (y - 0.28) * torso, 0.044 * x * torso, 0.015 * x * torso * depth),
        )

    def apply(self, _module, _args, result):
        grid = result["deformation"]
        if self.basis is None:
            self.basis = self.fields(grid)
        lift, shift, tilt = self.basis
        p = self.pose
        return {**result, "deformation": grid + p.lift * lift + p.shift * shift + p.tilt * tilt}
