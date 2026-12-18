"""Offline utterance recognition in the configured Whisper interpreter."""

import contextlib
import json
import sys
from pathlib import Path

from ai_station_runner.avatar_stream import LANGUAGES
from ai_station_runner.avatar_voice import offline
from ai_station_runner.live_ipc import bind_parent, read_sync, write_sync


def recognize(engine, raw, *, turbo=False):
    import numpy as np
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.tokenizer import Tokenizer

    if raw[:2] not in LANGUAGES or not 6400 <= len(raw) - 2 <= 480000 or len(raw) % 2:
        raise ValueError("Invalid PCM utterance")
    audio = np.frombuffer(raw[2:], dtype="<i2").astype(np.float32) / 32768.0
    if np.max(np.abs(audio)) < 0.008:
        return ""
    # Reuse the encoder output for language detection and decoding. Turbo
    # repeated short utterances with cropped context. Preserve the full
    # 30-second feature window on GPU, retaining the faster CPU path.
    samples = np.pad(audio, (3200, 0))
    features = engine.feature_extractor(samples)
    frames = ((len(samples) + 3199) // 3200 + 13) * 20
    encoded = engine.encode(pad_or_trim(features, length=3000 if turbo else frames))
    language = raw[:2].decode("ascii")
    if language == "**":
        language = engine.model.detect_language(encoded)[0][0][0][2:-2]
    tokenizer = Tokenizer(
        engine.hf_tokenizer, engine.model.is_multilingual, task="transcribe", language=language
    )
    prompt = engine.get_prompt(tokenizer, [], without_timestamps=True)
    result = engine.model.generate(
        encoded,
        [prompt],
        beam_size=5 if turbo else 1,
        max_length=min(192, 24 + len(audio) // 1200),
        suppress_tokens=[-1],
        no_repeat_ngram_size=7,
        return_scores=True,
        return_no_speech_prob=True,
    )[0]
    if result.no_speech_prob > 0.72 or result.scores[0] < -1.2:
        return ""
    return tokenizer.decode(result.sequences_ids[0]).strip()[:850]


def main():
    request = json.loads(Path(sys.argv[1]).read_text())
    bind_parent(request["parent_pid"])
    target = sys.stdout.buffer
    sys.addaudithook(offline)
    with contextlib.redirect_stdout(sys.stderr):
        from faster_whisper import WhisperModel

        turbo = request.get("recognizer") == "whisper-turbo-cuda"
        engine = WhisperModel(
            request["weights"],
            device="cuda" if turbo else "cpu",
            compute_type="int8_float16" if turbo else "int8",
            cpu_threads=6,
            num_workers=1,
            local_files_only=True,
        )
        if turbo:
            # Exercise CUDA and shared libraries before the call becomes ready.
            recognize(engine, b"en" + b"\x00\x08" + bytes(15998), turbo=True)
        write_sync(target, b'J{"ready":true}')
        while (raw := read_sync(sys.stdin.buffer)) is not None:
            write_sync(target, b"T" + recognize(engine, raw, turbo=turbo).encode())


if __name__ == "__main__":
    main()
