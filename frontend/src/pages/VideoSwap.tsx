import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Download, Film, ScanFace, Square } from "lucide-react";
import { api, type Run } from "../api";
import { ErrorNotice, PageTitle } from "../components/common";
import MediaInput from "../components/media/MediaInput";
import { Button } from "../components/ui/button";
import { randomId } from "../lib/random-id";
import "./VideoSwap.css";

type Render = { run: Run; output_id: string | null };
const historyKey = ["video-swap", "runs"];
const running = (run: Run) =>
  !["succeeded", "failed", "canceled", "interrupted"].includes(run.status);
function progress(run: Run) {
  if (running(run)) {
    if (run.status === "cancel_requested") return "Stopping…";
    switch (run.metadata?.swap_phase) {
      case "voice":
        return "Converting voice";
      case "faces":
        return (
          "Replacing face · " + String(run.metadata.swap_frames) + " frames"
        );
      case "encoding":
        return "Saving MP4";
    }
  }
  return run.status;
}
function Comparison({ source, output }: { source: unknown; output: string }) {
  const player = useRef<HTMLVideoElement>(null);
  const position = useRef({ seconds: 0, playing: false });
  const [original, setOriginal] = useState(false);
  const [failed, setFailed] = useState(false);
  function switchTo(next: boolean) {
    const video = player.current;
    if (!video || next === original) return;
    if (video.readyState > 0)
      position.current = { seconds: video.currentTime, playing: !video.paused };
    video.pause();
    setFailed(false);
    setOriginal(next);
  }
  return (
    <>
      {typeof source === "string" && (
        <div
          className="swap-switch"
          role="group"
          aria-label="Compare at the same time"
        >
          <button
            type="button"
            aria-pressed={original}
            onClick={() => switchTo(true)}
          >
            Original
          </button>
          <button
            type="button"
            aria-pressed={!original}
            onClick={() => switchTo(false)}
          >
            Video Swap
          </button>
        </div>
      )}
      <video
        ref={player}
        controls
        playsInline
        preload="metadata"
        aria-label={original ? "Original video" : "Rendered video"}
        src={"/api/artifacts/" + (original ? source : output) + "/file"}
        onLoadedMetadata={({ currentTarget: video }) => {
          const { seconds, playing } = position.current;
          if (seconds > 0)
            video.currentTime = Math.min(seconds, video.duration);
          if (playing)
            void video.play().catch(() => {
              /* The browser may require a new play gesture. */
            });
        }}
        onError={() => setFailed(true)}
      />
      {failed && (
        <p role="alert">
          {original
            ? "The original is missing or cannot play in this browser."
            : "This browser cannot play the result. Try downloading the MP4."}
        </p>
      )}
    </>
  );
}
export default function VideoSwap() {
  const cache = useQueryClient();
  const [clip, setClip] = useState("");
  const [image, setImage] = useState("");
  const [voice, setVoice] = useState("");
  const [uploading, setUploading] = useState({
    video: false,
    image: false,
    audio: false,
  });
  const [key, setKey] = useState(randomId);
  const [selected, setSelected] = useState("");
  const ready = useQuery({
    queryKey: ["video-swap", "capabilities"],
    queryFn: () =>
      api<{ available: boolean; reason?: string }>("/video-swap/capabilities"),
    staleTime: 30000,
  });
  const history = useQuery({
    queryKey: historyKey,
    queryFn: () => api<Render[]>("/video-swap/runs"),
    refetchInterval: ({ state }) =>
      state.data?.some((item) => running(item.run)) ? 2000 : false,
  });
  const start = useMutation({
    mutationFn: () =>
      api<Render>("/video-swap/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_artifact_id: clip,
          image_artifact_id: image,
          voice_artifact_id: voice || null,
          client_request_id: key,
        }),
      }),
    onSuccess: async (item) => {
      setKey(randomId());
      setSelected(item.run.id);
      await cache.cancelQueries({ queryKey: historyKey });
      cache.setQueryData<Render[]>(historyKey, (old = []) =>
        [item, ...old.filter((x) => x.run.id !== item.run.id)].slice(0, 12),
      );
      void cache.invalidateQueries({ queryKey: historyKey });
    },
  });
  const stop = useMutation({
    mutationFn: (id: string) =>
      api("/runs/" + id + "/cancel", { method: "POST" }),
    onSuccess: () => cache.invalidateQueries({ queryKey: historyKey }),
  });
  const current =
    history.data?.find((row) => row.run.id === selected) ?? history.data?.[0];
  const output = current?.output_id;
  const busy = Object.values(uploading).some(Boolean) || start.isPending;
  function input(
    kind: keyof typeof uploading,
    value: string,
    set: (id: string) => void,
  ) {
    return {
      kind,
      value,
      disabled: uploading[kind] || start.isPending,
      onBusy: (busy: boolean) =>
        setUploading((old) => ({ ...old, [kind]: busy })),
      onChange: (id: string) => {
        set(id);
        setKey(randomId());
        start.reset();
      },
    };
  }
  return (
    <div className="swap-workspace">
      <PageTitle
        eyebrow="EXPERIMENTAL · LOCAL"
        title="Video Swap"
        action={<Link to="/live">Open Live →</Link>}
      >
        Replace a face in a recorded performance. Keep the movement, hair and
        surroundings. Add a voice sample to change how the speaker sounds.
      </PageTitle>
      <ErrorNotice
        error={ready.error ?? history.error ?? start.error ?? stop.error}
      />
      {ready.data && !ready.data.available && (
        <p className="panel">
          {ready.data.reason} <Link to="/live">Check Live setup →</Link>
        </p>
      )}
      <section className="media-composer panel" aria-label="Video Swap inputs">
        <div className="swap-inputs">
          <MediaInput
            {...input("video", clip, setClip)}
            label="1 · Original performance"
            hint="MP4, MOV or WebM · 96 MiB upload · up to 5 min"
            uploadLabel="Upload video"
            uploadEndpoint="/video/uploads"
          />
          <MediaInput
            {...input("image", image, setImage)}
            label="2 · New face"
            hint="One clear face · JPG or PNG · up to 20 MiB"
          />
          <MediaInput
            {...input("audio", voice, setVoice)}
            label="3 · New voice (optional)"
            hint="1+ s of clear speech · WAV, MP3 or FLAC · 20 MiB"
            uploadLabel="Upload voice sample"
            audioMode="swap-voice"
            maxAudioSeconds={Infinity}
            uploadEndpoint="/audio/transcription/uploads"
          />
        </div>
        <div className="swap-submit">
          <div>
            <p>
              Keep one face visible throughout. Only use footage, faces and
              voices you have permission to use.
            </p>
            <p className="muted">
              {voice
                ? "Voice conversion processes the whole soundtrack. Use one speaker without music or background noise."
                : "The original soundtrack stays with the video. Silent clips work too."}
            </p>
          </div>
          <Button
            disabled={!ready.data?.available || !image || !clip || busy}
            onClick={() => start.mutate()}
          >
            <ScanFace size={17} />
            {start.isPending ? "Submitting…" : "Render MP4"}
          </Button>
        </div>
      </section>
      {current ? (
        <div className="swap-results">
          <section className="panel swap-preview">
            <div className="swap-line">
              <h2>
                {current.run.parameters.voice_artifact_id
                  ? "Face and voice"
                  : "Face only"}{" "}
                · <span role="status">{progress(current.run)}</span>
              </h2>
              {running(current.run) && (
                <Button
                  disabled={
                    stop.isPending || current.run.status === "cancel_requested"
                  }
                  variant="secondary"
                  onClick={() => stop.mutate(current.run.id)}
                >
                  <Square size={14} />
                  Stop render
                </Button>
              )}
            </div>
            {output ? (
              <Comparison
                key={output}
                output={output}
                source={current.run.parameters.video_artifact_id}
              />
            ) : (
              <p className="muted">
                {running(current.run)
                  ? "Your render will continue if you leave this page."
                  : current.run.status === "succeeded"
                    ? "The file is no longer available."
                    : current.run.error_message
                        ?.trim()
                        .split("\n")
                        .at(-1)
                        ?.replace(/^ValueError: /, "")
                        .slice(0, 320) || "No video was saved."}
              </p>
            )}
            <div className="swap-line">
              <Link to={"/runs/" + current.run.id}>Run details</Link>
              {output && (
                <>
                  <Link to={"/library/" + output}>Open in Library</Link>
                  <Button variant="secondary" asChild>
                    <a
                      href={"/api/artifacts/" + output + "/file"}
                      download="video-swap.mp4"
                    >
                      <Download size={15} />
                      Download MP4
                    </a>
                  </Button>
                </>
              )}
            </div>
          </section>
          <section className="panel swap-recent">
            <h2>Recent renders</h2>
            {history.data?.map(({ run }) => (
              <button
                type="button"
                key={run.id}
                aria-pressed={run.id === current.run.id}
                onClick={() => setSelected(run.id)}
              >
                <span>
                  {run.parameters.voice_artifact_id
                    ? "Face and voice"
                    : "Face only"}{" "}
                  · {run.status}
                </span>
                <small>{new Date(run.created_at).toLocaleString()}</small>
              </button>
            ))}
          </section>
        </div>
      ) : (
        <p className="swap-empty">
          <Film size={18} />
          Completed videos appear here and in your Library.
        </p>
      )}
    </div>
  );
}
