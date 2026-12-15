import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Mic, MicOff, Video, VideoOff, UserRound } from "lucide-react";
import { api } from "../api";
import { Button } from "../components/ui/button";
import MediaInput from "../components/media/MediaInput";
import { ErrorNotice } from "../components/common";
import {
  MicrophoneCamera,
  inputs,
  missingInput,
  disconnectedInput,
  type CameraState,
  type CameraSource,
} from "../lib/microphone-camera";

type Saved = {
  id: string;
  version: number;
  profile: { name: string; portrait: string; authorized: boolean };
};
const idle: CameraState = { stage: "Camera off", ready: false, level: 0 };
export default function VideoOnly({
  profiles,
  selected,
  onActive,
}: {
  profiles: Saved[];
  selected: string;
  onActive: (value: boolean) => void;
}) {
  const cap = useQuery({
    queryKey: ["talk-camera-capability"],
    queryFn: () =>
      api<{
        available: boolean;
        meeting_camera?: "v4l2" | "pipewire";
        reason?: string;
      }>("/live/capabilities?mode=mic_avatar"),
  });
  const [choice, setChoice] = useState<string>();
  const [photo, setPhoto] = useState("");
  const [consent, setConsent] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [state, setState] = useState(idle);
  const [paused, setPaused] = useState(false);
  const [sources, setSources] = useState<MediaDeviceInfo[]>([]);
  const [noInputs, setNoInputs] = useState(false);
  const [device, setDevice] = useState("");
  const canvas = useRef<HTMLCanvasElement>(null);
  const camera = useRef<MicrophoneCamera | undefined>(undefined);
  const id = choice ?? (selected || profiles[0]?.id || "");
  const profile = profiles.find((p) => p.id === id);
  const portrait = profile?.profile.portrait ?? photo;
  const active = state !== idle;
  const lostSelection = !!device && !sources.some((d) => d.deviceId === device);
  const available = cap.data?.available && cap.data.meeting_camera;
  useEffect(() => {
    let alive = true;
    let generation = 0;
    const refresh = async () => {
      const current = ++generation;
      const devices = await navigator.mediaDevices
        ?.enumerateDevices?.()
        .catch(() => undefined);
      if (!devices || !alive || current !== generation) return;
      const available = inputs(devices);
      setSources(available);
      // An anonymous input can be a real mic awaiting first-use permission.
      const hidden = devices.some((d) => d.kind === "audioinput" && !d.label);
      setNoInputs(!available.length && !hidden);
      if (available.length)
        setError((e) =>
          e === missingInput ||
          (e === disconnectedInput &&
            available.some((d) => d.deviceId === device))
            ? ""
            : e,
        );
    };
    refresh();
    navigator.mediaDevices?.addEventListener("devicechange", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      alive = false;
      window.removeEventListener("focus", refresh);
      navigator.mediaDevices?.removeEventListener("devicechange", refresh);
    };
  }, [device, state.microphone]);
  useEffect(() => {
    const close = () => camera.current?.stop();
    window.addEventListener("pagehide", close);
    return () => {
      window.removeEventListener("pagehide", close);
      const previous = camera.current;
      camera.current = undefined;
      previous?.stop();
    };
  }, []);
  function start() {
    if (
      !canvas.current ||
      camera.current ||
      !portrait ||
      !available ||
      (profile ? !profile.profile.authorized : !consent)
    )
      return;
    const source: CameraSource = profile
      ? { avatar_id: profile.id, avatar_version: profile.version }
      : { image_artifact_id: portrait, portrait_authorized: true };
    const session: MicrophoneCamera = new MicrophoneCamera(
      canvas.current,
      (patch) => {
        if (camera.current === session) setState((s) => ({ ...s, ...patch }));
      },
      (message) => {
        if (camera.current !== session) return;
        camera.current = undefined;
        setError(message ?? "");
        setState(idle);
        setPaused(false);
        onActive(false);
      },
    );
    setError("");
    camera.current = session;
    session.label = label;
    onActive(true);
    setState({ ...idle, stage: "Connecting microphone" });
    void session.start(source, device);
  }
  const [label, setLabel] = useState(false);
  return (
    <>
      <ErrorNotice error={cap.error} />
      {cap.data && !available && (
        <p className="notice">
          {cap.data.reason || "Meeting camera unavailable."}
        </p>
      )}
      {error && (
        <p role="alert" className="notice">
          {error}
        </p>
      )}
      <div className="talk-layout">
        <section className="panel talk-stage" aria-label="Video only preview">
          <div className="talk-screen">
            {!state.ready &&
              (portrait ? (
                <img
                  src={"/api/artifacts/" + portrait + "/thumbnail"}
                  alt="Selected portrait"
                />
              ) : (
                <div className="talk-placeholder">
                  <UserRound size={68} strokeWidth={1} />
                  <strong>Choose a portrait</strong>
                </div>
              ))}
            <canvas
              aria-label="Microphone animated portrait"
              hidden={!state.ready}
              width={512}
              height={512}
              ref={canvas}
            />
            <span className="talk-tag">VIDEO ONLY</span>
            <div className="talk-status" role="status">
              <i className={state.ready ? "ready" : ""} />
              {state.stage}
              {state.ready && (
                <meter
                  min="0"
                  max="1"
                  value={state.level}
                  aria-label="Microphone level"
                />
              )}
            </div>
          </div>
          <div className="talk-buttons">
            {active ? (
              <>
                {state.ready && (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      camera.current?.pause(!paused);
                      setPaused(!paused);
                    }}
                  >
                    {paused ? <Mic size={16} /> : <MicOff size={16} />}
                    {paused ? "Resume lip sync" : "Pause lip sync"}
                  </Button>
                )}
                <Button
                  className="talk-end"
                  onClick={() => camera.current?.stop()}
                >
                  <VideoOff size={16} />
                  Stop camera
                </Button>
              </>
            ) : (
              <Button
                disabled={
                  !available ||
                  uploading ||
                  !portrait ||
                  (profile ? !profile.profile.authorized : !consent)
                }
                onClick={start}
              >
                <Video size={16} />
                Start avatar camera
              </Button>
            )}
          </div>
          <span className="muted">
            {active
              ? "Turn off video in Teams before stopping. Leaving this page stops the camera."
              : "Your webcam stays off. Sessions last up to an hour."}
          </span>
        </section>
        <section className="panel talk-options">
          <label>
            Avatar
            <select
              disabled={active || uploading}
              value={id}
              onChange={(e) => {
                setChoice(e.target.value);
                setError("");
              }}
            >
              {profiles.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.profile.name}
                </option>
              ))}
              <option value="">Use a photo</option>
            </select>
          </label>
          {!profile && (
            <>
              <MediaInput
                kind="image"
                label="Portrait"
                hint="One face, looking forward · PNG or JPEG"
                value={photo}
                onChange={(value) => {
                  setPhoto(value);
                  setConsent(false);
                }}
                disabled={active || uploading}
                onBusy={setUploading}
              />
              <label>
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={active || !photo}
                  onChange={(e) => setConsent(e.target.checked)}
                />
                I have permission to use this portrait.
              </label>
            </>
          )}
          {active && state.microphone ? (
            <span>Microphone · {state.microphone}</span>
          ) : (
            <label>
              Microphone for lip sync
              <select
                disabled={active}
                value={device}
                onChange={(e) => {
                  setDevice(e.target.value);
                  setError("");
                }}
              >
                <option value="">System default</option>
                {lostSelection && (
                  <option disabled value={device}>
                    Selected microphone disconnected
                  </option>
                )}
                {sources.map((d) => (
                  <option key={d.deviceId} value={d.deviceId}>
                    {d.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!active && !error && (lostSelection || noInputs) && (
            <span role="status" className="notice">
              {lostSelection ? disconnectedInput : missingInput}
            </span>
          )}
          <label>
            <input
              type="checkbox"
              checked={label}
              onChange={(e) => {
                setLabel(e.target.checked);
                if (camera.current) camera.current.label = e.target.checked;
              }}
            />
            Show “Localune · AI AVATAR” on video
          </label>
          <div className="talk-camera-guide">
            <strong>In Teams or Zoom</strong>
            <p>
              Once the preview is live, choose{" "}
              <b>
                {available === "pipewire"
                  ? "Localune-Camera"
                  : "Localune Camera"}
              </b>{" "}
              as your camera. Keep your own microphone and speakers.
            </p>
            <p>
              Pausing lip sync only stops mouth movement. Mute yourself in the
              meeting app separately.
            </p>
          </div>
          <span className="muted">
            Tell participants you’re using an avatar. Microphone audio drives
            the portrait locally. Localune does not record, transcribe or
            replace your voice.
          </span>
        </section>
      </div>
    </>
  );
}
