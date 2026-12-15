"""Owned complete speech rendering; validate the frozen profile before model imports."""

import json
import os
import re
import signal
import sys
import time
import wave
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from ai_station_runner.fish_contract import (
    CODEC_VRAM_MIB,
    DIRECTIONS,
    PRIMARY_VRAM_MIB,
    RAM_MIB,
    FishRequest,
    installation_observation,
    reference_bytes,
)
from ai_station_runner.memory_scope import require_scope
from ai_station_runner.security import resolve_child
from ai_station_runner.speech_chunks import reset_speech_seed, text_chunks


class GpuMemoryUnavailable(ValueError):
    """Another workload took VRAM after initial resource admission."""


PACE_RATES = {"natural": 1.0, "slow": 0.8, "fast": 1.25}


def apply_pace(audio, pace):
    """Change duration, preserving pitch, after the model finishes the words."""
    rate = PACE_RATES[pace]
    if rate == 1.0:
        return audio
    # Already part of the fixed Fish environment. No extra executable/download,
    # resampling or GPU allocation; this stays in the owned, bounded child.
    from librosa.effects import time_stretch

    paced = time_stretch(audio, rate=rate)
    if len(paced) != round(len(audio) / rate):
        raise ValueError("Speech pacing returned an incomplete buffer")
    return paced


def verify_module_locations(runtime, modules):
    # Fish uses namespace packages, whose __file__ is legitimately None.
    # Check imported implementation files, including editable installations.
    for name, module in list(modules.items()):
        if name.startswith("fish_speech.") and getattr(module, "__file__", None):
            if not Path(module.__file__).resolve().is_relative_to(runtime / "fish_speech"):
                raise ValueError("Fish was imported from another installation")


def require_gpu_memory(torch, device, minimum_mib):
    free, _ = torch.cuda.mem_get_info(device)
    if type(free) is not int or free < minimum_mib * 1024**2:
        raise GpuMemoryUnavailable(
            "GPU memory became unavailable while loading expressive speech. "
            "Wait for other GPU workloads to finish, then retry this task."
        )


def single_speaker_text(text):
    # S2 Pro automatically numbers the reference, but not the words to read.
    # A recording-based request has exactly one voice. Remove embedded turn
    # markers before splitting so no fragment gets routed to another speaker.
    return re.sub(r"<\|speaker:\d+\|>", " ", text).strip()


