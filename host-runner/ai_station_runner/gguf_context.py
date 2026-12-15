"""Bounded language-model context inspection through the shared GGUF reader."""

from pathlib import Path

from ai_station_runner.gguf_headers import HEADER_BUDGET as HEADER_BUDGET
from ai_station_runner.gguf_headers import inspect_header

_FIELDS = {
    "block_count",
    "context_length",
    "embedding_length",
    "attention.head_count",
    "attention.head_count_kv",
    "attention.key_length",
    "attention.value_length",
    "full_attention_interval",
    "attention.recurrent_layers",
    "attention.key_length_swa",
    "attention.value_length_swa",
    "attention.sliding_window",
    "attention.sliding_window_pattern",
    "attention.shared_kv_layers",
}


def inspect_context(path: Path, size_bytes: int, mtime: float) -> dict:
    report = inspect_header(
        path,
        size_bytes,
        mtime,
        keep_field=lambda key: (
            key in {"general.architecture", "split.count", "split.no"} or key.partition(".")[2] in _FIELDS
        ),
    )
    if report["fields"].get("split.count", 1) != 1 or report["fields"].get("split.no", 0) != 0:
        raise ValueError("A split GGUF requires its verified complete bundle")
    return context_profile(report["fields"])


def context_profile(fields: dict) -> dict:
    architecture = fields.get("general.architecture")
    if architecture == "gemma4":
        return gemma_context(fields)
    if architecture not in {"llama", "qwen2", "qwen3", "qwen35"}:
        raise ValueError("Architecture has no verified KV estimator")

    def positive(name, default=None, maximum=1048576):
        value = fields.get(architecture + "." + name, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Invalid GGUF attention dimensions")
        return value

    layers = positive("block_count", maximum=512)
    heads = positive("attention.head_count", maximum=512)
    kv_heads = positive("attention.head_count_kv", heads, maximum=heads)
    embedding = positive("embedding_length")
    key = positive("attention.key_length", embedding // heads, maximum=4096)
    val = positive("attention.value_length", key, maximum=4096)
    context = positive("context_length", maximum=16777216)
    if context < 512 or key % 32 or val % 32:
        raise ValueError("Unsupported context or quantized cache dimensions")
    reserve = 0
    if architecture == "qwen35":
        if architecture + ".attention.recurrent_layers" in fields:
            raise ValueError("Explicit recurrent-layer arrays require a verified estimator")
        interval = positive("full_attention_interval", maximum=layers)
        layers //= interval
        reserve = 512
    # Q8_0 blocks store 32 values and a 2-byte scale, for each K/V row.
    per_token = layers * kv_heads * (((key + 31) // 32) + ((val + 31) // 32)) * 34
    if not 1 <= per_token <= 16 * 1024 * 1024:
        raise ValueError("Unsupported KV cache dimensions")
    return {
        "source": "gguf_header",
        "architecture": architecture,
        "trained_context": context,
        "attention_layers": layers,
        "q8_kv_bytes_per_token": per_token,
        "state_reserve_mib": reserve,
    }


def gemma_context(fields):
    """The reviewed Gemma 4 12B layout has separate full and sliding caches."""
    expected = {
        "block_count": 48,
        "embedding_length": 3840,
        "context_length": 262144,
        "attention.head_count": 16,
        "attention.key_length": 512,
        "attention.value_length": 512,
        "attention.key_length_swa": 256,
        "attention.value_length_swa": 256,
        "attention.sliding_window": 1024,
        "attention.shared_kv_layers": 0,
    }
    for key, value in expected.items():
        actual = fields.get("gemma4." + key)
        if type(actual) is not int or actual != value:
            raise ValueError("Unverified Gemma attention dimensions")
    windows = fields.get("gemma4.attention.sliding_window_pattern")
    heads = fields.get("gemma4.attention.head_count_kv")
    if (
        not isinstance(windows, list)
        or not isinstance(heads, list)
        or not all(type(v) is bool for v in windows)
        or not all(type(v) is int for v in heads)
        or windows != ([True] * 5 + [False]) * 8
        or heads != ([8] * 5 + [1]) * 8
    ):
        raise ValueError("Unverified Gemma attention pattern")
    # The CUDA runtime allocates 1,536 cells (window + microbatch)
    # across 40 sliding layers: 255 MiB at Q8_0. Reserve headroom
    # separately; only eight single-KV-head layers grow with context.
    return dict(
        source="gguf_header",
        architecture="gemma4",
        trained_context=262144,
        attention_layers=8,
        q8_kv_bytes_per_token=8 * 2 * 16 * 34,
        state_reserve_mib=512,
    )
