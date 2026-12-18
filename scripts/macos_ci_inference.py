"""Explicit developer inference fixture on native Mac; no consumer capability."""

import argparse
import json
import platform
import re
import signal
import time
from pathlib import Path

from ai_station_runner import darwin_llama as native
from macos_desktop_python import fetch
from macos_inference_probe import private_directory, run

ROOT = Path(__file__).resolve().parent.parent
SAFE_FIELDS = {
    "status",
    "offloaded_layers",
    "platform",
    "architecture",
    "os_version",
    "source_revision",
    "model_sha256",
    "compute",
    "context_size",
    "ram_mib",
    "memory_enforcement",
    "zero_swap_guaranteed",
    "macos_installer_qualified",
    "cross_process_restart_tested",
    "owner_process_exit_confirmed",
    "other_os_user_tested",
    "probe_sha256",
    "lifecycle_sha256",
    "bundle_manifest_sha256",
    "first_reply",
    "retained_reply",
    "observer_replacement",
    "native_inference_passed",
    "owned_stop_confirmed",
    "socket_cleanup_confirmed",
    "error_type",
    "stop_error_type",
    "cleanup_error_type",
    "native_failure",
}


def fixture():
    value = json.loads((ROOT / "packaging/macos/inference-fixture.json").read_text())
    item = value["model"]
    if (
        value["schema"] != 1
        or value["profile"] != "macos-native-cpu-qwen3-06b-qa-v1"
        or value["developer_fixture_only"] is not True
        or value["context_size"] != 512
        or value["source_repository"] != "Qwen/Qwen3-0.6B-GGUF"
        or value["source_revision"] != "23749fefcc72300e3a2ad315e1317431b06b590a"
        or item
        != {
            "kind": "model",
            "filename": "Qwen3-0.6B-Q8_0.gguf",
            "url": "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/23749fefcc72300e3a2ad315e1317431b06b590a/Qwen3-0.6B-Q8_0.gguf",
            "sha256": "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031",
            "size_bytes": 639446688,
        }
    ):
        raise ValueError("The fixed native CPU inference fixture changed")
    return value


def metal_offload(data, run_id):
    from uuid import UUID

    folder = data / "runs" / str(UUID(run_id))
    path = folder / "metal.log"
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Invalid native diagnostics")
    with path.open("rb") as stream:
        logs = stream.read(1024**2 + 1)
    if len(logs) > 1024**2:
        raise ValueError("Unexpected native diagnostic size")
    logs = re.sub(rb"\x1b\[[0-9;]*m", b"", logs)
    layers = re.findall(rb"offloaded\s+(\d+)/(\d+) layers to GPU", logs)
    weights = re.findall(
        rb"\b(MTL0|Metal)(?:_Mapped|_Private)?\s+model buffer size\s*=\s*(\d+(?:\.\d+)?) MiB", logs, re.I
    )
    # This fixed Qwen fixture has 28 repeating layers and an output layer.
    # A second log line is only admissible if it confirms the same full count.
    print(
        json.dumps(
            {
                "layer_counts": [[int(a), int(b)] for a, b in layers[:8]],
                "requested_mmap": False,
                "cpu_buffers_mib": sorted(
                    (
                        float(x)
                        for x in re.findall(
                            rb"\bCPU(?:_REPACK)?\s+model buffer size\s*=\s*(\d+(?:\.\d+)?) MiB", logs
                        )
                    ),
                    reverse=True,
                )[:8],
                "simdgroup_reduction": [
                    x == b"true" for x in re.findall(rb"simdgroup reduction\s*=\s*(true|false)", logs)[:4]
                ],
                "simdgroup_matrix": [
                    x == b"true" for x in re.findall(rb"simdgroup matrix mul[.]\s*=\s*(true|false)", logs)[:4]
                ],
                "metal_buffers_mib": sorted((float(x) for _, x in weights), reverse=True)[:8],
                "metal_working_buffers_mib": [
                    float(x)
                    for x in re.findall(
                        rb"\b(?:MTL0|Metal)\s+(?:KV|compute) buffer size\s*=\s*(\d+(?:\.\d+)?) MiB",
                        logs,
                        re.I,
                    )[:8]
                ],
                "reported_buffer_types": [
                    x.decode("ascii")
                    for x in re.findall(rb"([A-Za-z0-9_]{1,24})\s+model buffer size", logs)[:8]
                ],
            }
        ),
        flush=True,
    )
    if set(layers) != {(b"29", b"29")} or not any(float(x) >= 450 for _, x in weights):
        raise ValueError("No complete Metal offload proof")
    return 29