def render(request, *, runtime, models, work, reference):
    """Only the checked entry calls this; model imports remain inside the owned child."""
    import numpy as np
    import soundfile as sf
    import torch

    if not torch.cuda.is_available() or torch.cuda.device_count() != 2:
        raise ValueError("The allocated Fish GPU pair is unavailable")
    for device in (0, 1):
        with torch.cuda.device(device):
            if not torch.cuda.is_bf16_supported():
                raise ValueError("This Fish profile requires BF16-capable CUDA GPUs")
            torch.cuda.reset_peak_memory_stats(device)
    from fish_speech.models.text2semantic.inference import (
        decode_one_token_ar,
        decode_to_audio,
        encode_audio,
        generate_long,
        load_codec_model,
    )
    from fish_speech.models.text2semantic.llama import DualARTransformer
    from fish_speech.tokenizer import IM_END_TOKEN

    verify_module_locations(runtime, sys.modules)

    started = time.monotonic()
    print("speech.model.loading", file=sys.__stdout__, flush=True)
    model = DualARTransformer.from_pretrained(models, load_weights=True, max_length=4096)
    # CPU loading may take a minute. An external runtime can claim VRAM after
    # native admission, so recheck before copying any semantic weights to CUDA.
    require_gpu_memory(torch, 0, PRIMARY_VRAM_MIB)
    require_gpu_memory(torch, 1, CODEC_VRAM_MIB)
    model = model.to(device="cuda:0", dtype=torch.bfloat16).eval()
    with torch.device("cuda:0"):
        model.setup_caches(max_batch_size=1, max_seq_len=4096, dtype=torch.bfloat16)
    model._cache_setup_done = True
    require_gpu_memory(torch, 1, CODEC_VRAM_MIB)
    codec = load_codec_model(models / "codec.pth", "cuda:1", torch.bfloat16)
    verify_module_locations(runtime, sys.modules)
    if any(p.device != torch.device("cuda:0") for p in model.parameters()) or any(
        p.device != torch.device("cuda:1") for p in codec.parameters()
    ):
        raise ValueError("Fish model weights must stay on the allocated GPUs")
    reference_tokens = encode_audio(str(reference), codec, "cuda:1").cpu() if reference is not None else None
    reference_text = request.reference_text
    end_id = model.tokenizer.get_token_id(IM_END_TOKEN)
    parts = []
    # Model directions shape delivery. Pace tags are stochastic (the real
    # [fast] trial was slower than neutral), so apply the selected rate to the
    # complete PCM instead. A seed alone cannot preserve speaker identity between
    # independent calls: anchor later chunks to the same complete first take.
    prefix = DIRECTIONS[request.direction]
    recorded = reference is not None
    # S2 Pro reserves 2048 audio tokens per generation. Resetting context
    # every 220 characters changes cadence even with the same voice and seed.
    # Synthesize a recording-based script as one turn, with the original
    # duration, context and EOS checks. Model voices still need a first anchor.
    chunks = [single_speaker_text(request.text)] if recorded else text_chunks(request.text)
    if not chunks[0]:
        raise ValueError("Voice synthesis needs spoken text")
    for index, chunk in enumerate(chunks):
        if time.time() >= request.deadline_at:
            raise ValueError("Speech execution deadline elapsed")
        print(f"speech.chunk.started {index + 1}/{len(chunks)}", file=sys.__stdout__, flush=True)
        ended = False

        def checked_decode(*args, **kwargs):
            nonlocal ended
            token = decode_one_token_ar(*args, **kwargs)
            ended = ended or int(token.reshape(model.config.num_codebooks + 1, -1)[0, -1]) == end_id
            return token

        codes = []
        model_text = (prefix + " " + chunk).strip()
        if recorded:
            model_text = "<|speaker:0|>" + model_text
        reset_speech_seed()
        with torch.inference_mode():
            for response in generate_long(
                model=model,
                device="cuda:0",
                decode_one_token=checked_decode,
                text=model_text,
                max_new_tokens=2048 if recorded else 1024,
                top_p=0.7,
                top_k=30,
                temperature=0.7,
                compile=False,
                prompt_text=[reference_text] if reference_tokens is not None else None,
                prompt_tokens=[reference_tokens] if reference_tokens is not None else None,
                chunk_length=len(model_text.encode("utf-8")) if recorded else 1000,
            ):
                if response.action == "sample":
                    if not ended:
                        raise ValueError("Speech stopped without EOS; partial audio will not be published")
                    codes.append(response.codes)
                    ended = False
            if not codes:
                raise ValueError("The speech model returned no complete audio")
            audio_codes = torch.cat(codes, dim=1)
            audio = decode_to_audio(audio_codes.to("cuda:1"), codec).float().cpu().numpy()
        rendered_samples = len(audio)
        if audio.ndim != 1 or not np.isfinite(audio).all() or not 0.1 <= len(audio) / codec.sample_rate <= 90:
            raise ValueError("Speech returned invalid or unbounded PCM")
        audio = apply_pace(audio, request.pace)
        if not np.isfinite(audio).all() or not 0.1 <= len(audio) / codec.sample_rate <= 90:
            raise ValueError("Speech returned invalid or unbounded PCM")
        if not 1e-6 < float(np.max(np.abs(audio))) <= 2:
            raise ValueError("Speech output is silent or invalid")
        path = work / f"part-{index:02d}.wav"
        if path.exists() or path.is_symlink():
            raise ValueError("Inspect existing speech parts")
        sf.write(path, audio, codec.sample_rate, subtype="PCM_16")
        if reference_tokens is None and len(chunks) > 1:
            # Reuse bounded VQ codes directly, not re-encoded/stretched PCM. Keep
            # this first anchor for every later chunk to avoid cumulative drift.
            reference_tokens = audio_codes.cpu()
            reference_text = model_text
        parts.append(
            {
                "path": path.name,
                "text": chunk,
                "samples": len(audio),
                "rendered_samples": rendered_samples,
                "eos": True,
            }
        )
        print(f"speech.chunk.completed {index + 1}/{len(chunks)}", file=sys.__stdout__, flush=True)
    return {
        "parts": parts,
        "sample_rate": codec.sample_rate,
        "voice_continuity": "provided_reference"
        if reference is not None
        else "first_generated_chunk"
        if len(chunks) > 1
        else "single_chunk",
        "pace_processing": {
            "method": "none" if request.pace == "natural" else "phase_vocoder",
            "rate": PACE_RATES[request.pace],
        },
        "seconds": time.monotonic() - started,
        "peak_allocated_mib": [int(torch.cuda.max_memory_allocated(i) / 1024**2) for i in (0, 1)],
    }


