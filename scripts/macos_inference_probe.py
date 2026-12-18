"""Opt-in actual native model experiment; never installer/platform qualification."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from ai_station_runner import darwin_llama as native
from ai_station_runner.environment_files import read_json
from ai_station_runner.local_model import Completion
from ai_station_runner.runtime_install import atomic_json
from ai_station_runner.speech_environment import verified_object


def private_directory(path):
    path = Path(path)
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Use a canonical private directory owned by the current user")
    return path


async def reply(manager, identity):
    class Incoming:
        async def is_disconnected(self):
            return False

    request = Completion(
        model=str(identity),
        messages=[{"role": "user", "content": "Reply with the text MAC_NATIVE_OK."}],
        temperature=0,
        max_tokens=128,
        stream=True,
        reasoning={"enabled": False},
    )

    async def receive():
        response = await manager.completion(identity, request, Incoming())
        data = bytearray()
        try:
            async for chunk in response.body_iterator:
                data.extend(chunk.encode() if isinstance(chunk, str) else chunk)
                if len(data) > 262144:
                    raise ValueError("Native probe response exceeds its bound")
        finally:
            await response.body_iterator.aclose()
        return data

    data = await asyncio.wait_for(receive(), timeout=120)
    text = []
    done = False
    for line in data.decode("utf-8").splitlines():
        if not line.startswith("data:"):
            continue
        item = line[5:].strip()
        if item == "[DONE]":
            done = True
            continue
        value = json.loads(item)
        if done or not isinstance(value, dict) or value.get("error"):
            raise ValueError("Native probe stream failed")
        for choice in value.get("choices", []):
            part = choice.get("delta", {}).get("content")
            if part is not None:
                if not isinstance(part, str):
                    raise ValueError("Native probe content must be text")
                text.append(part)
    content = "".join(text).strip()
    if not done or not content:
        raise ValueError("Native probe did not receive a complete text response")
    return {"characters": len(content), "sha256": hashlib.sha256(content.encode()).hexdigest()}


def ready(manager, body, check, proof):
    while True:
        check()
        snapshot = manager.inspect(body.instance_id)
        if snapshot["status"] == "ready":
            return snapshot
        if snapshot["status"] != "loading":
            proof["native_failure"] = {
                key: snapshot.get(key) for key in ("status", "alive", "exit_code", "error")
            }
            raise RuntimeError("Native probe requires inspection before continuation")
        time.sleep(0.1)


class MetalFixtureProcesses(native.DarwinProcessManager):
    """Only for the explicit private diagnostic. Preserve the native process gate."""

    def start(self, *, argv, run_id, capture_output=False, **kwargs):
        # The model manager requires suppressed process output during both
        # handoffs. Only the disposable fixture writes a separate llama.cpp log.
        folder = self.data_dir / "runs" / str(UUID(run_id))
        if capture_output or folder.resolve() != folder or folder.exists():
            raise ValueError("Metal diagnostics require a fresh private fixture")
        # Metal on unified memory reports zero-sized views for mapped
        # tensors. Require an actual allocation in this small fixture only.
        return super().start(
            argv=[*argv, "--load-mode", "none", "-lv", "4", "--log-file", str(folder / "metal.log")],
            run_id=run_id,
            capture_output=False,
            **kwargs,
        )


def owner(request):
    """Fixed isolated child: publish a handoff, then exit without stopping its model."""
    if platform.system() != "Darwin" or os.geteuid() == 0:
        raise RuntimeError("Native owner qualification requires an ordinary Mac user")
    request = Path(request)
    private_directory(request.parent)
    value = read_json(request)
    if set(value) != {"data_root", "socket_root", "load"}:
        raise ValueError("Invalid native owner fixture")
    root, sockets = private_directory(value["data_root"]), private_directory(value["socket_root"])
    body = native.NativeLoad.model_validate(value["load"])
    if body.compute == "metal":
        manager = native.NativeLlamaManager(root, sockets, processes=MetalFixtureProcesses(root))
    else:
        manager = native.NativeLlamaManager(root, sockets)
    proof = {}
    deadline = time.monotonic() + 720

    def check():
        if time.monotonic() > deadline:
            raise TimeoutError("Native owner qualification deadline exceeded")

    try:
        manager.load(body)
        snapshot = ready(manager, body, check, proof)
        result = {
            "instance_id": str(body.instance_id),
            "model_pid": snapshot["pid"],
            "owner_pid": os.getpid(),
            "reply": asyncio.run(reply(manager, body.instance_id)),
        }
        atomic_json(request.parent, "owner-result.json", result)
    except BaseException as exc:
        proof["error_type"] = type(exc).__name__
        atomic_json(request.parent, "owner-failure.json", proof)
        manager.stop(body.instance_id, ["manage_models"])
        raise
    finally:
        manager.close()


def owner_process(root, sockets, body, output, check, proof):
    request = output / "owner-request.json"
    atomic_json(
        output,
        request.name,
        {
            "data_root": str(root),
            "socket_root": str(sockets),
            "load": body.model_dump(mode="json"),
        },
    )
    child = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("macos_inference_owner.py")),
            "--run-native-inference",
            str(request),
        ],
        cwd=output,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "LANG": "C.UTF-8",
            "AI_STATION_DATA_HOST_PATH": str(root),
        },
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        umask=0o077,
    )
    try:
        while child.poll() is None:
            check()
            time.sleep(0.05)
        if child.returncode != 0:
            failure = output / "owner-failure.json"
            if failure.exists():
                value = read_json(failure)
                if isinstance(value.get("native_failure"), dict):
                    proof["native_failure"] = {
                        key: value["native_failure"].get(key)
                        for key in ("status", "alive", "exit_code", "error")
                    }
            raise RuntimeError("Native owner process failed; inspect the retained private proof")
        result = read_json(output / "owner-result.json")
        if (
            set(result) != {"instance_id", "model_pid", "owner_pid", "reply"}
            or result["instance_id"] != str(body.instance_id)
            or type(result["owner_pid"]) is not int
            or result["owner_pid"] != child.pid
            or type(result["model_pid"]) is not int
            or result["model_pid"] <= 0
            or result["model_pid"] == child.pid
            or not isinstance(result["reply"], dict)
            or set(result["reply"]) != {"characters", "sha256"}
            or type(result["reply"]["characters"]) is not int
            or not 0 < result["reply"]["characters"] <= 262144
            or not re.fullmatch(r"[a-f0-9]{64}", str(result["reply"]["sha256"]))
        ):
            raise ValueError("The native owner handoff identity or reply changed")
        proof["owner_process_exit_confirmed"] = True
        return result
    finally:
        if child.poll() is None:
            # Only this immediate, unreaped helper is signaled. The separately
            # journaled model is stopped by run() through its native identity.
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)


def run(data_root, output, digest, compute, context_size, *, opted_in=False, cross_process=False):
    architecture = platform.machine()
    version = platform.mac_ver()[0]
    if (
        not opted_in
        or platform.system() != "Darwin"
        or os.geteuid() == 0
        or architecture not in {"arm64", "x86_64"}
        or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version)
        or tuple(map(int, version.split("."))) < (13, 3)
    ):
        raise RuntimeError("Explicit opt-in on an ordinary native macOS 13.3+ user is required")
    if compute not in {"cpu", "metal"} or (compute == "metal" and architecture != "arm64"):
        raise ValueError("Select CPU or the reviewed Apple Silicon Metal profile")
    root = private_directory(data_root)
    output = Path(output)
    private_directory(output.parent)
    # A developer fixture must not adopt a running/previous station or its journal.
    if os.path.lexists(root / "runtime"):
        raise ValueError("Use fresh probe data containing verified inputs but no runtime directory")
    deadline = time.monotonic() + 900

    def check():
        if time.monotonic() > deadline:
            raise TimeoutError("Native probe preparation/startup deadline exceeded")

    model = native.verify_owned_model(root, "models/store/" + digest, digest)
    info = model.stat()
    verified_object(root, {"sha256": digest, "size_bytes": info.st_size}, check)
    context = native.inspect_context(model, info.st_size, info.st_mtime)
    ram = native.memory_budget(info.st_size, context_size, context)
    device = None
    if compute == "metal":
        report = native.collect(root).get("metal") or {}
        devices = report.get("devices") or []
        if not report.get("complete") or len(devices) != 1:
            raise ValueError("Native Metal probe needs one completely observed device")
        device = devices[0].get("registry_id")
    output.mkdir(mode=0o700)  # Existing proof is never overwritten/replayed.
    proof = {
        "status": "preparing",
        "platform": "Darwin",
        "architecture": architecture,
        "os_version": version,
        "source_revision": native.bundle.SOURCE,
        "model_sha256": digest,
        "compute": compute,
        "context_size": context_size,
        "ram_mib": ram,
        "memory_enforcement": "admission_only",
        "zero_swap_guaranteed": False,
        "macos_installer_qualified": False,
        "cross_process_restart_tested": False,
        "other_os_user_tested": False,
        "probe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "lifecycle_sha256": hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest(),
    }
    atomic_json(output, "proof.json", proof)
    managers = []
    body = None
    sockets = None
    stopped = False
    try:
        (root / "runtime").mkdir(mode=0o700)  # Exclusive claim, including concurrent probe invocations.
        operation = uuid4()
        prepared = native.bundle.prepare(
            root, operation, architecture, check=check, progress=lambda _: check()
        )
        proof["bundle_manifest_sha256"] = prepared["manifest_sha256"]
        # /tmp is an alias on macOS; resolve the directory we just created,
        # rather than attempting a long per-user temporary socket address.
        sockets = Path(tempfile.mkdtemp(prefix="ais-mac-", dir="/tmp")).resolve(strict=True)
        manager = native.NativeLlamaManager(root, sockets)
        managers.append(manager)
        body = native.NativeLoad(
            instance_id=uuid4(),
            run_id=uuid4(),
            bundle_operation_id=operation,
            bundle_manifest_sha256=prepared["manifest_sha256"],
            architecture=architecture,
            compute=compute,
            metal_registry_id=device,
            model_path="models/store/" + digest,
            model_sha256=digest,
            size_bytes=info.st_size,
            mtime=info.st_mtime,
            context_size=context_size,
            ram_mib=ram,
            startup_deadline_at=datetime.now(timezone.utc) + timedelta(seconds=600),
            permissions=["manage_models", "filesystem_read"],
        )
        proof.update(
            status="loading",
            instance_id=str(body.instance_id),
            run_id=str(body.run_id),
            socket_root=str(sockets),
        )
        atomic_json(output, "proof.json", proof)
        if cross_process:
            manager.close()
            first = owner_process(root, sockets, body, output, check, proof)
            if proof.get("owner_process_exit_confirmed") is not True:
                raise ValueError("The original native owner has not exited")
            proof["first_reply"], pid = first["reply"], first["model_pid"]
        else:
            manager.load(body)
            snapshot = ready(manager, body, check, proof)
            proof["first_reply"] = asyncio.run(reply(manager, body.instance_id))
            pid = snapshot["pid"]
            manager.close()
        replacement = native.NativeLlamaManager(root, sockets)
        managers.append(replacement)
        attached = replacement.load(body)
        if attached["status"] != "ready" or attached["pid"] != pid:
            raise ValueError("Native observer replacement did not retain the original ready model")
        proof["retained_reply"] = asyncio.run(reply(replacement, body.instance_id))
        proof.update(
            observer_replacement=True,
            native_inference_passed=True,
            cross_process_restart_tested=cross_process,
        )
    except BaseException as exc:
        proof.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        try:
            if managers and body is not None:
                snapshot = managers[-1].stop(body.instance_id, ["manage_models"])
                stop_deadline = time.monotonic() + 3
                while snapshot["status"] == "stopping" and time.monotonic() < stop_deadline:
                    time.sleep(0.05)
                    snapshot = managers[-1].inspect(body.instance_id)
                stopped = snapshot["status"] in {"stopped", "failed"} and snapshot["alive"] is False
                if not stopped:
                    proof.update(status="inspection_required")
            elif body is None:
                stopped = True  # No dispatch was possible yet.
        except BaseException as exc:
            proof.update(status="inspection_required", stop_error_type=type(exc).__name__)
            raise
        finally:
            for manager in managers:
                manager.close()
            proof["owned_stop_confirmed"] = stopped
            if stopped and sockets is not None:
                try:
                    shutil.rmtree(sockets)
                    proof["socket_cleanup_confirmed"] = True
                except OSError as exc:
                    proof.update(
                        status="inspection_required",
                        cleanup_error_type=type(exc).__name__,
                        socket_cleanup_confirmed=False,
                    )
            if proof.get("native_inference_passed") and stopped and proof["status"] == "loading":
                proof["status"] = "passed_native_probe_only"
            atomic_json(output, "proof.json", proof)
    if not stopped or proof["status"] != "passed_native_probe_only":
        raise RuntimeError("Inspect the retained native process and proof before continuing")
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--compute", choices=["cpu", "metal"], required=True)
    parser.add_argument("--context-size", type=int, default=4096)
    parser.add_argument("--run-native-inference", action="store_true")
    parser.add_argument("--cross-process-recovery", action="store_true")
    args = parser.parse_args()

    def interrupted(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        result = run(
            args.data_root,
            args.output,
            args.model_sha256,
            args.compute,
            args.context_size,
            opted_in=args.run_native_inference,
            cross_process=args.cross_process_recovery,
        )
    except KeyboardInterrupt:
        print(json.dumps({"status": "interrupted"}))
        return 130
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    print(json.dumps({"status": result["status"], "macos_installer_qualified": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
