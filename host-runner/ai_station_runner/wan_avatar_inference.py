"""Fixed Wan 2.2 S2V inference inside the verified offline model process only."""

import gc
import sys
import wave

from ai_station_runner.wan_avatar_decode import FPS, decode, timeline

STEPS = 20
PROMPT = (
    "A continuous locked-off documentary shot. The presenter in the reference image starts "
    "calmly, speaking directly to the viewer with clear natural articulation. Relaxed posture, "
    "occasional blinks, subtle eyebrow movements and small nods in time with speech. "
    "One restrained conversational gesture close to the torso, relaxed fingers together, "
    "then the hands settle naturally. The person's appearance, clothes, accessories and the "
    "set stay identical. Constant soft light, fixed exposure and white balance. Sharp focus."
)
NEGATIVE = (
    "flicker, flashing light, fluctuating exposure, cut, pan, zoom, abrupt motion, frozen face, "
    "distorted mouth, double teeth, blurred face, smeared hands, extra fingers, fused fingers, "
    "hands near the lens, extra limbs, added rings, new jewelry, subtitles, captions"
)


def waveform(path):
    import numpy as np

    with wave.open(str(path)) as audio:
        width, channels, rate = audio.getsampwidth(), audio.getnchannels(), audio.getframerate()
        samples = audio.getnframes()
        frames, windows = timeline(samples, rate)
        if channels not in (1, 2) or width not in (1, 2, 3, 4) or audio.getcomptype() != "NONE":
            raise ValueError("Wan requires mono or stereo PCM speech")
        raw = audio.readframes(samples)
        if len(raw) != samples * channels * width:
            raise ValueError("Truncated Wan audio")
    if width == 3:
        values = np.frombuffer(raw, dtype="u1").reshape(-1, 3).astype(np.int32)
        pcm = values[:, 0] | (values[:, 1] << 8) | (values[:, 2] << 16)
        pcm = (pcm ^ 0x800000) - 0x800000
    elif width == 1:
        pcm = np.frombuffer(raw, dtype="u1").astype(np.int16) - 128
    else:
        pcm = np.frombuffer(raw, dtype=f"<i{width}")
    mono = pcm.astype(np.float32).reshape(-1, channels).mean(axis=1) / float(1 << (width * 8 - 1))
    # Pad only encoder context. The mux always consumes the original recording.
    duration = sum(w.positions for w in windows) * 4
    needed = (duration * rate + FPS - 1) // FPS
    return np.pad(mono, (0, needed - samples)), rate, frames, windows


def reference(path, width, height):
    import numpy as np
    from PIL import Image, ImageOps

    # Motion conditioning packs the 8x compressed latent at three strides
    # (2, 4 and 8). Partial rows cause timestep tokens to spill into the frame.
    if (
        width % 64
        or height % 64
        or min(width, height) < 192
        or max(width, height) > 768
        or width * height > 512 * 768
    ):
        raise ValueError("Wan motion conditioning needs a complete 64-pixel grid")
    with Image.open(path) as source:
        fitted = ImageOps.contain(
            ImageOps.exif_transpose(source).convert("RGB"), (width, height), Image.Resampling.LANCZOS
        )
        dx, dy = width - fitted.width, height - fitted.height
        rgb = np.pad(
            np.asarray(fitted), ((dy // 2, dy - dy // 2), (dx // 2, dx - dx // 2), (0, 0)), mode="edge"
        )
    return rgb.astype(np.float32) / 255.0


def generate(*, source, work, models, portrait, audio, width, height, seed, progress, save=None):
    """Call only after hash checks, network guard and GPU scope admission."""
    sys.path.insert(0, str(source))
    sys.argv = [
        "wan-avatar",
        "--lowvram",
        # Keep file-backed Q4 layers reclaimable inside the smaller host scope.
        *(["--disable-pinned-memory"] if "wan_q4" in models else []),
        "--disable-dynamic-vram",
        "--cache-none",
        "--disable-all-custom-nodes",
        "--disable-api-nodes",
        "--base-directory",
        str(work),
    ]
    import comfy.options

    comfy.options.enable_args_parsing()
    import comfy.model_management as mm
    import comfy.sample
    import comfy.sd
    import folder_paths
    import nodes
    import torch
    from comfy.audio_encoders.audio_encoders import load_audio_encoder_from_sd
    from comfy_extras.nodes_model_advanced import ModelSamplingSD3
    from comfy_extras.nodes_wan import wan_sound_to_video

    if torch.cuda.device_count() != 1:
        raise ValueError("Wan requires exactly one allocated GPU")

    from safetensors import safe_open

    def load(role):
        # Store objects have digest names. Never infer a pickle loader from the suffix.
        with safe_open(str(models[role]), framework="pt", device="cpu") as weights:
            return {key: weights.get_tensor(key) for key in weights.keys()}, weights.metadata()

    def clear():
        mm.unload_all_models()
        gc.collect()
        mm.soft_empty_cache()

    with torch.inference_mode():
        pixels = torch.from_numpy(reference(portrait, width, height))[None]
        mono, rate, frames, windows = waveform(audio)
        text = models["wan_text_encoder"]
        folder_paths.folder_names_and_paths["text_encoders"] = ([str(text.parent)], {".safetensors"})
        clip = nodes.CLIPLoader().load_clip(text.name, "wan", "cpu")[0]
        pos = nodes.CLIPTextEncode().encode(clip, PROMPT)[0]
        neg = nodes.CLIPTextEncode().encode(clip, NEGATIVE)[0]
        del clip
        clear()
        encoder = load_audio_encoder_from_sd(load("wan_audio")[0])
        features = encoder.encode_audio(torch.from_numpy(mono)[None, None], rate)
        del encoder
        clear()
        vae = comfy.sd.VAE(sd=load("wan_vae")[0], dtype=torch.float32)
        if "wan_q4" in models:
            from ai_station_runner.wan_q4 import load_model

            model = load_model(models["wan_q4"])
        else:
            state, metadata = load("wan_s2v")
            model = comfy.sd.load_diffusion_model_state_dict(state, model_options={}, metadata=metadata)
            del state
        if model is None:
            raise ValueError("Unsupported Wan S2V model")
        model = ModelSamplingSD3().patch(model, 8.0)[0]
        pieces = []
        for index, window in enumerate(windows):
            p, n, z, _ = wan_sound_to_video(
                pos,
                neg,
                vae,
                width,
                height,
                window.length,
                1,
                frame_offset=window.offset,
                ref_image=pixels,
                audio_encoder_output=features,
                ref_motion_latent=torch.cat(pieces, dim=2)[:, :, -19:] if pieces else None,
            )
            if p[0][1]["audio_embed"].shape[-1] != window.positions * 4:
                raise ValueError("Wan audio conditioning is incomplete")
            noise = comfy.sample.prepare_noise(z["samples"], seed + index)
            lat = comfy.sample.sample(
                model,
                noise,
                STEPS,
                6.0,
                "uni_pc",
                "simple",
                p,
                n,
                z["samples"],
                seed=seed + index,
                callback=progress.step,
            ).cpu()
            if (
                tuple(lat.shape) != (1, 16, window.positions, height // 8, width // 8)
                or not torch.isfinite(lat).all()
            ):
                raise ValueError("Wan sampling did not cover the expected window")
            pieces.append(lat)
            if save is not None:
                save(index, lat)
        del model
        clear()
        progress.finishing()
        yield from decode(vae, pieces, frames)
