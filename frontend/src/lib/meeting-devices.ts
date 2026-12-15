// The runner owns the camera and both audio routes for this call.
export function routes(devices: MediaDeviceInfo[]) {
  function one(kind: MediaDeviceKind, name: string) {
    const matches = devices.filter(
      (d) =>
        d.kind === kind &&
        d.label === "Localune " + name &&
        d.deviceId &&
        !["default", "communications"].includes(d.deviceId),
    );
    if (matches.length !== 1)
      throw new Error(
        "Chrome cannot identify all four Localune audio devices. Check microphone access and use Chrome on the same Ubuntu desktop as Localune.",
      );
    return matches[0].deviceId;
  }
  return {
    input: one("audioinput", "Return"),
    output: one("audiooutput", "Voice"),
    mic: one("audioinput", "Mic"),
    speaker: one("audiooutput", "Meeting"),
  };
}

export function headphones(devices: MediaDeviceInfo[]) {
  return devices
    .filter(
      (d) =>
        d.kind === "audiooutput" &&
        d.deviceId &&
        d.label &&
        !["default", "communications"].includes(d.deviceId) &&
        !d.label.toLowerCase().includes("localune"),
    )
    .map(({ deviceId, label }) => ({ id: deviceId, label }));
}
type RoutingContext = AudioContext & {
  setSinkId?: (id: string) => Promise<void>;
  sinkId?: string;
};
export type CameraKind = "v4l2" | "pipewire";
export class MeetingDevices {
  private room?: Window;
  private monitor?: HTMLAudioElement;
  private mix?: MediaStreamAudioDestinationNode;
  private outputs: ReturnType<typeof headphones> = [];
  private preview?: CanvasRenderingContext2D;
  private ids?: ReturnType<typeof routes>;
  private closed = false;
  private context?: RoutingContext;
  constructor(private fail: (error: Error) => void) {}
  private lost = () => {
    if (!this.closed)
      this.fail(
        new Error("Meeting connection lost. Start a new meeting from Talk."),
      );
  };
  private changed = async () => {
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      if (
        this.monitor &&
        !headphones(devices).some((d) => d.id === this.monitor?.sinkId)
      )
        this.stopMonitor();
      const current = routes(devices);
      if (JSON.stringify(current) !== JSON.stringify(this.ids)) this.lost();
    } catch {
      this.lost();
    }
  };
  private sinkChanged = () => {
    if (this.context?.sinkId !== this.ids?.output) this.lost();
  };
  checkSupport(audio: RoutingContext) {
    if (
      !audio.setSinkId ||
      !navigator.mediaDevices?.enumerateDevices ||
      !navigator.mediaDevices.getUserMedia
    )
      throw new Error("Use Chrome on the Ubuntu computer running Localune.");
  }
  private async discover() {
    // Chrome may see no input until the runner publishes the PipeWire pairs.
    // Wait for enumeration before requesting a grant, and never use the
    // permission probe as a call input.
    let probed = false;
    const deadline = performance.now() + 5000;
    for (;;) {
      if (this.closed) throw new Error("Meeting stopped");
      const media = await navigator.mediaDevices.enumerateDevices();
      if (this.closed) throw new Error("Meeting stopped");
      const inputs = media.filter((d) => d.kind === "audioinput");
      if (inputs.length && !inputs.some((d) => d.label) && !probed) {
        try {
          const probe = await navigator.mediaDevices.getUserMedia({
            audio: true,
          });
          probe.getTracks().forEach((t) => t.stop());
          probed = true;
          continue;
        } catch (error) {
          if (!(
            error instanceof DOMException && error.name === "NotFoundError"
          ))
            throw error;
        }
      }
      if (
        ["Return", "Mic", "Voice", "Meeting"].every((name) =>
          media.some((d) => d.label === "Localune " + name),
        ) ||
        performance.now() >= deadline
      )
        return media;
      await new Promise((resolve) => window.setTimeout(resolve, 150));
    }
  }
  async open(audio: RoutingContext) {
    if (!audio.setSinkId) throw new Error("Audio routing requires Chrome.");
    const media = await this.discover();
    const ids = (this.ids = routes(media));
    if (this.closed) throw new Error("Meeting stopped");
    await audio.setSinkId(ids.output);
    if (this.closed || audio.sinkId !== ids.output)
      throw new Error("Cannot route the avatar to Localune Mic.");
    this.context = audio;
    this.outputs = headphones(media);
    this.mix = audio.createMediaStreamDestination();
    audio.addEventListener("sinkchange", this.sinkChanged);
    navigator.mediaDevices.addEventListener("devicechange", this.changed);
    return { device: ids.input, outputs: this.outputs };
  }
  tap(node: AudioNode) {
    if (this.mix) node.connect(this.mix);
  }
  async monitorOn(id: string) {
    this.stopMonitor();
    if (!id) return;
    if (!this.mix || this.closed || !this.outputs.some((d) => d.id === id))
      throw new Error("Choose an available headset.");
    const player = (this.monitor = new Audio());
    await player.setSinkId(id);
    if (this.monitor !== player || this.closed) return;
    player.srcObject = this.mix.stream;
    await player.play();
  }
  private stopMonitor() {
    this.monitor?.pause();
    if (this.monitor) this.monitor.srcObject = null;
    this.monitor = undefined;
  }
  popout() {
    if (!this.room || this.room.closed) {
      const room = window.open("", "_blank", "popup,width=560,height=560");
      if (!room)
        throw new Error("Allow a pop-up to open the avatar-only window.");
      this.room = room;
      room.opener = null;
      room.document.title = "Localune · AI Avatar";
      room.document.body.style.cssText =
        "margin:0;background:#111;display:grid;place-items:center;height:100vh";
      const canvas = room.document.createElement("canvas");
      canvas.width = canvas.height = 512;
      canvas.style.width = "min(100vw,100vh)";
      room.document.body.append(canvas);
      this.preview = canvas.getContext("2d") ?? undefined;
    }
    this.room.focus();
  }
  publish(ctx: CanvasRenderingContext2D, showLabel = false) {
    if (this.closed) return;
    const p = this.preview;
    if (p && !this.room?.closed) {
      p.drawImage(ctx.canvas, 0, 0);
      if (!showLabel) return;
      p.fillStyle = "#101216dd";
      p.fillRect(141, 451, 230, 38);
      p.font = "bold 18px sans-serif";
      p.textAlign = "center";
      p.fillStyle = "#fff";
      p.fillText("Localune · AI AVATAR", 256, 477);
    }
  }
  close() {
    this.closed = true;
    this.context?.removeEventListener("sinkchange", this.sinkChanged);
    navigator.mediaDevices?.removeEventListener("devicechange", this.changed);
    this.stopMonitor();
    this.mix?.stream.getTracks().forEach((t) => t.stop());
    this.room?.close();
    this.preview = undefined;
  }
}
