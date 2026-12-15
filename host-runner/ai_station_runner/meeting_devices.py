"""Linux meeting output. Only the live supervisor writes to this worker's stdin."""

import ctypes
import fcntl
import io
import json
import os
import re
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

SIZE = 512 * 512 * 4
SILENCE = bytes(SIZE)
LABEL = "Localune Camera"
PAIRS = (("Voice", "Mic"), ("Meeting", "Return"))


def camera_backend():
    # Static capability check only. The worker tests the actual device graph.
    if sys.platform != "linux":
        return None
    runtime = Path("/run/user") / str(os.getuid())
    if not (runtime / "pipewire-0").is_socket() or runtime.stat().st_uid != os.getuid():
        return None
    if not all(os.access("/usr/bin/" + tool, os.X_OK) for tool in ("python3", "pw-loopback", "pw-dump")):
        return None
    try:
        return "v4l2" if loopback() else "pipewire"
    except OSError:
        return None


def loopback():
    for path in sorted(Path("/sys/class/video4linux").glob("video[0-9]*")):
        if not re.fullmatch(r"video[0-9]+", path.name) or (path / "name").read_text().strip() != LABEL:
            continue
        if not path.resolve().is_relative_to("/sys/devices/virtual/video4linux"):
            continue
        device = Path("/dev") / path.name
        if not device.is_symlink() and device.is_char_device() and os.access(device, os.W_OK):
            return device
    return None


def audio_pair(sink, source):
    def properties(kind, name):
        return (
            f"media.class=Audio/{kind} node.name=localune_{name.lower()} "
            f'node.description="Localune {name}" priority.session=1 node.virtual=true'
        )

    return [
        "/usr/bin/pw-loopback",
        "-n",
        "localune_" + sink.lower() + "_link",
        "-c",
        "2",
        "--capture-props=" + properties("Sink", sink),
        "--playback-props=" + properties("Source", source),
    ]


def device_names():
    info = subprocess.check_output(["/usr/bin/pw-dump"], timeout=4)
    return {
        item["info"]["props"].get("node.name")
        for item in json.loads(info)
        if item.get("type") == "PipeWire:Interface:Node"
    }


def speaker_route(graph):
    """Report only whether the Meeting sink has a live playback link."""
    nodes = {row["id"]: row["info"]["props"] for row in graph if row.get("type") == "PipeWire:Interface:Node"}
    sinks = [
        key
        for key, props in nodes.items()
        if props.get("node.name") == "localune_meeting" and props.get("media.class") == "Audio/Sink"
    ]
    if len(sinks) != 1:
        return "unknown"
    for row in graph:
        if row.get("type") != "PipeWire:Interface:Link":
            continue
        link = row["info"]
        if link.get("input-node-id") == sinks[0] and link.get("state") == "active":
            return "connected"
    return "disconnected"


def watch_speaker(stop_event):
    # The camera thread must never wait for the desktop sound server.
    last = None
    while not stop_event.is_set():
        try:
            raw = subprocess.check_output(["/usr/bin/pw-dump"], timeout=2, stderr=subprocess.DEVNULL)
            state = speaker_route(json.loads(raw))
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
            state = "unknown"
        if state != last:
            print("speaker " + state, flush=True)
            last = state
        stop_event.wait(2)


def start_audio(children):
    names = {"localune_" + part.lower() for pair in PAIRS for part in pair}
    if names & device_names():
        raise RuntimeError("Localune meeting devices are already in use")
    parent = os.getpid()

    def guard():
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != parent:
            os._exit(1)

    for pair in PAIRS:
        children.append(subprocess.Popen(audio_pair(*pair), preexec_fn=guard))
    for _ in range(25):
        if names <= device_names():
            return
        time.sleep(0.1)
    raise RuntimeError("PipeWire could not create the meeting devices")