def combine(work, report, output):
    temporary = work / "complete.wav"
    total = 0
    with temporary.open("xb") as raw, wave.open(raw, "wb") as complete:
        complete.setnchannels(1)
        complete.setsampwidth(2)
        complete.setframerate(report["sample_rate"])
        for part in report["parts"]:
            path = resolve_child(work, part["path"])
            if path != work / part["path"] or path.stat().st_size > 20 * 1024**2:
                raise ValueError("Speech stem changed")
            with wave.open(str(path), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (
                    1,
                    2,
                    report["sample_rate"],
                ):
                    raise ValueError("Speech stems have incompatible formats")
                count = wav.getnframes()
                samples = wav.readframes(count)
                if count != part["samples"] or len(samples) != count * 2 or not part["eos"]:
                    raise ValueError("Speech stem is incomplete")
                total += count
                if total / report["sample_rate"] > 300 or total * 2 + 44 > 20 * 1024**2:
                    raise ValueError("Complete speech exceeds its output budget")
                complete.writeframes(samples)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.resolve() != output:
        raise ValueError("Speech output must not traverse symlinks")
    os.link(temporary, output)  # Never replace an existing result.
    temporary.unlink()
    return total


def run(receipt):
    if receipt.resolve() != receipt or receipt.stat().st_size > 65536:
        raise ValueError("Invalid internal speech receipt")
    record = json.loads(receipt.read_text())
    if set(record) != {"request", "runtime", "models", "python"}:
        raise ValueError("Invalid internal speech configuration")
    request = FishRequest.model_validate(record["request"])
    root = receipt.parents[3]
    run_id = str(request.run_id)
    if receipt != root / f"runs/{run_id}/fish-launch/request.json":
        raise ValueError("Speech launch ownership changed")
    require_scope(run_id, RAM_MIB)
    if time.time() >= request.deadline_at:
        raise ValueError("Speech execution deadline elapsed")
    runtime, models = Path(record["runtime"]), Path(record["models"])
    if request.environment_id:
        from ai_station_runner.fish_environment import resolve_id

        chosen = resolve_id(root, request.environment_id)
        if (
            Path(sys.base_prefix).resolve() != chosen["environment"] / "fish/python"
            or runtime != chosen["fish_speech_dir"]
            or models != chosen["fish_speech_models"]
            or Path(record["python"]) != chosen["fish_speech_python"]
        ):
            raise ValueError("Fish must execute its exact frozen environment")
        signal.setitimer(signal.ITIMER_REAL, min(1800, request.deadline_at - time.time()))

        def offline(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
                raise PermissionError("Managed Fish speech stays offline")

        sys.addaudithook(offline)
    if installation_observation(runtime, models) != request.observation:
        raise ValueError("Fish implementation or model changed since queuing")
    data = reference_bytes(root, request.reference.model_dump()) if request.reference is not None else None
    output_relative = f"artifacts/{run_id[:2]}/{run_id[2:4]}/{run_id}.wav"
    output = resolve_child(root, output_relative)
    work = resolve_child(root, f"runs/{run_id}/fish-speech")
    if (
        output != root / output_relative
        or work != root / f"runs/{run_id}/fish-speech"
        or output.exists()
        or work.exists()
    ):
        raise ValueError("Inspect existing speech work instead of overwriting it")
    work.mkdir(mode=0o700, parents=True)
    reference = work / "reference.wav" if data is not None else None
    if reference is not None:
        reference.write_bytes(data)
    # Upstream diagnostic prompt dumps cannot impersonate measured wrapper events.
    with (work / "model.log").open("x") as log, redirect_stdout(log), redirect_stderr(log):
        report = render(request, runtime=runtime, models=models, work=work, reference=reference)
    report.update(
        run_id=run_id,
        observation=request.observation,
        text=request.text,
        direction=request.direction,
        pace=request.pace,
        reference_sha256=request.reference.sha256 if request.reference is not None else None,
        **({"voice_source": "model"} if request.voice_source == "model" else {}),
    )
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False))
    samples = combine(work, report, output)
    print(f"speech.completed parts={len(report['parts'])} samples={samples}", flush=True)


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]))
    except GpuMemoryUnavailable as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(2)
