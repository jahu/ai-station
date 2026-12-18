import VoiceVolumeControl from "../components/media/VoiceVolumeControl";
import CreativeWorkspace from "../components/creative/CreativeWorkspace";
import {
  useCreative,
  useCreativeDraft,
  creativeRun,
} from "../components/creative/creative-context";
import type { ReactNode } from "react";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { AudioLines, Settings2, Sparkles } from "lucide-react";
import { api, useHardware, type Artifact, type Run } from "../api";
import { ErrorNotice, PageTitle } from "../components/common";
import { Button } from "../components/ui/button";
import MediaInput from "../components/media/MediaInput";
import MediaResult from "../components/media/MediaResult";
import { mediaBusy, useMediaRun } from "../components/media/media-run";
import Transcription from "./Transcription";
import Music from "./Music";
import SoundEffects from "./SoundEffects";
import { GpuTargetChoiceList } from "./GpuTargetChoiceList";
import SpeechDeliveryControls from "../components/media/SpeechDeliveryControls";
import SpeechEngineFields from "../components/media/SpeechEngineFields";
import { useSpeechModels } from "../components/media/speech-models";
import {
  defaultSpeechDelivery,
  type SpeechDelivery,
  type SpeechCapabilities,
} from "../components/media/speech-delivery";

export default function Audio({
  withCreativeSessions = false,
}: {
  withCreativeSessions?: boolean;
}) {
  const [search, setSearch] = useSearchParams();
  // Remount when Library or a finished result chooses a different voice, not
  // when a generation Run is recorded in the URL.
  const current = useMediaRun(search.get("run") ?? "");
  const busy = mediaBusy(current.data);
  const effects =
    search.get("mode") === "effects" ||
    current.data?.capability === "audio.effects";
  const music =
    search.get("mode") === "music" ||
    current.data?.capability === "audio.music";
  const speech = search.get("mode") !== "transcribe" && !music && !effects;
  function wrap(capability: "music" | "speech" | "effects", child: ReactNode) {
    return withCreativeSessions ? (
      <CreativeWorkspace capability={capability}>{child}</CreativeWorkspace>
    ) : (
      child
    );
  }
  return (
    <>
      <nav className="mode-tabs audio-mode-tabs" aria-label="Audio mode">
        <button
          type="button"
          aria-label="Create speech"
          disabled={busy}
          className={speech ? "active" : ""}
          aria-pressed={speech}
          onClick={() => {
            const next = new URLSearchParams();
            if (!effects && search.get("input"))
              next.set("input", search.get("input")!);
            setSearch(next);
          }}
        >
          Speech
        </button>
        <button
          type="button"
          disabled={busy}
          className={music ? "active" : ""}
          aria-pressed={music}
          onClick={() => setSearch({ mode: "music" })}
        >
          Music
        </button>
        <button
          type="button"
          disabled={busy}
          className={search.get("mode") === "transcribe" ? "active" : ""}
          aria-pressed={search.get("mode") === "transcribe"}
          onClick={() => {
            const next = new URLSearchParams({ mode: "transcribe" });
            if (search.get("input")) next.set("input", search.get("input")!);
            setSearch(next);
          }}
        >
          Transcription
        </button>
        <button
          type="button"
          disabled={busy}
          className={effects ? "active" : ""}
          aria-pressed={effects}
          onClick={() => setSearch({ mode: "effects" })}
        >
          Sound effects
        </button>
      </nav>
      {effects ? (
        wrap("effects", <SoundEffects key={search.get("input") ?? ""} />)
      ) : music ? (
        wrap(
          "music",
          <Music
            key={`${current.data?.id ?? ""}:${current.data ? "restored" : ""}`}
            initialRun={current.data}
          />,
        )
      ) : search.get("mode") === "transcribe" ? (
        <Transcription key={search.get("input") ?? ""} />
      ) : (
        wrap(
          "speech",
          <AudioForm
            key={search.get("input") ?? ""}
            initialInput={search.get("input")}
          />,
        )
      )}
    </>
  );
}

