"""Model-free coverage for the speaking-motion timeline and media preprocessing."""

import math
import wave

import numpy as np
import pytest
from ai_station_runner.wan_avatar_decode import FPS, MAX_POSITIONS, STRIDE, chunks, timeline
from ai_station_runner.wan_avatar_inference import reference, waveform
from PIL import Image


@pytest.mark.parametrize("rate", [8000, 16000, 22050, 44100, 48000, 96000])
def test_complete_wan_timeline_balances_continuations_without_offset_drift(rate):
    for frame in range(11, 60 * FPS + 1):
        for delta in (-1, 0, 1):
            samples = frame * rate // FPS + delta
            if samples > 60 * rate:
                continue
            frames, windows = timeline(samples, rate)
            assert frames == math.ceil(samples * FPS / rate)
            sizes = [window.positions for window in windows]
            assert max(sizes) <= MAX_POSITIONS and max(sizes) - min(sizes) <= 1
            cursor = 0
            for window in windows:
                assert window.offset == cursor
                assert window.length % 4 == 1
                cursor += window.positions * STRIDE
            assert frames <= cursor < frames + 4
            spans = list(chunks(sum(sizes)))
            assert spans[0] == (0, 1)
            assert [v for a, b in spans[1:] for v in range(a, b)] == list(range(1, 1 + sum(sizes)))


def test_timing_of_full_44100_hz_speech():
    frames, windows = timeline(924058, 44100)
    assert frames == 336
    assert [w.offset for w in windows] == [0, 84, 168, 252]
    for samples in (True, 0, 44100 * 60 + 1, math.inf):
        with pytest.raises(ValueError):
            timeline(samples, 44100)


@pytest.mark.parametrize("width", [1, 2, 3, 4])
@pytest.mark.parametrize("channels", [1, 2])
def test_waveform_encoder_context_is_padded_after_downmix_without_losing_the_tail(tmp_path, width, channels):
    path = tmp_path / "speech.wav"
    scale = 1 << (width * 8 - 1)
    values = [scale // 2, -scale // 2]
    packed = b"".join(
        (n + (128 if width == 1 else 0)).to_bytes(width, "little", signed=width != 1) * channels
        for n in values
    )
    with wave.open(str(path), "wb") as sound:
        sound.setparams((channels, width, 16000, 0, "NONE", "not compressed"))
        sound.writeframes(packed * 8001)
    mono, rate, frames, windows = waveform(path)
    assert rate == 16000 and frames == 17
    np.testing.assert_array_equal(mono[16000:16002], [0.5, -0.5])
    assert len(mono) == sum(w.positions for w in windows) * 4000
    assert not mono[16002:].any()


def test_reference_preserves_composition_and_packs_full_motion_blocks(tmp_path):
    path = tmp_path / "frame.png"
    source = Image.new("RGB", (900, 1600), "green")
    source.paste("red", (0, 0, 45, 1600))
    source.paste("blue", (855, 0, 900, 1600))
    source.save(path)
    px = reference(path, 448, 768)
    assert px.shape == (768, 448, 3)
    assert (px[:, 0, 0] == 1).all() and (px[:, -1, 2] == 1).all()
    with pytest.raises(ValueError, match="64-pixel"):
        reference(path, 432, 768)


def test_exposure_meter_does_not_follow_gesture_or_clip_reference():
    from ai_station_runner.wan_avatar_light import compensate, corrections, meter

    image = np.full((256, 256, 3), 120, dtype=np.uint8)
    motion = image.copy()
    motion[:100, :100] = 200
    dark = motion - 5
    readings = [meter(x) for x in (image, motion, dark, image, image)]
    offsets = corrections(readings)
    np.testing.assert_array_equal(offsets[1], [0, 0, 0])
    np.testing.assert_array_equal(offsets[2], [5, 5, 5])
    fixed = compensate(dark, offsets[2])
    np.testing.assert_array_equal(fixed[200, 200], image[200, 200])
    assert np.min(fixed[10, 10]) > 190
    ramp = np.arange(256, dtype=np.uint8)[:, None, None].repeat(3, axis=2)
    result = compensate(ramp, offsets[2])
    assert (np.diff(result.astype(int), axis=0) >= 0).all()
    assert result.min() == 0 and result.max() == 255


def test_exposure_meter_abstains_without_stationary_regions():
    from ai_station_runner.wan_avatar_light import corrections

    readings = np.stack([np.full((100, 3), v) for v in range(5, 245, 20)])
    assert not corrections(readings).any()


def test_exposure_pass_preserves_every_frame_and_rejects_missing_frames(tmp_path):
    import av
    from ai_station_runner.wan_avatar_movie import encode

    observed = {"width": 192, "height": 192, "target_frames": 15}
    frames = [np.full((192, 192, 3), 100 + i % 3 * 3, dtype=np.uint8) for i in range(15)]
    path = tmp_path / "silent.mp4"
    encode(iter(frames), path, observed)
    with av.open(str(path)) as clip:
        assert clip.streams.video[0].average_rate == 16
        light = [frame.to_ndarray(format="rgb24").mean() for frame in clip.decode(video=0)]
        assert len(light) == 15 and np.ptp(light) < 2
    with pytest.raises(ValueError, match="Incomplete"):
        encode(iter(frames[:-1]), tmp_path / "failed.mp4", observed)


def test_progress_rejects_missing_windows_and_resets_only_step_index(tmp_path):
    from ai_station_runner.sonic_contract import QUALITY_PROFILE
    from ai_station_runner.sonic_progress import Progress

    progress = Progress(tmp_path, "run", {"id": QUALITY_PROFILE}, 336)
    assert progress.total == 80
    with pytest.raises(ValueError):
        progress.step(1, None, None, 20)
    for i in range(80):
        progress.step(i % 20, None, None, 20)
    progress.finishing()
    assert progress.completed == 80


def test_local_drift_corrected_only_on_stationary_surfaces():
    from ai_station_runner.wan_avatar_light import meter, stabilize, surface_offsets

    base = np.full((256, 256, 3), 28, dtype=np.uint8)
    base[:, :64] = 8
    changed = base.copy()
    changed[:, :64] -= 6
    changed[64:160, 128:224] = 120
    readings = [meter(base)] * 30 + [meter(changed)]
    result = stabilize(changed, *list(surface_offsets(readings))[-1])
    assert abs(float(result[:, :48].mean()) - 8) <= 1
    np.testing.assert_array_equal(result[80:144, 144:208], changed[80:144, 144:208])
    np.testing.assert_array_equal(result[:, 80:112], base[:, 80:112])


def test_q4_accepts_only_reviewed_layout_and_restores_convolution_shapes():
    from ai_station_runner.wan_q4 import HEADER_SIZE, directory, original_shape

    with pytest.raises(ValueError, match="directory"):
        list(directory(bytes(HEADER_SIZE), 9412520288))
    assert original_shape("blocks.2.modulation", (6, 5120)) == (1, 6, 5120)
    assert original_shape("patch_embedding.weight", (81920, 1, 2, 2)) == (5120, 16, 1, 2, 2)
    assert original_shape("casual_audio_encoder.encoder.padding_tokens", (5120,)) == (1, 1, 1, 5120)