def experiment(root, *, opted_in=False, compute="cpu"):
    if not opted_in or platform.system() != "Darwin" or platform.machine() not in {"arm64", "x86_64"}:
        raise RuntimeError("Explicit native Mac inference opt-in is required")
    if compute not in {"cpu", "metal"} or (compute == "metal" and platform.machine() != "arm64"):
        raise ValueError("Metal requires native Apple Silicon")
    root = Path(root)
    private_directory(root.parent)
    frozen = fixture()
    sdk = native.bundle.recipe(platform.machine())
    root.mkdir(mode=0o700)  # Never adopt another fixture/station or repeat an uncertain run.
    data = root / "data"
    data.mkdir(mode=0o700)
    deadline = time.monotonic() + 900

    def check():
        if time.monotonic() > deadline:
            raise TimeoutError("Native fixture input deadline exceeded")

    fetch(data, {"inputs": [*sdk["inputs"], frozen["model"]]}, check)
    memory = native.collect(data).get("memory") or {}
    print(
        json.dumps(
            {
                "stage": "inputs_verified",
                "architecture": platform.machine(),
                "memory": {
                    key: memory.get(key)
                    for key in (
                        "available_basis",
                        "available_is_estimate",
                        "status",
                        "free_mib",
                        "inactive_mib",
                        "available_mib",
                        "total_mib",
                        "used_mib",
                    )
                },
            }
        ),
        flush=True,
    )
    try:
        result = run(
            data,
            root / "proof",
            frozen["model"]["sha256"],
            compute,
            frozen["context_size"],
            opted_in=True,
            cross_process=True,
        )
        if compute == "metal":
            result["offloaded_layers"] = metal_offload(data, result["run_id"])
    except BaseException:
        proof = root / "proof/proof.json"
        if compute == "metal":
            # Never expose raw logs, prompts, addresses or environment details.
            for path in data.glob("runs/*/metal.log"):
                if path.resolve() == path and path.is_file() and path.stat().st_nlink == 1:
                    with path.open("rb") as stream:
                        sample = stream.read(1024**2).lower()
                    print(
                        json.dumps(
                            {
                                "observed": [
                                    key
                                    for key in (
                                        "offloaded",
                                        "mtl0",
                                        "model buffer size",
                                        "error",
                                        "failed",
                                        "flash attention",
                                        "unsupported",
                                        "invalid device",
                                        "out of memory",
                                    )
                                    if key.encode() in sample
                                ]
                            }
                        ),
                        flush=True,
                    )
        if proof.is_file() and not proof.is_symlink():
            value = json.loads(proof.read_text())
            print(
                json.dumps({key: value[key] for key in SAFE_FIELDS if key in value}, sort_keys=True),
                flush=True,
            )
        raise
    safe = {key: result[key] for key in SAFE_FIELDS if key in result}
    print(json.dumps(safe, sort_keys=True), flush=True)
    return safe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run-native-inference", action="store_true")
    parser.add_argument("--compute", choices=("cpu", "metal"), default="cpu")
    args = parser.parse_args()

    def interrupted(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        experiment(args.root, opted_in=args.run_native_inference, compute=args.compute)
    except KeyboardInterrupt:
        print(json.dumps({"status": "interrupted"}))
        return 130
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