function AudioForm({ initialInput }: { initialInput: string | null }) {
  const creative = useCreative();
  return (
    <SpeechForm
      key={creative?.formKey ?? initialInput ?? "legacy"}
      initialInput={initialInput}
    />
  );
}
function SpeechForm({ initialInput }: { initialInput: string | null }) {
  const creative = useCreative();
  const [initial] = useState(() => creative?.draft ?? {});
  const restored = (initial.formState ?? initial) as Record<string, unknown>;
  const [search, setSearch] = useSearchParams();
  const cache = useQueryClient();
  const [reference, setReference] = useState(
    String(
      restored.reference ??
        restored.reference_artifact_id ??
        initialInput ??
        "",
    ),
  );
  const [text, setText] = useState(String(restored.text ?? ""));
  const [language, setLanguage] = useState(
    restored.language === "en" ? "en" : "pl",
  );
  const [gpu, setGpu] = useState(String(restored.gpu ?? "auto"));
  const [engine, setEngine] = useState(
    search.get("engine") === "fish_s2_pro"
      ? "fish_s2_pro"
      : String(restored.engine ?? ""),
  );
  const [direction, setDirection] = useState(
    String(restored.direction ?? "natural"),
  );
  const [levelVolume, setLevelVolume] = useState(
    restored.level_volume !== false,
  );
  const [pace, setPace] = useState(String(restored.pace ?? "fast"));
  const fish = engine === "fish_s2_pro";
  const [modelId, setModelId] = useState(
    String(search.get("model") ?? restored.model_id ?? ""),
  );
  const speechModels = useSpeechModels();
  const [voiceSource, setVoiceSource] = useState<"reference" | "model">(
    restored.voice_source === "model"
      ? "model"
      : restored.voice_source === "reference"
        ? "reference"
        : fish && !reference
          ? "model"
          : "reference",
  );
  const [shapeDelivery, setShapeDelivery] = useState(!!restored.delivery);
  const [delivery, setDelivery] = useState<SpeechDelivery>(
    (restored.delivery as SpeechDelivery | undefined) ?? defaultSpeechDelivery,
  );
  const capabilities = useQuery({
    queryKey:
      modelId && !fish
        ? ["speech-capabilities", modelId]
        : ["speech-capabilities"],
    queryFn: () =>
      api<SpeechCapabilities>(
        modelId && !fish
          ? `/audio/models/${modelId}/capabilities`
          : "/audio/capabilities",
      ),
    staleTime: 30000,
    refetchInterval: (query) =>
      query.state.data?.engines?.fish_s2_pro?.readiness === "checking"
        ? 2000
        : false,
  });
  const fishReady = capabilities.data?.engines?.fish_s2_pro?.available === true;
  const modelVoice = fish && voiceSource === "model";
  const textLimit =
    fish && !modelVoice
      ? (capabilities.data?.engines?.fish_s2_pro?.max_recorded_characters ??
        1000)
      : 1000;
  const modelVoiceReady =
    capabilities.data?.engines?.fish_s2_pro?.voice_sources?.includes(
      "model",
    ) === true;
  const supportsDelivery =
    capabilities.data?.delivery?.version === "chatterbox-controls-v1";
  useCreativeDraft({
    formState: {
      reference,
      level_volume: levelVolume,
      text,
      ...(!fish && language === "en" ? { language } : {}),
      gpu,
      ...(!fish && modelId ? { model_id: modelId } : {}),
      ...(fish
        ? { engine, direction, pace, voice_source: voiceSource }
        : shapeDelivery
          ? { delivery }
          : {}),
    },
  });
  const [uploading, setUploading] = useState(false);
  const hardware = useHardware();
  const runId = search.get("run") ?? "";
  const run = useMediaRun(runId);
  const generate = useMutation({
    mutationFn: async () => {
      if (text.length > textLimit)
        throw new Error("Shorten the script to fit the selected voice.");
      if (fish && !fishReady)
        throw new Error(
          "Expressive speech is unavailable or still being verified.",
        );
      if (modelVoice && !modelVoiceReady)
        throw new Error("Update Localune or choose a voice recording.");
      if (!fish && shapeDelivery && !supportsDelivery)
        throw new Error(
          "Delivery controls are unavailable. Turn them off to use the standard voice.",
        );
      if (
        !fish &&
        language === "en" &&
        !capabilities.data?.languages?.includes("en")
      )
        throw new Error(
          "This speech engine does not support English. Choose Polish or another engine.",
        );
      const parameters = {
        level_volume: levelVolume,
        text,
        ...(!fish && language === "en" ? { language } : {}),
        gpu,
        reference_artifact_id: modelVoice ? null : reference,
        ...(!fish && modelId ? { model_id: modelId } : {}),
        ...(fish
          ? {
              engine,
              direction,
              pace,
              ...(modelVoice ? { voice_source: "model" } : {}),
            }
          : shapeDelivery
            ? { delivery }
            : {}),
      };
      if (creative)
        return creativeRun(
          await creative.generate(parameters, {
            feedback: creative.draft._creative_parent_turn_id ? text : "",
          }),
        );
      return api<Run>("/audio/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parameters),
      });
    },
    onSuccess: (result) => {
      cache.setQueryData(["run", result.id], result);
      setSearch((current) => {
        const next = new URLSearchParams(current);
        next.set("run", result.id);
        return next;
      });
    },
  });
  const busy = generate.isPending || mediaBusy(run.data);
  return (
    <>
      <PageTitle
        eyebrow="CREATE / AUDIO"
        title="Give your words a voice."
        action={
          <span className="media-runtime">
            <i />
            {fish ? "Fish S2 Pro" : "Chatterbox"} · Local
          </span>
        }
      >
        Create a voice or use a recording. Listen and refine the delivery here.
      </PageTitle>
      <div className="media-workspace">
        <form
          className="panel media-composer"
          onSubmit={(event) => {
            event.preventDefault();
            if (!busy && !uploading) generate.mutate();
          }}
        >
          <div className="media-composer-heading">
            <AudioLines size={20} />
            <h2>Create speech</h2>
            <span>01 / Voice & text</span>
          </div>
          <fieldset disabled={uploading || busy}>
            <SpeechEngineFields
              modelId={modelId}
              models={speechModels.data?.items}
              onModel={(id) => {
                setModelId(id);
                setEngine("");
                setVoiceSource("reference");
                setSearch(
                  (current) => {
                    const next = new URLSearchParams(current);
                    next.delete("model");
                    next.delete("engine");
                    return next;
                  },
                  { replace: true },
                );
              }}
              engine={engine}
              direction={direction}
              pace={pace}
              capabilities={capabilities.data}
              voiceSource={voiceSource}
              onVoiceSource={setVoiceSource}
              onEngine={(next) => {
                const selected = cache.getQueryData<Artifact>([
                  "artifact",
                  reference,
                ]);
                if (
                  next !== "fish_s2_pro" &&
                  selected &&
                  selected.mime_type !== "audio/wav"
                )
                  setReference("");
                setEngine(next);
                setModelId("");
                if (next === "fish_s2_pro")
                  setVoiceSource(
                    reference || !modelVoiceReady ? "reference" : "model",
                  );
                if (search.has("engine") || search.has("model")) {
                  setSearch(
                    (current) => {
                      const updated = new URLSearchParams(current);
                      updated.delete("engine");
                      updated.delete("model");
                      return updated;
                    },
                    { replace: true },
                  );
                }
              }}
              onDirection={setDirection}
              onPace={setPace}
            />
            <ErrorNotice error={capabilities.error ?? speechModels.error} />
            {!fish && capabilities.data?.available === false && (
              <div className="notice" role="status">
                <strong>Set up local speech to get started.</strong>
                <p>
                  Localune can download and prepare the speech model for this
                  workstation.
                </p>
                <Button asChild variant="secondary">
                  <Link to="/setup/models?capability=speech">
                    Set up speech
                  </Link>
                </Button>
              </div>
            )}
            {!modelVoice && (
              <MediaInput
                kind="audio"
                audioMode={fish ? "voice-recording" : "voice"}
                uploadEndpoint={
                  fish ? "/audio/transcription/uploads" : undefined
                }
                label="Voice reference"
                hint={
                  fish
                    ? "WAV, M4A, MP3 or phone recording · best with 5–15 sec of clear speech · up to 60 sec / 20 MB. Prepared automatically on this workstation."
                    : "WAV · 0.1–60 sec · up to 20 MB"
                }
                value={reference}
                onChange={setReference}
                disabled={uploading || busy}
                onBusy={setUploading}
              />
            )}
            {!fish && (
              <label>
                Spoken language
                <select
                  aria-label="Spoken language"
                  value={language}
                  onChange={(event) => setLanguage(event.target.value)}
                >
                  <option value="pl">Polish</option>
                  <option
                    value="en"
                    disabled={!capabilities.data?.languages?.includes("en")}
                  >
                    English
                    {capabilities.data?.languages?.includes("en")
                      ? ""
                      : " · unavailable for this engine"}
                  </option>
                </select>
              </label>
            )}
            <label className="media-text-label">
              <span>
                Text to speak{" "}
                <small>
                  {text.length} / {textLimit}
                </small>
              </span>
              <textarea
                aria-label="Text to speak"
                required
                maxLength={textLimit}
                rows={6}
                value={text}
                onChange={(event) => setText(event.target.value)}
                placeholder="Write the words you want to hear…"
              />
            </label>
            {!fish && (
              <SpeechDeliveryControls
                enabled={shapeDelivery}
                supported={supportsDelivery}
                disabled={uploading || busy}
                value={delivery}
                onEnable={setShapeDelivery}
                onChange={setDelivery}
              />
            )}
            <VoiceVolumeControl value={levelVolume} onChange={setLevelVolume} />
            <details className="media-advanced">
              <summary>
                <Settings2 size={15} />
                Advanced settings<span>GPU</span>
              </summary>
              <div>
                <span>GPU</span>
                <GpuTargetChoiceList
                  value={gpu}
                  gpus={hardware.data?.gpus ?? []}
                  disabled={uploading || busy}
                  onChange={setGpu}
                  hint={
                    fish
                      ? "Auto reserves a compatible GPU pair. A specific GPU selects the primary device; Localune allocates the second device."
                      : undefined
                  }
                />
              </div>
              <ErrorNotice error={hardware.error} />
            </details>
            <ErrorNotice error={generate.error} />
            <Button
              type="submit"
              className="media-generate"
              disabled={
                (!modelVoice && !reference) ||
                (modelVoice && !modelVoiceReady) ||
                !text.trim() ||
                uploading ||
                busy ||
                (!fish &&
                  (capabilities.data?.available === false ||
                    (!!modelId && !capabilities.data?.available))) ||
                (fish ? !fishReady : shapeDelivery && !supportsDelivery)
              }
            >
              <Sparkles size={17} />
              {busy ? "Generating speech…" : "Generate speech"}
            </Button>
            <p className="media-privacy">
              Your voice and text stay on this workstation.
            </p>
          </fieldset>
        </form>
        {!creative && (
          <MediaResult
            kind="audio"
            runId={runId}
            run={run.data}
            error={run.error}
          />
        )}
      </div>
    </>
  );
}
