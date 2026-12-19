"""Explicit hardware QA only. No listener on TCP, Runner endpoint or guest installer changes."""

import hashlib
import http.client
import json
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

IMAGE = "ghcr.io/ggml-org/llama.cpp@sha256:95cdc1510dbc5bc15735529353d72ace9fc96b9aeb0dd6c4cdaf1a6b3f70776f"
MODEL = "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/23749fefcc72300e3a2ad315e1317431b06b590a/Qwen3-0.6B-Q8_0.gguf"
DIGEST = "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"
SIZE = 639446688
UUID = r"GPU-[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"


def command(*args, timeout=30):
    return subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    ).stdout.strip()


def docker(*args, timeout=30):
    return command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, timeout=timeout)


def choose_device(output):
    available = []
    for row in output.splitlines():
        device, free = [x.strip() for x in row.split(",")]
        if not re.fullmatch(UUID, device) or not free.isdecimal():
            raise ValueError("Invalid GPU telemetry")
        available.append((int(free), device))
    if not available or max(available)[0] < 2048:
        raise ValueError("Need one GPU with 2048 MiB free")
    return max(available)[1]


def download(path):
    digest = hashlib.sha256()
    with urllib.request.urlopen(MODEL, timeout=60) as response, path.open("xb") as target:
        if not response.url.startswith("https://"):
            raise ValueError("Expected HTTPS")
        while chunk := response.read(1024**2):
            if target.tell() + len(chunk) > SIZE:
                raise ValueError("Oversize model")
            digest.update(chunk)
            target.write(chunk)
        if target.tell() != SIZE or digest.hexdigest() != DIGEST:
            raise ValueError("Incorrect model")


def chat(path, payload=None):
    connection = http.client.HTTPConnection("localhost")
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(45)
        stream.connect(str(path))
        connection.sock = stream
        try:
            if payload is None:
                connection.request("GET", "/health")
            else:
                connection.request(
                    "POST", "/v1/chat/completions", json.dumps(payload), {"Content-Type": "application/json"}
                )
            response = connection.getresponse()
            if response.status != 200:
                return None
            return json.loads(response.read(65536))
        finally:
            connection.close()


def verify(logs, response):
    if set(re.findall(r" - (CUDA\d+)\s+:", logs)) != {"CUDA0"}:
        raise ValueError("Expected exactly one visible CUDA device")
    if re.findall(r"offloaded (\d+)/(\d+) layers to GPU", logs) != [("29", "29")]:
        raise ValueError("Incomplete offload")
    match = re.search(r"CUDA0 model buffer size\s*=\s*([0-9.]+) MiB", logs)
    if not match or float(match[1]) < 550:
        raise ValueError("Missing GPU weights")
    answer = response["choices"][0]
    if answer["finish_reason"] != "stop" or not re.search(r"\b42\b", answer["message"]["content"]):
        raise ValueError("Incorrect or incomplete answer")
    return {"layers": 29, "model_mib": float(match[1]), "visible_cuda_devices": 1, "answered": True}


def experiment(report, wsl):
    report["stage"] = "platform"
    if (
        platform.system() != "Linux"
        or os.geteuid() == 0
        or wsl != ("microsoft" in platform.release().lower())
    ):
        raise RuntimeError("Unexpected environment")
    if wsl and (os.getuid() != 1001 or not Path("/usr/lib/ai-station-wsl-build.json").is_file()):
        raise RuntimeError("Expected station guest")
    report["stage"] = "gpu"
    smi = "/usr/lib/wsl/lib/nvidia-smi" if wsl else "/usr/bin/nvidia-smi"
    gpu = choose_device(command(smi, "--query-gpu=uuid,memory.free", "--format=csv,noheader,nounits"))
    report["stage"] = "runtime"
    if docker("info", "--format", "{{.OSType}}") != "linux":
        raise RuntimeError("Expected local Linux engine")
    try:
        docker("image", "inspect", IMAGE, "--format", "{{.Id}}")
    except subprocess.CalledProcessError:
        docker("pull", IMAGE, timeout=1200)
    report["stage"] = "model"
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="localune-cuda-") as tmp:
        root = Path(tmp)
        if root.resolve() != root:
            raise ValueError("Unexpected fixture path")
        model = root / "model.gguf"
        download(model)
        output = root / "runtime"
        output.mkdir(mode=0o700)
        report["stage"] = "create"
        cid = docker(
            "create",
            "--pull=never",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--read-only",
            "--memory=3g",
            "--memory-swap=3g",
            "--pids-limit=256",
            "--tmpfs",
            "/tmp:size=64m",
            "--gpus",
            f"device={gpu}",
            "--env",
            f"CUDA_VISIBLE_DEVICES={gpu}",
            "-v",
            f"{output}:/runtime",
            "-v",
            f"{model}:/models/model.gguf:ro",
            IMAGE,
            "--model",
            "/models/model.gguf",
            "--host",
            "/runtime/model.sock",
            "--alias",
            "localune-qa",
            "--ctx-size",
            "512",
            "--gpu-layers",
            "all",
            "--parallel",
            "1",
            "--no-webui",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--flash-attn",
            "on",
            "--fit",
            "off",
            "--split-mode",
            "none",
            "-lv",
            "4",
        )
        if not re.fullmatch(r"[a-f0-9]{64}", cid):
            raise ValueError("Unexpected container ID")
        try:
            report["stage"] = "start"
            docker("start", cid, timeout=90)
            report["stage"] = "health"
            address = output / "model.sock"
            for _ in range(120):
                try:
                    if chat(address):
                        break
                except (FileNotFoundError, ConnectionRefusedError):
                    pass
                time.sleep(0.5)
            else:
                raise TimeoutError("Inference unavailable")
            report["stage"] = "inference"
            response = chat(
                address,
                {
                    "model": "localune-qa",
                    "messages": [
                        {"role": "user", "content": "Reply with the result of 20 plus 22 using only digits."}
                    ],
                    "temperature": 0,
                    "max_tokens": 192,
                },
            )
            report["stage"] = "proof"
            # llama.cpp emits model allocation diagnostics on stderr.
            result = subprocess.run(
                ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "logs", cid],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
                env={"PATH": "/usr/bin:/bin"},
            )
            report.update(verify(result.stdout, response))
        finally:
            stage = report["stage"]
            report["stage"] = "cleanup"
            if docker("rm", "-f", cid) != cid:
                raise RuntimeError("Could not remove test container")
            report["stage"] = stage
    report.update(stage="done", status="passed")


if __name__ == "__main__":
    if sys.argv[1:] not in (["--run-linux-cuda"], ["--run-station-wsl-cuda"]):
        sys.exit("Explicit GPU QA opt-in required")
    wsl = sys.argv[1] == "--run-station-wsl-cuda"
    report = {"system": "windows-wsl" if wsl else "linux", "status": "failed"}
    try:
        experiment(report, wsl)
    except Exception as exc:
        report["error"] = type(exc).__name__
    print(json.dumps(report, sort_keys=True))
    sys.exit(0 if report["status"] == "passed" else 1)
