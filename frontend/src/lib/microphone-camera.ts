import { api } from "../api";
import { accountEpoch } from "./account-storage";
import { envelope, pollCall, type Session } from "./avatar-call";
import { randomId } from "./random-id";

export type CameraSource =
  | { avatar_id: string; avatar_version: number }
  | { image_artifact_id: string; portrait_authorized: true };
export type CameraState = {
  stage: string;
  ready: boolean;
  level: number;
  microphone?: string;
};
export function inputs(devices: MediaDeviceInfo[]) {
  return devices.filter(
    (d) =>
      d.kind === "audioinput" &&
      d.deviceId &&
      d.label &&
      !/localune (mic|return)/i.test(d.label) &&
      !["default", "communications"].includes(d.deviceId),
  );
}
export const missingInput =
  "No microphone detected. Connect a microphone or select the hands-free profile for your Bluetooth headset in Sound settings.";
export const disconnectedInput =
  "The selected microphone is unavailable. Reconnect it or choose another input for lip sync.";

// Bluetooth can report a connected device before its input profile is ready.
// Keep the original constraint for every attempt, including explicit IDs.
export async function openCameraMicrophone(
  deviceId: string,
  active: () => boolean,
  waiting: () => void,
) {
  for (let attempt = 0; active(); attempt++) {
    try {
      return await navigator.mediaDevices.getUserMedia({
        video: false,
        audio: {
          ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (error) {
      if (!active()) return;
      if (!(error instanceof DOMException)) throw error;
      if (error.name === "NotReadableError")
        throw new Error(
          "Cannot open the microphone. Check the system input or choose another microphone for lip sync.",
        );
      if (
        error.name !== "NotFoundError" &&
        !(deviceId && error.name === "OverconstrainedError")
      )
        throw error;
      if (attempt === 10)
        throw new Error(deviceId ? disconnectedInput : missingInput);
      if (!attempt) waiting();
      await new Promise((resolve) => window.setTimeout(resolve, 300));
    }
  }
}

export class MicrophoneCamera {
  private readonly epoch = accountEpoch();
  private audio?: AudioContext;
  private node?: AudioWorkletNode;
  private mic?: MediaStream;
  private socket?: WebSocket;
  private run?: string;
  private stopped = false;
  private frame = 0;
  private latest = 0;
  private ready = false;
  private block = new Int16Array(640);
  private half = false;
  private paused = false;
  label = false;
  constructor(
    private canvas: HTMLCanvasElement,
    private update: (patch: Partial<CameraState>) => void,
    private done: (error?: string) => void,
  ) {}
  private valid() {
    return !this.stopped && accountEpoch() === this.epoch;
  }
  async start(source: CameraSource, deviceId: string) {
    try {
      if (!navigator.mediaDevices?.getUserMedia)
        throw new Error("Open Localune on localhost to use your microphone.");
      const audio = (this.audio = new AudioContext({
        latencyHint: "interactive",
      }));
      await audio.resume();
      if (!this.valid()) return;
      await audio.audioWorklet.addModule(
        new URL("./avatar-mic.js?no-inline", import.meta.url),
      );
      if (!this.valid()) return;
      const mic = await openCameraMicrophone(
        deviceId,
        () => this.valid(),
        () => {
          this.update({ stage: "Waiting for microphone" });
        },
      );
      if (!mic) return;
      if (!this.valid()) {
        mic.getTracks().forEach((t) => t.stop());
        return;
      }
      this.mic = mic;
      const track = mic.getAudioTracks()[0];
      if (
        !track ||
        /localune (mic|return)/i.test(track.label) ||
        (deviceId && track.getSettings().deviceId !== deviceId)
      )
        throw new Error("Choose your own microphone on this computer.");
      track.enabled = false;
      track.onended = () =>
        this.stop(
          "Microphone disconnected. Choose a microphone and start again.",
        );
      this.update({ stage: "Preparing camera", microphone: track.label });
      const result = await api<Session>("/live/sessions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_request_id: randomId(),
          mode: "mic_avatar",
          meeting: true,
          ...source,
          maximum_seconds: 3600,
        }),
      });
      this.run = result.run.id;
      if (!this.valid()) {
        this.cancel();
        return;
      }
      let status = result;
      while (!status.ready) {
        if (
          ["failed", "interrupted", "canceled", "succeeded"].includes(
            status.run.status,
          )
        )
          throw new Error(
            status.run.error_message || "Camera preparation stopped.",
          );
        this.update({
          stage:
            status.run.status === "queued"
              ? "Waiting for GPU"
              : "Preparing camera",
        });
        await new Promise((resolve) => window.setTimeout(resolve, 600));
        const refresh = await pollCall<Session>(
          "/live/sessions/" + this.run,
          () => this.valid(),
        );
        if (!refresh || !this.valid()) return;
        status = refresh;
      }
      if (
        status.run.parameters.mode !== "mic_avatar" ||
        !status.run.parameters.meeting_camera
      )
        throw new Error("Camera output is unavailable.");
      this.update({ stage: "Connecting" });
      const url = new URL(
        "/api/live/sessions/" + this.run + "/stream",
        location.href,
      );
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const socket = (this.socket = new WebSocket(url));
      socket.binaryType = "arraybuffer";
      socket.onclose = () =>
        this.stop("Camera disconnected. Start again to resume.");
      socket.onerror = () => this.stop("Could not connect to the camera.");
      socket.onopen = () => {
        if (!this.valid()) {
          socket.close();
          return;
        }
        try {
          const node = (this.node = new AudioWorkletNode(audio, "avatar-mic"));
          node.port.onmessage = ({ data }) => this.send(data);
          track.enabled = true;
          // This processor emits PCM messages only. Its output is silent.
          audio
            .createMediaStreamSource(mic)
            .connect(node)
            .connect(audio.destination);
        } catch {
          this.stop("Could not start the microphone.");
        }
      };
      socket.onmessage = ({ data }) => {
        void this.draw(data).catch(() => this.stop("Camera preview failed."));
      };
    } catch (error) {
      this.stop(
        error instanceof DOMException && error.name === "NotAllowedError"
          ? "Allow microphone access in this browser to animate your portrait."
          : (error as Error).message,
      );
    }
  }
  private send(data: Int16Array) {
    if (!this.valid()) return this.stop();
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    if (this.socket.bufferedAmount > 32000 || this.frame - this.latest > 100)
      return this.stop("Camera stopped responding. Start again to resume.");
    if (!this.paused) this.block.set(data, this.half ? 320 : 0);
    this.half = !this.half;
    if (this.half) return;
    const body = new Uint8Array(1281);
    body[0] = Number(this.label);
    body.set(new Uint8Array(this.block.buffer), 1);
    this.socket.send(envelope(7, ++this.frame, body));
    if (this.frame % 3 === 0) {
      let energy = 0;
      for (const v of this.block) energy += v * v;
      this.update({ level: Math.min(1, Math.sqrt(energy / 640) / 4096) });
    }
  }
  private async draw(raw: ArrayBuffer) {
    if (!(raw instanceof ArrayBuffer) || raw.byteLength <= 18)
      throw new Error();
    const header = new DataView(raw);
    const seq = header.getUint32(6);
    if (
      header.getUint32(0) !== 0x41565452 ||
      header.getUint8(4) !== 1 ||
      header.getUint8(5) !== 19 ||
      !seq ||
      seq > this.frame
    )
      throw new Error();
    const image = await createImageBitmap(
      new Blob([raw.slice(18)], { type: "image/jpeg" }),
    );
    try {
      if (!this.valid() || seq <= this.latest) return;
      this.latest = seq;
      this.canvas.getContext("2d")?.drawImage(image, 0, 0, 512, 512);
      if (!this.ready) {
        this.ready = true;
        this.update({ ready: true, stage: "Camera live" });
      }
    } finally {
      image.close();
    }
  }
  pause(value: boolean) {
    this.paused = value;
    this.block.fill(0);
    this.mic?.getAudioTracks().forEach((t) => (t.enabled = !value));
    this.update({ stage: value ? "Lip sync paused" : "Camera live", level: 0 });
  }
  private cancel() {
    if (this.run)
      void api("/runs/" + this.run + "/cancel", {
        method: "POST",
        keepalive: true,
      }).catch(() => undefined);
  }
  stop(error?: string) {
    if (this.stopped) return;
    this.stopped = true;
    this.block.fill(0);
    this.node?.port.close();
    this.node?.disconnect();
    this.mic?.getTracks().forEach((t) => t.stop());
    void this.audio?.close();
    this.socket?.close();
    this.cancel();
    this.done(error);
  }
}