def pipeline_spec(device):
    destination = (
        f"v4l2sink device={device} sync=false"
        if device
        else 'pipewiresink mode=provide sync=false stream-properties="props,media.class=Video/Source,'
        'media.role=Camera,node.name=localune_camera,node.description=Localune-Camera"'
    )
    return (
        "appsrc name=frames is-live=true do-timestamp=true format=time block=false "
        "max-buffers=1 leaky-type=downstream caps=video/x-raw,format=RGBA,width=512,height=512,framerate=25/1 "
        # Retimestamp delivered frames so a late reader never waits for the entire idle period.
        f"! identity datarate={SIZE * 25} ! videoscale add-borders=true ! video/x-raw,width=640,height=480,pixel-aspect-ratio=1/1 "
        '! textoverlay name=badge silent=true text="Localune  ·  AI AVATAR" font-desc="Sans Bold 14" '
        "shaded-background=true halignment=center valignment=bottom ypad=65 "
        "! videoconvert ! video/x-raw,format=YUY2 ! " + destination
    )


def decode(data):
    from PIL import Image

    with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
        if image.size != (512, 512):
            raise ValueError("Unexpected meeting frame dimensions")
        return image.convert("RGBA").tobytes()


def serve(camera, children):
    import threading

    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import GLib, Gst

    Gst.init(None)
    device = loopback()
    if camera != ("v4l2" if device else "pipewire"):
        raise RuntimeError("Meeting camera changed during startup")
    pipeline = Gst.parse_launch(pipeline_spec(device))
    frames = pipeline.get_by_name("frames")
    badge = pipeline.get_by_name("badge")
    labelled = False
    main = GLib.MainLoop()
    latest = SILENCE
    stamp = 0.0
    pending = bytearray()
    sent = 0
    failed = []
    stopping = threading.Event()
    watcher = threading.Thread(target=watch_speaker, args=(stopping,), daemon=True)

    def stop(reason=None):
        if reason:
            failed.append(reason)
        main.quit()
        return False

    def receive(fd, condition):
        nonlocal latest, stamp, labelled
        if condition & (GLib.IO_HUP | GLib.IO_ERR):
            return stop()
        try:
            chunk = os.read(fd, 65536)
            if not chunk:
                return stop()
            pending.extend(chunk)
            while len(pending) >= 4:
                size = struct.unpack_from("!I", pending)[0]
                if not 1 < size <= 512 * 1024 + 1:
                    return stop("Invalid camera frame length")
                if len(pending) < size + 4:
                    break
                if pending[4] not in (0, 1):
                    return stop("Invalid camera label")
                latest = decode(pending[5 : size + 4])
                if labelled != bool(pending[4]):
                    labelled = bool(pending[4])
                    badge.set_property("silent", not labelled)
                del pending[: size + 4]
                stamp = time.monotonic()
            return True
        except Exception:
            return stop("Invalid camera frame")

    def tick():
        nonlocal sent
        now = time.monotonic()
        if any(proc.poll() is not None for proc in children):
            return stop("The meeting audio route was lost")
        event = pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
        if event:
            return stop("Camera stream failed. Check PipeWire and the Localune loopback device.")
        # Never retain a visible portrait after its publisher disappears.
        data = latest if now - stamp < 1.5 else SILENCE
        buffer = Gst.Buffer.new_allocate(None, SIZE, None)
        buffer.fill(0, data)
        buffer.duration = Gst.SECOND // 25
        if frames.emit("push-buffer", buffer) != Gst.FlowReturn.OK:
            return stop("Camera is unavailable")
        sent += 1
        if sent == 5:
            print("ready", flush=True)
            if children:
                watcher.start()
        return True

    try:
        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Camera could not start")
        GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, 0, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, receive)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, stop)
        GLib.timeout_add(40, tick)
        main.run()
        if failed:
            raise RuntimeError(failed[0])
    finally:
        stopping.set()
        pipeline.set_state(Gst.State.NULL)
        if watcher.is_alive():
            watcher.join(timeout=2.5)


def run(camera, *, video_only=False):
    lock = Path(os.environ["XDG_RUNTIME_DIR"]) / "localune-meeting.lock"
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        children = []
        try:
            if not video_only:
                start_audio(children)
            serve(camera, children)
        finally:
            for proc in children:
                proc.terminate()
            for proc in children:
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    parent = int(sys.argv[1])
    if parent <= 1 or ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != parent:
        raise SystemExit(1)
    if sys.argv[3:] not in ([], ["video_only"]):
        raise SystemExit(1)
    run(sys.argv[2], video_only=bool(sys.argv[3:]))
