import { useSpeechModels } from "../components/media/speech-models";
import AvatarModelChoice from "../components/media/AvatarModelChoice";
import type { AnalysisAgentSource } from "./AnalysisAgentDialog";
import { uploadImageFiles } from "./image-upload";
import ConversationDataControls from "./ConversationDataControls";
import ComposerAttachments from "./ComposerAttachments";
import AgentDataResult from "./AgentDataResult";
import AgentCodeResearch from "./AgentCodeResearch";
import type { ConversationDataScope } from "./useDataInputs";
import RecordingButton from "../components/media/RecordingButton";
import MusicScope from "./MusicScope";
import ConversationEffectsScope, {
  type EffectsOptions,
} from "./ConversationEffectsScope";
import PromptTranslation from "../components/media/PromptTranslation";
import { randomId } from "../lib/random-id";
import {
  FreshMediaRetry,
  PromptTranslationControl,
  type TranslationOptions,
} from "../components/media/PromptTranslation";
import type { ConversationMusicOptions as MusicScopeOptions } from "./music-scope";
import { TRANSCRIPTION_AUDIO_ACCEPT } from "../recording-formats";
import { TranscriptResult } from "./Transcription";
import GithubSnapshotResult, {
  type GithubSnapshot,
} from "./GithubSnapshotResult";
import MediaJobResult from "../components/media/MediaJobResult";
import GenerationProgress from "../components/media/GenerationProgress";
import type { MediaJob } from "../components/media/media-job";
import { useId, useRef, useState, type KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ImagePlus, Mic, X, ArrowLeft, ArrowRight } from "lucide-react";
import LibraryPicker from "../components/media/LibraryPicker";
import { Button } from "../components/ui/button";
import { api, type Artifact, type Hardware, type Run } from "../api";
import { Badge, ErrorNotice } from "../components/common";
import CodingReview from "./CodingReview";
import GithubPublication from "./GithubPublication";
import { useListKeyboard } from "./useListKeyboard";
import { FileChoiceList } from "./FileChoiceList";
import { ConsentChoiceList } from "./ConsentChoiceList";
import { PublicationChoiceList } from "./PublicationChoiceList";
import { ReviewChoiceList } from "./ReviewChoiceList";
import { ExploreChoiceList } from "./ExploreChoiceList";
import { RepairChoiceList } from "./RepairChoiceList";
import { parseFilePaths } from "./filePaths";
import { GpuChoiceList } from "./GpuChoiceList";
import { ActionChoiceList } from "./ActionChoiceList";
import { ArtifactLineage } from "./ArtifactLineage";
import LibraryActions from "./LibraryActions";
import { ProjectChoiceList } from "./ProjectChoiceList";
import { CodingModelChoiceList } from "./CodingModelChoiceList";
import { NewProjectBuild } from "./NewProjectBuild";
import { AssistantAgentDraft } from "./AssistantAgentDraft";
import ControllerResults from "./ControllerResults";
import ConversationVideoScope, {
  type ConversationVideoSettings,
} from "./ConversationVideoScope";
import "./ControllerActivity.css";
import { newProjectScope, type NewProjectScope } from "./new-project-scope";
import { GgufChoiceList } from "./GgufChoiceList";
import { RuntimeChoiceList } from "./RuntimeChoiceList";
import {
  CommitChoiceList,
  ProposalChoiceList,
} from "./AssistantGitChoiceLists";

export type CodingScope = {
  project_id: string;
  expected_updated_at: string;
  files: string[];
  external_ai: boolean;
  executor?: "cursor" | "codex";
  explore?: boolean;
  max_repair_attempts?: number;
  model?: string;
};
export type CommitScope = {
  source_run_id: string;
  message: string;
  reviewed: true;
};
export type PublishScope = {
  source_run_id: string;
  approved: true;
  repository: string;
  commit: string;
  base: string;
  expected_updated_at: string;
  title: string;
  body: string;
};
export type LoadScope = {
  model_file_id: string;
  gpus: number[];
  context_size: number;
  cache_type?: "f16" | "q8_0";
};
export type StopScope = { instance_id: string };
export type GithubScope = { connector_id: string; expected_updated_at: string };
export type AssistantOptions = {
  media_translation?: TranslationOptions;
  data?: ConversationDataScope | null;
  music?: MusicScopeOptions | null;
  effects?: EffectsOptions | null;
  github?: GithubScope | null;
  action: string;
  image_artifact_ids: string[];
  audio_artifact_id?: string | null;
  source_podcast_id?: string | null;
  source_video_id?: string | null;
  coding: CodingScope | null;
  new_project?: NewProjectScope | null;
  commit: CommitScope | null;
  publish: PublishScope | null;
  load: LoadScope | null;
  stop: StopScope | null;
  upscale_result?: boolean;
  speech_text?: string | null;
  speech_model_id?: string | null;
  avatar_model_id?: string | null;
  media?: ConversationVideoSettings | null;
};
type Project = { id: string; name: string; updated_at: string };
type TaskStep = {
  superseded?: boolean;
  media_controls?: boolean;
  id: string;
  capability: string;
  status: string;
  summary: string;
  error_message: string;
  location: string;
};
export type ActionResult = {
  podcast_progress?: {
    stage: "extract" | "transcribe" | "rewrite" | "narrate";
    done?: number;
    total?: number;
  };
  studio_material_id?: string | null;
  studio_revision_id?: string | null;
  controller_steps?: {
    index: number;
    tool: string;
    reason: string;
    status: string;
    run_id: string;
    result: ActionResult;
    sources: import("./ChatWebSearch").WebSource[];
    search?: {
      query: string;
      pages_read?: number;
      partial: boolean;
      unavailable?: "refresh" | "provider" | null;
    };
    agent_draft?: { agent_id: string; source_message_id: string };
  }[];
  sound_edits?: { session_id: string; run_id: string }[];
  sound_runs?: Run[];
  media_runs?: Run[];
  media_retry_errors?: string[];
  data_runs?: Run[];
  data_model?: string | null;
  github_snapshots?: GithubSnapshot[];
  transcriptions?: Run[];
  media_job?: MediaJob;
  steps?: TaskStep[];
  artifacts?: Artifact[];
  coding_runs?: Run[];
  task_status?: string;
  created_projects?: {
    id: string;
    name: string;
    updated_at: string;
    coding_task_id?: string;
  }[];
};
const IMAGE_STEPS = new Set([
  "image.generate",
  "image.edit",
  "image.recompose",
  "image.upscale",
]);
const RETRYABLE = new Set(["failed", "canceled", "interrupted"]);

function imageRetryable(step: TaskStep, steps: TaskStep[]) {
  if (step.superseded || step.media_controls) return false;
  if (!IMAGE_STEPS.has(step.capability) || !RETRYABLE.has(step.status))
    return false;
  const index = steps.findIndex((row) => row.id === step.id);
  return !steps.slice(index + 1).some((row) => IMAGE_STEPS.has(row.capability));
}

function ImageStepRetry({
  step,
  busy,
  onQueued,
}: {
  step: TaskStep;
  busy?: boolean;
  onQueued?: (result: Run) => void;
}) {
  const cache = useQueryClient();
  const [requestId] = useState(randomId);
  const retry = useMutation({
    mutationFn: () =>
      api<Run>(
        IMAGE_STEPS.has(step.capability)
          ? `/images/runs/${step.id}/retry`
          : `/generation/media/${step.id}/retry`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            translation: "reuse",
            client_request_id: requestId,
          }),
        },
      ),
    onSuccess: (next) => {
      cache.setQueryData(["run", next.id], next);
      void cache.invalidateQueries({ queryKey: ["conversation"] });
      void cache.invalidateQueries({ queryKey: ["runs"] });
      onQueued?.(next);
    },
  });
  return (
    <div className="assistant-step-retry">
      <p className="muted">
        A retry creates a new run with the same parameters and source images.
        Inspect logs and any partial output before repeating an interrupted run.
        The conversation stays here.
      </p>
      <ErrorNotice error={retry.error} />
      <Button
        type="button"
        variant="secondary"
        disabled={busy || retry.isPending}
        aria-label={`Retry as a new run ${step.id.slice(0, 8)}`}
        onClick={() => retry.mutate()}
      >
        {retry.isPending ? "Retrying…" : "Retry as a new run"}
      </Button>
    </div>
  );
}

function ConversationMediaPreparation({
  run,
  busy,
  onQueued,
}: {
  run: Run;
  busy?: boolean;
  onQueued?: (run: Run) => void;
}) {
  const cache = useQueryClient();
  const receipt = run.metadata?.prompt_translation as
    { status?: string } | undefined;
  if (run.metadata?.fresh_media_retry)
    return receipt ? (
      <PromptTranslation run={run} />
    ) : (
      <FreshMediaRetry run={run} />
    );
  if (!receipt && !RETRYABLE.has(run.status)) return null;
  return (
    <div
      className="conversation-media-preparation"
      aria-label="Media preparation"
    >
      {receipt && (
        <PromptTranslation
          run={run}
          onRetried={(next) => {
            cache.setQueryData(["run", next.id], next);
            void cache.invalidateQueries({ queryKey: ["conversation"] });
            onQueued?.(next);
          }}
        />
      )}
      {RETRYABLE.has(run.status) &&
        (!receipt || ["ready", "original"].includes(receipt.status ?? "")) && (
          <ImageStepRetry
            step={{
              id: run.id,
              capability: run.capability,
              status: run.status,
              summary: run.summary,
              error_message: run.error_message,
              location: "local",
            }}
            busy={busy}
            onQueued={onQueued}
          />
        )}
    </div>
  );
}

function TaskSteps({
  steps,
  busy,
  onQueued,
}: {
  steps: TaskStep[];
  busy?: boolean;
  onQueued?: (run: Run) => void;
}) {
  return (
    <>
      {steps.map((step) => (
        <div className="content-panel" key={step.id}>
          <Link to={`/runs/${step.id}`}>{step.capability}</Link>{" "}
          <Badge status={step.status} />{" "}
          {step.superseded && <span className="chip">Earlier attempt</span>}
          <span className="chip">{step.location.toUpperCase()}</span>
          {step.error_message && <p className="notice">{step.error_message}</p>}
          {imageRetryable(step, steps) && (
            <ImageStepRetry step={step} busy={busy} onQueued={onQueued} />
          )}
        </div>
      ))}
    </>
  );
}

function InspectedImageSources({ artifact }: { artifact: Artifact }) {
  const [open, setOpen] = useState(false);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Image sources</summary>
      {open && <ArtifactLineage artifactId={artifact.id} />}
    </details>
  );
}

function SoundEdits({ edits }: { edits?: ActionResult["sound_edits"] }) {
  return edits?.length ? (
    <div className="row" aria-label="Film sound edits">
      {edits.map((edit) => (
        <Link
          className="button secondary"
          key={edit.session_id}
          to={`/video?mode=edit&session=${edit.session_id}`}
        >
          Edit sound mix
        </Link>
      ))}
    </div>
  ) : null;
}

function FilmSoundResult({
  result,
  movie = true,
}: {
  result: ActionResult;
  movie?: boolean;
}) {
  const film = result.artifacts?.find((a) => a.type === "video");
  const stem = result.artifacts?.filter((a) => a.type === "audio").at(-1);
  const current = result.sound_runs?.at(-1);
  const failure = ["failed", "interrupted", "canceled"].includes(
    result.task_status ?? "",
  )
    ? result.steps?.filter((step) => step.error_message).at(-1)
    : undefined;
  return (
    <section className="assistant-results" aria-label="Film sound result">
      {movie && (
        <div className="row">
          <strong>Film sound</strong>
          {result.task_status && <Badge status={result.task_status} />}
        </div>
      )}
      {current && (
        <>
          <GenerationProgress
            status={current.status}
            progress={current.generation_progress}
            label="Sound effects"
          />
          <PromptTranslation run={current} />
        </>
      )}
      {failure?.error_message && (
        <p role="alert" className="notice">
          {failure.error_message}
        </p>
      )}
      {movie && film && (
        <video
          controls
          preload="metadata"
          aria-label="Film with sound"
          src={`/api/artifacts/${film.id}/file`}
          style={{ width: "100%", maxHeight: "65vh" }}
        />
      )}
      {stem && (
        <div>
          <p className="muted">Separate sound effects track</p>
          <audio
            controls
            preload="none"
            aria-label="Generated sound effects"
            src={`/api/artifacts/${stem.id}/file`}
            style={{ width: "100%" }}
          />
        </div>
      )}
      <div className="row">
        {movie && film && (
          <Link to={`/library/${film.id}`}>Open film in Library</Link>
        )}
        {stem && (
          <a href={`/api/artifacts/${stem.id}/file`} download>
            Download effects WAV
          </a>
        )}
      </div>
      <SoundEdits edits={result.sound_edits} />
      {movie && (
        <details>
          <summary>Execution details</summary>
          <TaskSteps steps={result.steps ?? []} />
        </details>
      )}
    </section>
  );
}

export function AssistantResults({
  result,
  executionNote,
  inputs,
  busy,
  onUse,
  onQueued,
  onProject,
  onData,
  onRepeatAnalysis,
  conversationContext,
  active = true,
}: {
  result: ActionResult;
  conversationContext?: { conversationId: string; settingsVersion: number };
  active?: boolean;
  onRepeatAnalysis?: (source: AnalysisAgentSource) => void;
  executionNote?: string;
  onData?: (scope: ConversationDataScope) => void;
  inputs?: AssistantOptions;
  busy?: boolean;
  onUse?: (artifact: Artifact) => void;
  onQueued?: (result: Run) => void;
  onProject?: (project: {
    id: string;
    name: string;
    updated_at: string;
  }) => void;
}) {
  if (result.controller_steps) {
    const steps = result.controller_steps.filter(
      (step) => step.tool !== "chat.reply",
    );
    if (!steps.length) return null;
    return (
      <ControllerResults
        result={{ ...result, controller_steps: steps }}
        inputs={inputs}
        busy={busy}
        onUse={onUse}
        active={active}
        drafts={steps.map((step) =>
          step.agent_draft ? (
            <AssistantAgentDraft
              key={step.run_id}
              agentId={step.agent_draft.agent_id}
              compact
              tabIndex={active ? 0 : -1}
              conversationContext={
                conversationContext
                  ? {
                      ...conversationContext,
                      sourceMessageId: step.agent_draft.source_message_id,
                      busy: !!busy,
                    }
                  : undefined
              }
            />
          ) : null,
        )}
      >
        {(deliveredIds) => (
          <ol>
            {steps.map((step) => (
              <li key={step.run_id}>
                <div className="controller-step-heading">
                  <span className="controller-step-number">{step.index}</span>
                  <strong>
                    {{
                      "podcast.adapt": "Create podcast",
                      "web.search": "Search the web",
                      "web.image_search": "Find images online",
                      "web.image_import": "Save image references",
                      "image.edit": "Image · Edit",
                      "image.recompose": "Image · Edit",
                    }[step.tool] ??
                      step.tool
                        .split(".")
                        .map(
                          (part) =>
                            part.charAt(0).toUpperCase() + part.slice(1),
                        )
                        .join(" · ")}
                  </strong>
                  <Badge status={step.status} />
                  <Link to={`/runs/${step.run_id}`} tabIndex={active ? 0 : -1}>
                    Inspect
                  </Link>
                </div>
                <p className="controller-step-reason">{step.reason}</p>
                {step.search && (
                  <div className="search-trace">
                    <span>
                      Query <b>{step.search.query}</b>
                    </span>
                    {step.status === "succeeded" && (
                      <span>
                        {step.sources.length} matching{" "}
                        {step.sources.length === 1 ? "source" : "sources"} ·{" "}
                        {step.search.pages_read ?? 0} pages read
                      </span>
                    )}
                    {step.search.partial && (
                      <span>Some engines returned incomplete results.</span>
                    )}
                  </div>
                )}
                {step.result.studio_material_id && (
                  <Link
                    to={`/studio/materials/${step.result.studio_material_id}${step.result.studio_revision_id ? `?revision=${encodeURIComponent(step.result.studio_revision_id)}` : ""}`}
                    tabIndex={active ? 0 : -1}
                  >
                    Open in Studio
                  </Link>
                )}
                {step.sources.length > 0 && (
                  <ul className="controller-step-sources">
                    {step.sources.map((source) => (
                      <li key={source.url}>
                        <a
                          href={source.url}
                          target="_blank"
                          rel="noreferrer"
                          tabIndex={active ? 0 : -1}
                        >
                          {source.title}
                        </a>
                      </li>
                    ))}
                  </ul>
                )}
                <AssistantResults
                  result={{
                    ...step.result,
                    artifacts: step.result.artifacts?.filter(
                      (artifact) => !deliveredIds.has(artifact.id),
                    ),
                  }}
                  inputs={inputs}
                  busy={busy}
                  onUse={onUse}
                  onQueued={onQueued}
                  onProject={onProject}
                  onData={onData}
                  onRepeatAnalysis={onRepeatAnalysis}
                  active={active}
                />
              </li>
            ))}
          </ol>
        )}
      </ControllerResults>
    );
  }
  const hasFilmSound = result.steps?.some((step) =>
    ["audio.effects", "audio.effects.prepare"].includes(step.capability),
  );
  if (result.media_job)
    return (
      <div className="assistant-results">
        <MediaJobResult id={result.media_job.task_id} job={result.media_job} />
        {hasFilmSound && <FilmSoundResult result={result} movie={false} />}
      </div>
    );
  if (hasFilmSound) return <FilmSoundResult result={result} />;
  if (!result.steps) return null;
  const dataRoot = result.data_runs?.find(
    (run) => run.executor_type === "orchestrator",
  );
  const dataScope = dataRoot?.parameters.data as
    ConversationDataScope | undefined;
  const completedData = result.data_runs?.find(
    (run) => run.status === "succeeded" && run.metadata?.data_result,
  )?.metadata?.data_result as
    | {
        input_artifact_ids?: string[];
        created_input_artifact_ids?: string[];
        result_input_artifact_ids?: string[];
      }
    | undefined;
  const hasDataResult = result.data_runs?.some(
    (run) => run.status === "succeeded" && run.metadata?.data_result,
  );
  return (
    <div className="assistant-results">
      <SoundEdits edits={result.sound_edits} />
      <div className="row">
        <strong>Task</strong>
        {result.task_status && <Badge status={result.task_status} />}
      </div>
      {result.media_retry_errors?.map((error, index) => (
        <p role="alert" className="notice" key={index}>
          {error}
        </p>
      ))}
      {result.media_runs?.map((run) => (
        <ConversationMediaPreparation
          key={run.id}
          run={run}
          busy={busy}
          onQueued={onQueued}
        />
      ))}
      {result.data_runs?.length ? (
        <>
          <AgentCodeResearch
            runs={result.data_runs}
            taskId={dataRoot?.task_id ?? ""}
          />
          <AgentDataResult
            runs={result.data_runs}
            taskStatus={result.task_status}
            taskSteps={result.steps}
          />
          {onRepeatAnalysis &&
            hasDataResult &&
            dataRoot?.status === "succeeded" &&
            result.task_status === "succeeded" &&
            typeof dataRoot.parameters.content === "string" && (
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() =>
                  onRepeatAnalysis({
                    id: dataRoot.id,
                    goal: String(dataRoot.parameters.content),
                    liveSources: !!dataScope?.research,
                  })
                }
              >
                Create an agent from this analysis
              </Button>
            )}
          {onData &&
          hasDataResult &&
          dataScope &&
          (completedData?.created_input_artifact_ids?.length ||
            completedData?.input_artifact_ids?.length ||
            dataScope.input_artifact_ids?.length) ? (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() =>
                onData({
                  ...dataScope,
                  ...(dataScope.operation === "create"
                    ? { operation: undefined }
                    : {}),
                  ...(dataScope.research ? { research: undefined } : {}),
                  input_artifact_ids: [
                    ...(completedData?.created_input_artifact_ids ??
                      completedData?.input_artifact_ids ??
                      dataScope.input_artifact_ids),
                  ],
                })
              }
            >
              {dataScope.operation === "create"
                ? "Use the created file"
                : dataScope.research
                  ? "Ask about these captured data"
                  : "Ask another question about these files"}
            </Button>
          ) : null}
          {onData &&
            result.task_status === "succeeded" &&
            dataScope?.operation !== "create" &&
            !!completedData?.result_input_artifact_ids?.length && (
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() =>
                  onData({
                    input_artifact_ids: [
                      ...completedData.result_input_artifact_ids!,
                    ],
                    max_repairs: dataScope?.max_repairs ?? 1,
                    model: dataScope?.model ?? "auto",
                    maximum_runtime: dataScope?.maximum_runtime ?? 600,
                  })
                }
              >
                Use result file
              </Button>
            )}
          {onData && hasDataResult && dataScope?.research && (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() =>
                onData({
                  ...dataScope,
                  input_artifact_ids: [...dataScope.input_artifact_ids],
                })
              }
            >
              Refresh public sources
            </Button>
          )}
          <p className="muted">
            LOCAL · {result.data_model || "Automatic local model"} ·{" "}
            {dataScope?.operation === "create"
              ? "Created from instructions"
              : "Originals unchanged"}
          </p>
        </>
      ) : null}
      {result.data_runs?.length ||
      ((!!result.media_runs?.length ||
        result.steps.some((step) => step.capability === "chat.vision")) &&
        result.steps.every(
          (step) => step.superseded || step.status === "succeeded",
        )) ? (
        <details>
          <summary>Execution details</summary>
          {executionNote && <p className="muted">{executionNote}</p>}
          <TaskSteps steps={result.steps} busy={busy} onQueued={onQueued} />
        </details>
      ) : (
        <TaskSteps steps={result.steps} busy={busy} onQueued={onQueued} />
      )}
      {result.transcriptions?.map((run) => (
        <TranscriptResult key={run.id} run={run} />
      ))}
      {result.github_snapshots?.map((snapshot) => (
        <GithubSnapshotResult key={snapshot.run_id} value={snapshot} />
      ))}
      {result.created_projects?.map((project) => (
        <section
          className="content-panel"
          key={`project-${project.id}`}
          aria-label={`Created project ${project.name}`}
        >
          <strong>{project.name}</strong>
          <p className="muted">
            Your Git repository and Python environment are ready.
          </p>
          <div className="row">
            <Link className="text-link" to={`/projects/${project.id}`}>
              Open project
            </Link>
            <Link
              className="text-link"
              to={
                project.coding_task_id
                  ? `/coding/${project.coding_task_id}`
                  : `/coding?project=${project.id}`
              }
            >
              Open Coding workspace
            </Link>
            {onProject && (
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() => onProject(project)}
              >
                Continue here with Local AI
              </Button>
            )}
          </div>
        </section>
      ))}
      {result.coding_runs?.map((run) => (
        <div key={`coding-${run.id}`}>
          {run.project_id ? (
            <>
              <Link
                className="text-link"
                to={`/projects/${run.project_id}`}
                aria-label={`Inspect project ${run.project_id}`}
              >
                Inspect project
              </Link>
              {" · "}
              <Link
                className="text-link"
                to={`/runs?project_id=${run.project_id}`}
                aria-label={`View tagged Runs ${run.project_id}`}
              >
                View tagged Runs
              </Link>
            </>
          ) : null}
          <CodingReview run={run} onQueued={onQueued} />
          <GithubPublication run={run} onQueued={onQueued} />
        </div>
      ))}
      <div className="assistant-images">
        {result.artifacts
          ?.filter(
            (artifact) =>
              !result.data_runs?.length &&
              artifact.metadata?.song_preparation !== true &&
              !result.transcriptions?.some(
                (run) => run.id === artifact.run_id,
              ) &&
              !result.github_snapshots?.some(
                (snapshot) => snapshot.artifact_id === artifact.id,
              ),
          )
          .map((artifact) => (
            <div key={artifact.id}>
              {artifact.type === "image" &&
                artifact.metadata?.reference_only === true && (
                  <p className="muted">Reference image · saved to Library</p>
                )}
              {artifact.type === "image" && (
                <a
                  href={`/api/artifacts/${artifact.id}/file`}
                  target="_blank"
                  rel="noreferrer"
                >
                  <img
                    src={`/api/artifacts/${artifact.id}/file`}
                    alt={
                      artifact.metadata?.reference_only === true
                        ? "Imported image reference"
                        : artifact.original_filename || "Generated image"
                    }
                  />
                </a>
              )}
              {artifact.type === "video" && (
                <video
                  controls
                  preload="metadata"
                  src={`/api/artifacts/${artifact.id}/file`}
                  aria-label={
                    result.studio_material_id
                      ? "Generated Studio film"
                      : "Generated avatar video"
                  }
                  style={{ maxWidth: "100%" }}
                />
              )}
              {artifact.type === "audio" && (
                <audio
                  controls
                  preload="metadata"
                  src={`/api/artifacts/${artifact.id}/file`}
                  aria-label={
                    artifact.metadata?.capability === "audio.music"
                      ? "Generated music"
                      : "Generated speech"
                  }
                />
              )}
              {artifact.type === "audio" &&
                artifact.metadata?.capability === "audio.music" &&
                typeof artifact.metadata.lyrics === "string" &&
                artifact.metadata.lyrics.trim() && (
                  <section
                    className="media-spoken-text"
                    aria-label={`Song lyrics ${artifact.id}`}
                  >
                    <h3>Song lyrics</h3>
                    <p>{artifact.metadata.lyrics}</p>
                  </section>
                )}
              <Link to={`/library/${artifact.id}`}>
                {artifact.title || artifact.original_filename || artifact.type}
              </Link>
              <LibraryActions artifact={artifact} />
              {onUse &&
                (artifact.type === "image" ||
                  (artifact.type === "audio" &&
                    artifact.metadata?.capability !== "audio.music" &&
                    artifact.mime_type === "audio/wav")) && (
                  <Button
                    type="button"
                    variant="secondary"
                    className="assistant-reuse-result"
                    disabled={
                      busy ||
                      inputs?.image_artifact_ids.includes(artifact.id) ||
                      inputs?.audio_artifact_id === artifact.id ||
                      (artifact.type === "image" &&
                        (inputs?.image_artifact_ids.length ?? 0) >=
                          (inputs?.action === "image.describe" ? 4 : 8))
                    }
                    onClick={() => onUse(artifact)}
                  >
                    {inputs?.image_artifact_ids.includes(artifact.id) ||
                    inputs?.audio_artifact_id === artifact.id
                      ? "Added to next message"
                      : artifact.type === "image"
                        ? "Use as image reference"
                        : "Use as voice reference"}
                  </Button>
                )}
              {artifact.type === "image" && (
                <div className="media-result-reuse">
                  {(
                    [
                      ["img2img", "Edit"],
                      ["upscale", "Upscale"],
                    ] as const
                  ).map(([mode, label]) => (
                    <Button key={mode} asChild variant="secondary">
                      <Link
                        to={`/images?mode=${mode}&input=${artifact.id}${
                          artifact.run_id ? `&run=${artifact.run_id}` : ""
                        }`}
                        aria-label={`${label} ${artifact.id.slice(0, 8)}`}
                      >
                        {label}
                      </Link>
                    </Button>
                  ))}
                  <Button asChild variant="secondary">
                    <Link
                      to={`/avatars?image=${artifact.id}`}
                      aria-label={`Use as portrait ${artifact.id.slice(0, 8)}`}
                    >
                      Use as portrait
                    </Link>
                  </Button>
                </div>
              )}
              {artifact.type === "audio" &&
                artifact.metadata?.capability !== "audio.music" &&
                artifact.mime_type === "audio/wav" && (
                  <div className="media-result-reuse">
                    <Button asChild variant="secondary">
                      <Link
                        to={`/audio?input=${artifact.id}${
                          artifact.run_id ? `&run=${artifact.run_id}` : ""
                        }`}
                        aria-label={`Use in Audio ${artifact.id.slice(0, 8)}`}
                      >
                        Use in Audio
                      </Link>
                    </Button>
                    <Button asChild variant="secondary">
                      <Link
                        to={`/avatars?audio=${artifact.id}`}
                        aria-label={`Use as speech ${artifact.id.slice(0, 8)}`}
                      >
                        Use as speech
                      </Link>
                    </Button>
                  </div>
                )}
              {artifact.metadata?.operation === "image.describe" ? (
                <InspectedImageSources artifact={artifact} />
              ) : (
                <ArtifactLineage artifactId={artifact.id} />
              )}
            </div>
          ))}
      </div>
    </div>
  );
}

function proposalReady(run: Run) {
  const review = run.metadata?.coding_review as
    { files?: unknown[] } | undefined;
  return (
    ["cursor_proposal", "codex_proposal", "local_proposal"].includes(
      run.executor_type,
    ) &&
    run.status === "succeeded" &&
    !run.metadata?.repair_run_id &&
    !run.metadata?.continuation_run_id &&
    !run.metadata?.commit_run_id &&
    !!review?.files?.length
  );
}

function commitReady(run: Run) {
  return (
    run.executor_type === "reviewed_commit" &&
    run.status === "succeeded" &&
    !!run.metadata?.git_commit &&
    !run.metadata?.publication_run_id
  );
}

function ImageReferenceStrip({
  ids,
  busy,
  onChange,
}: {
  ids: string[];
  busy: boolean;
  onChange: (ids: string[]) => void;
}) {
  const labelId = useId();
  const { listRef, index, onKeyDown, itemProps } = useListKeyboard(
    ids,
    (id) => id,
  );
  const handleKey = (event: KeyboardEvent<HTMLDivElement>) => {
    onKeyDown(event);
    if (event.key === "Enter") event.preventDefault();
  };
  if (!ids.length) return null;
  return (
    <>
      <p id={labelId} className="sr-only">
        Image references. Use arrow keys to move between images. Remove and
        reorder act on the selected image.
      </p>
      <div
        ref={listRef}
        className="assistant-reference-strip"
        aria-labelledby={labelId}
        onKeyDown={handleKey}
      >
        {ids.map((id, i) => {
          const current = i === index;
          const shortId = id.slice(0, 8);
          return (
            <div
              className="assistant-reference"
              key={id}
              aria-label={`Image reference ${i + 1} ${shortId}`}
              {...itemProps(i, id)}
            >
              <span className="assistant-reference-number">{i + 1}</span>
              <img
                src={`/api/artifacts/${id}/file`}
                alt={`Reference ${i + 1}`}
              />
              <button
                className="assistant-reference-remove"
                aria-label={`Remove reference ${i + 1} ${shortId}`}
                type="button"
                tabIndex={current ? 0 : -1}
                onClick={() => onChange(ids.filter((_, other) => other !== i))}
              >
                <X size={14} />
              </button>
              <div className="assistant-reference-order">
                <button
                  type="button"
                  aria-label={`Move reference ${i + 1} ${shortId} earlier`}
                  tabIndex={current ? 0 : -1}
                  disabled={busy || i === 0}
                  onClick={() => {
                    const next = [...ids];
                    [next[i - 1], next[i]] = [next[i], next[i - 1]];
                    onChange(next);
                  }}
                >
                  <ArrowLeft size={13} />
                </button>
                <span>Reference {i + 1}</span>
                <button
                  type="button"
                  aria-label={`Move reference ${i + 1} ${shortId} later`}
                  tabIndex={current ? 0 : -1}
                  disabled={busy || i === ids.length - 1}
                  onClick={() => {
                    const next = [...ids];
                    [next[i + 1], next[i]] = [next[i], next[i + 1]];
                    onChange(next);
                  }}
                >
                  <ArrowRight size={13} />
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}

export default function AssistantActions({
  value,
  onChange: applyChange,
  busy,
  onUploading,
  sources = [],
  allowWork = true,
  description,
}: {
  value: AssistantOptions;
  onChange: (value: AssistantOptions) => void;
  busy: boolean;
  onUploading: (uploading: boolean) => void;
  sources?: Run[];
  allowWork?: boolean;
  description?: string;
}) {
  function onChange(next: AssistantOptions) {
    if (
      next.action !== "auto" &&
      (next.source_video_id || next.source_podcast_id)
    ) {
      next = { ...next };
      delete next.source_video_id;
      delete next.source_podcast_id;
    }
    if (
      next.avatar_model_id &&
      (next.action !== "avatar.animate" ||
        !next.audio_artifact_id ||
        next.image_artifact_ids.length !== 1)
    ) {
      next = { ...next };
      delete next.avatar_model_id;
    }
    if (
      next.speech_model_id &&
      (next.action !== "audio.speech" ||
        !next.audio_artifact_id ||
        next.image_artifact_ids.length)
    ) {
      const normalized = { ...next };
      delete normalized.speech_model_id;
      applyChange(normalized);
    } else applyChange(next);
  }
  const speechModels = useSpeechModels(
    value.action === "audio.speech" && !!value.audio_artifact_id,
  );
  const [mediaLanguageOpen, setMediaLanguageOpen] = useState(false);
  const [videoFps, setVideoFps] = useState(24);
  const repositories = useQuery({
    queryKey: ["connectors"],
    queryFn: () =>
      api<
        {
          id: string;
          name: string;
          kind: string;
          enabled: boolean;
          repository: string;
          updated_at: string;
        }[]
      >("/connectors"),
    enabled: value.action === "github.inspect",
  });
  const podcastInput = useRef<HTMLInputElement>(null);
  const selectedPodcast = useQuery({
    queryKey: ["artifact", value.source_podcast_id],
    queryFn: () => api<Artifact>(`/artifacts/${value.source_podcast_id}`),
    enabled: !!value.source_podcast_id,
  });
  const videoInput = useRef<HTMLInputElement>(null);
  const selectedVideo = useQuery({
    queryKey: ["artifact", value.source_video_id],
    queryFn: () => api<Artifact>(`/artifacts/${value.source_video_id}`),
    enabled: !!value.source_video_id,
  });
  const selectedAudio = useQuery({
    queryKey: ["artifact", value.audio_artifact_id],
    queryFn: () => api<Artifact>(`/artifacts/${value.audio_artifact_id}`),
    enabled: !!value.audio_artifact_id,
  });
  const cache = useQueryClient();
  const [error, setError] = useState<Error | null>(null);
  const recordingInput =
    ["audio.transcribe", "audio.analyze"].includes(value.action) ||
    (value.action === "auto" && !value.image_artifact_ids.length);
  const imageInput = useRef<HTMLInputElement>(null);
  const voiceInput = useRef<HTMLInputElement>(null);
  const [projectId, setProjectId] = useState(value.coding?.project_id ?? "");
  const [files, setFiles] = useState(value.coding?.files.join("\n") ?? "");
  const [explore, setExplore] = useState(value.coding?.explore ?? true);
  const [repairAttempts, setRepairAttempts] = useState(
    value.coding?.max_repair_attempts ?? 0,
  );
  const [codingModel, setCodingModel] = useState(value.coding?.model ?? "");
  const [localCodingAuto, setLocalCodingAuto] = useState(
    !value.coding || value.coding.model === "auto",
  );
  const [external, setExternal] = useState(false);
  const [commitMessage, setCommitMessage] = useState("Apply reviewed changes");
  const [reviewed, setReviewed] = useState(false);
  const [publishTitle, setPublishTitle] = useState("Review Localune changes");
  const [publishBody, setPublishBody] = useState("");
  const [publishApproved, setPublishApproved] = useState(false);
  const [publishSourceId, setPublishSourceId] = useState("");
  const [commitSourceId, setCommitSourceId] = useState("");
  const codingTask = ["coding.local", "coding.cursor", "coding.codex"].includes(
    value.action,
  );
  const externalCoding =
    value.action === "coding.cursor" || value.action === "coding.codex";
  const codingProvider = value.action === "coding.codex" ? "codex" : "cursor";
  const proposals = sources.filter(proposalReady);
  const commits = sources.filter(commitReady);
  const projects = useQuery({
    queryKey: ["coding-projects"],
    queryFn: () => api<Project[]>("/projects?limit=500"),
    enabled: codingTask,
  });
  const codingCatalog = useQuery({
    queryKey: ["coding-models", codingProvider],
    queryFn: () =>
      api<{ models: { id: string; name: string }[]; notice: string }>(
        `/coding/models/${codingProvider}`,
      ),
    enabled: externalCoding,
    staleTime: 120000,
  });
  const publishSource = commits.find((run) => run.id === publishSourceId);
  const preview = useQuery({
    queryKey: ["publication-preview", publishSource?.id],
    queryFn: () =>
      api<{
        repository: string;
        commit: string;
        base: string;
        expected_updated_at: string;
        blocked_reason: string | null;
        github_cli_available: boolean;
      }>(`/coding/runs/${publishSource!.id}/publication`),
    enabled: value.action === "coding.publish" && !!publishSource,
    retry: false,
  });
  const hardware = useQuery({
    queryKey: ["hardware"],
    queryFn: () => api<Hardware>("/system/hardware"),
    enabled: value.action === "runtime.load",
  });
  const [loadGpus, setLoadGpus] = useState<number[] | null>(null);
  const [loadContext, setLoadContext] = useState(4096);
  const catalog = useQuery({
    queryKey: ["llama-models"],
    queryFn: () =>
      api<{
        models: { id: string; name: string }[];
        instances: {
          id: string;
          name: string;
          status: string;
          ownership: string;
        }[];
      }>("/llama"),
    enabled: value.action.startsWith("runtime."),
  });
  const selectedLoadGpus =
    loadGpus ?? (hardware.data?.gpus ?? []).map((gpu) => Number(gpu.index));
  const ownedInstances =
    catalog.data?.instances.filter(
      (instance) =>
        instance.ownership === "managed" &&
        !["stopped", "failed"].includes(instance.status),
    ) ?? [];
  function setLoad(modelId: string, gpus: number[], context: number) {
    onChange({
      action: "runtime.load",
      image_artifact_ids: [],
      audio_artifact_id: null,
      coding: null,
      commit: null,
      publish: null,
      stop: null,
      load: modelId
        ? { model_file_id: modelId, gpus, context_size: context }
        : null,
    });
  }
  function setStop(instanceId: string) {
    onChange({
      action: "runtime.stop",
      image_artifact_ids: [],
      audio_artifact_id: null,
      coding: null,
      commit: null,
      publish: null,
      load: null,
      stop: instanceId ? { instance_id: instanceId } : null,
    });
  }
  async function attachAudio(file: File, rejectOnError = false) {
    onUploading(true);
    setError(null);
    try {
      const body = new FormData();
      body.append("file", file);
      const artifact = await api<Artifact>(
        recordingInput ? "/audio/transcription/uploads" : "/audio/uploads",
        {
          method: "POST",
          body,
        },
      );
      onChange({
        ...value,
        audio_artifact_id: artifact.id,
        upscale_result: false,
      });
    } catch (error) {
      setError(error as Error);
      if (rejectOnError) throw error;
    } finally {
      onUploading(false);
    }
  }
  function resetAction(action: string) {
    if (action === "data.analyze") {
      onChange({
        action,
        data: {
          input_artifact_ids: [],
          max_repairs: 1,
          model: "auto",
          maximum_runtime: 600,
        },
        image_artifact_ids: [],
        audio_artifact_id: null,
        coding: null,
        new_project: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
      });
      return;
    }
    if (action === "audio.effects") {
      onChange({
        action,
        effects: { video_artifact_id: null, preview_mode: "mix" },
        image_artifact_ids: [],
        audio_artifact_id: null,
        coding: null,
        new_project: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
        media: null,
        music: null,
        github: null,
        speech_text: null,
        upscale_result: false,
      });
      return;
    }
    if (action === "audio.music") {
      onChange({
        action,
        music: {},
        image_artifact_ids: [],
        audio_artifact_id: null,
        coding: null,
        new_project: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
        media: null,
        github: null,
        speech_text: null,
        upscale_result: false,
      });
      return;
    }
    if (["audio.transcribe", "audio.analyze"].includes(action)) {
      onChange({
        ...value,
        data: null,
        action,
        image_artifact_ids: [],
        coding: null,
        new_project: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
        media: null,
        github: null,
        upscale_result: false,
        speech_text: null,
        music: null,
        effects: null,
      });
      return;
    }
    if (action === "project.create_code") {
      onChange({
        action,
        image_artifact_ids: [],
        audio_artifact_id: null,
        coding: null,
        new_project: { ...newProjectScope },
        commit: null,
        publish: null,
        load: null,
        stop: null,
      });
      return;
    }
    setExternal(false);
    setCodingModel("");
    setReviewed(false);
    setPublishApproved(false);
    setCommitSourceId("");
    setPublishSourceId("");
    if (action === "image.describe") {
      onChange({
        ...value,
        data: null,
        new_project: null,
        github: undefined,
        music: null,
        effects: null,
        action,
        upscale_result: false,
        speech_text: null,
        audio_artifact_id: null,
        coding: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
      });
      return;
    }
    if (
      [
        "coding.commit",
        "coding.publish",
        "runtime.load",
        "runtime.stop",
        "system.inspect",
        "github.inspect",
        "image.generate_video",
        "project.create",
      ].includes(action)
    ) {
      onChange({
        action,
        image_artifact_ids: [],
        audio_artifact_id: null,
        coding: null,
        commit: null,
        publish: null,
        load: null,
        stop: null,
      });
      return;
    }
    scope(projectId, files, false, action);
  }
  function setCommit(sourceId: string, message: string, confirmed: boolean) {
    onChange({
      action: "coding.commit",
      image_artifact_ids: [],
      audio_artifact_id: null,
      coding: null,
      publish: null,
      load: null,
      stop: null,
      commit:
        sourceId && message.trim() && confirmed
          ? { source_run_id: sourceId, message: message.trim(), reviewed: true }
          : null,
    });
  }
  function setPublish(
    sourceId: string,
    title: string,
    body: string,
    confirmed: boolean,
  ) {
    const target = preview.data;
    onChange({
      action: "coding.publish",
      image_artifact_ids: [],
      audio_artifact_id: null,
      coding: null,
      commit: null,
      load: null,
      stop: null,
      publish:
        sourceId &&
        title.trim() &&
        confirmed &&
        target &&
        !target.blocked_reason &&
        target.github_cli_available
          ? {
              source_run_id: sourceId,
              approved: true,
              repository: target.repository,
              commit: target.commit,
              base: target.base,
              expected_updated_at: target.expected_updated_at,
              title: title.trim(),
              body,
            }
          : null,
    });
  }
  function scope(
    id: string,
    paths: string,
    allow: boolean,
    action = value.action,
    auto = explore,
    repairs = repairAttempts,
    nativeModel = codingModel,
    localAuto = localCodingAuto,
  ) {
    const autoExplore =
      ["coding.local", "coding.cursor", "coding.codex"].includes(action) &&
      auto;
    const project = projects.data?.find((p) => p.id === id);
    const selected = parseFilePaths(paths);
    onChange({
      ...value,
      data: null,
      new_project: null,
      github: undefined,
      action,
      media: action === "video.generate" ? value.media : null,
      music: null,
      effects: null,
      commit: null,
      publish: null,
      load: null,
      stop: null,
      coding:
        (action === "coding.local" ||
          (["coding.cursor", "coding.codex"].includes(action) && allow)) &&
        project &&
        (selected.length || autoExplore)
          ? {
              project_id: project.id,
              expected_updated_at: project.updated_at,
              files: autoExplore ? [] : selected,
              ...(autoExplore ? { explore: true } : {}),
              ...(action === "coding.local" && repairs > 0
                ? { max_repair_attempts: repairs }
                : {}),
              external_ai: action !== "coding.local",
              ...(action === "coding.codex"
                ? { executor: "codex" as const }
                : {}),
              ...(action === "coding.local"
                ? { model: localAuto ? "auto" : "" }
                : nativeModel
                  ? { model: nativeModel }
                  : {}),
            }
          : null,
    });
  }
  async function upload(files: File[]) {
    if (busy) return;
    setError(null);
    onUploading(true);
    try {
      await uploadImageFiles(
        files,
        cache,
        (added) =>
          onChange({
            ...value,
            image_artifact_ids: [
              ...value.image_artifact_ids,
              ...added.map((artifact) => artifact.id),
            ],
          }),
        value.action === "image.describe" ? 4 : 8,
        value.image_artifact_ids.length,
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause : new Error("Upload failed"));
    } finally {
      onUploading(false);
    }
  }

  return (
    <>
      <fieldset disabled={busy} className="assistant-actions image-form">
        {value.source_podcast_id && (
          <div className="assistant-voice-reference">
            <span>Podcast · {selectedPodcast.data?.original_filename}</span>
            <small>
              {value.audio_artifact_id
                ? "The recording supplies the voice for the new MP3."
                : "Add a separate recording as the narrator’s voice."}
            </small>
            <Button
              type="button"
              variant="ghost"
              onClick={() =>
                onChange({ ...value, source_podcast_id: undefined })
              }
            >
              Remove podcast
            </Button>
          </div>
        )}
        {value.source_video_id && (
          <div className="assistant-voice-reference">
            <span>Source video · {selectedVideo.data?.original_filename}</span>
            <Button
              type="button"
              variant="ghost"
              onClick={() => onChange({ ...value, source_video_id: undefined })}
            >
              Remove source video
            </Button>
          </div>
        )}
        {value.audio_artifact_id && (
          <div className="assistant-voice-reference">
            <span>
              <Mic size={16} />{" "}
              {recordingInput && !value.source_podcast_id
                ? "Recording"
                : "Voice reference"}
              {selectedAudio.data?.original_filename
                ? ` · ${selectedAudio.data.original_filename}`
                : ""}
            </span>
            <audio
              controls
              preload="metadata"
              src={`/api/artifacts/${value.audio_artifact_id}/file`}
              aria-label={
                recordingInput ? "Recording preview" : "Voice reference preview"
              }
            />
            <button
              type="button"
              className="icon-button"
              aria-label={
                recordingInput ? "Remove recording" : "Remove voice reference"
              }
              onClick={() =>
                onChange({
                  ...value,
                  audio_artifact_id: null,
                  speech_text: null,
                })
              }
            >
              <X size={16} />
            </button>
          </div>
        )}
        <div>
          <ActionChoiceList
            value={value.action}
            disabled={busy}
            allowWork={allowWork}
            onChange={resetAction}
          />
        </div>
        {value.action === "avatar.animate" &&
          value.image_artifact_ids.length === 1 &&
          value.audio_artifact_id && (
            <AvatarModelChoice
              value={value.avatar_model_id ?? ""}
              disabled={busy}
              onChange={(model) =>
                onChange({ ...value, avatar_model_id: model || undefined })
              }
            />
          )}
        {value.action === "data.analyze" && (
          <ConversationDataControls
            value={value.data}
            disabled={busy}
            onUploading={onUploading}
            onChange={(data) => onChange({ ...value, data })}
          />
        )}
        {(["auto", "video.generate", "audio.music", "audio.effects"].includes(
          value.action,
        ) ||
          value.action.startsWith("image.")) && (
          <details
            className="conversation-media-language"
            onToggle={(event) => setMediaLanguageOpen(event.currentTarget.open)}
          >
            <summary>Media prompt language</summary>
            <p className="muted">
              Applies when creating images, video or music. Replies, speech and
              lyrics keep their original language.
            </p>
            {mediaLanguageOpen && (
              <PromptTranslationControl
                value={
                  value.media_translation ?? {
                    mode: "inherit",
                    review: false,
                    protected_terms: [],
                  }
                }
                disabled={busy}
                onChange={(media_translation) =>
                  onChange({
                    ...value,
                    media_translation:
                      media_translation.mode !== "inherit" ||
                      media_translation.review ||
                      media_translation.protected_terms.length
                        ? media_translation
                        : undefined,
                  })
                }
              />
            )}
          </details>
        )}
        {value.audio_artifact_id &&
          !value.image_artifact_ids.length &&
          value.action === "audio.speech" && (
            <label>
              Speech model
              <select
                aria-label="Speech model"
                value={value.speech_model_id ?? ""}
                onChange={(event) =>
                  onChange({
                    ...value,
                    speech_model_id: event.target.value || undefined,
                  })
                }
              >
                <option value="">Default local voice model</option>
                {value.speech_model_id &&
                  !speechModels.data?.items?.some(
                    (model) => model.id === value.speech_model_id,
                  ) && (
                    <option value={value.speech_model_id} disabled>
                      Saved local model · unavailable
                    </option>
                  )}
                {(speechModels.data?.items ?? []).map((model) => (
                  <option
                    key={model.id}
                    value={model.id}
                    disabled={!model.available}
                  >
                    {model.name}
                    {model.available ? "" : " · unavailable"}
                  </option>
                ))}
              </select>
              <ErrorNotice error={speechModels.error} />
            </label>
          )}
        {value.audio_artifact_id &&
          value.image_artifact_ids.length === 1 &&
          ["auto", "avatar.animate"].includes(value.action) && (
            <label>
              Words to say (optional)
              <textarea
                value={value.speech_text ?? ""}
                maxLength={1000}
                rows={3}
                onChange={(event) =>
                  onChange({
                    ...value,
                    speech_text: event.target.value.trim()
                      ? event.target.value
                      : null,
                  })
                }
                placeholder="For a video adaptation, leave empty and describe the retelling in your message. Otherwise animate the recording or type Polish words."
              />
            </label>
          )}
        {!value.audio_artifact_id &&
          !value.coding &&
          ["auto", "image.generate", "image.edit", "image.recompose"].includes(
            value.action,
          ) && (
            <label className="image-workflow-option">
              <input
                type="checkbox"
                checked={value.upscale_result ?? false}
                onChange={(event) =>
                  onChange({ ...value, upscale_result: event.target.checked })
                }
              />
              <span>
                Upscale image result 4×
                <small>After generation or editing; keeps both images.</small>
              </span>
            </label>
          )}
        {!value.action.startsWith("coding.") &&
          !value.action.startsWith("runtime.") &&
          value.action !== "system.inspect" &&
          value.action !== "github.inspect" &&
          value.action !== "data.analyze" &&
          !["audio.music", "audio.effects"].includes(value.action) &&
          value.action !== "image.generate_video" &&
          value.action !== "project.create" &&
          value.action !== "project.create_code" && (
            <div className="assistant-attachment-toolbar">
              {value.action === "auto" && (
                <>
                  <Button
                    type="button"
                    variant="ghost"
                    onClick={() => podcastInput.current?.click()}
                    title="Upload an episode up to 4 GiB or paste a public link in Chat with Web enabled. Select a separate recording for the voice."
                  >
                    {value.source_podcast_id
                      ? "Replace podcast"
                      : "Add podcast"}
                  </Button>
                  <input
                    hidden
                    ref={podcastInput}
                    type="file"
                    aria-label="Podcast source · MP3 or MP4"
                    accept="audio/mpeg,video/mp4,audio/mp4,.mp3,.mp4,.m4a"
                    onChange={async (event) => {
                      const file = event.target.files?.[0];
                      event.target.value = "";
                      if (!file) return;
                      onUploading(true);
                      setError(null);
                      try {
                        if (file.size > 4 * 1024 ** 3)
                          throw new Error("Choose a podcast up to 4 GiB.");
                        const artifact = await api<Artifact>(
                          `/audio/podcast/uploads?filename=${encodeURIComponent(file.name)}`,
                          { method: "POST", body: file },
                        );
                        onChange({
                          ...value,
                          source_podcast_id: artifact.id,
                          source_video_id: undefined,
                        });
                      } catch (cause) {
                        setError(cause as Error);
                      } finally {
                        onUploading(false);
                      }
                    }}
                  />
                  <LibraryPicker
                    kind="audio"
                    audioMode="podcast"
                    existing={
                      value.source_podcast_id ? [value.source_podcast_id] : []
                    }
                    limit={1}
                    busy={busy}
                    onSelect={(items) =>
                      onChange({
                        ...value,
                        source_podcast_id: items[0].id,
                        source_video_id: undefined,
                      })
                    }
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    onClick={() => videoInput.current?.click()}
                  >
                    {value.source_video_id
                      ? "Replace source video"
                      : "Add source video"}
                  </Button>
                  <input
                    ref={videoInput}
                    hidden
                    aria-label="Source video · MP4, MOV or WebM"
                    type="file"
                    accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
                    onChange={async (event) => {
                      const file = event.target.files?.[0];
                      event.target.value = "";
                      if (!file) return;
                      onUploading(true);
                      setError(null);
                      try {
                        const body = new FormData();
                        body.append("file", file);
                        const artifact = await api<Artifact>("/video/uploads", {
                          method: "POST",
                          body,
                        });
                        onChange({
                          ...value,
                          source_video_id: artifact.id,
                          source_podcast_id: undefined,
                        });
                      } catch (cause) {
                        setError(cause as Error);
                      } finally {
                        onUploading(false);
                      }
                    }}
                  />
                  <LibraryPicker
                    kind="video"
                    existing={
                      value.source_video_id ? [value.source_video_id] : []
                    }
                    limit={1}
                    busy={busy}
                    onSelect={(items) =>
                      onChange({
                        ...value,
                        source_video_id: items[0].id,
                        source_podcast_id: undefined,
                      })
                    }
                  />
                </>
              )}
              {["auto", "chat"].includes(value.action) && (
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => resetAction("data.analyze")}
                >
                  Files &amp; data
                </Button>
              )}
              {!["audio.transcribe", "audio.analyze"].includes(
                value.action,
              ) && (
                <>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => imageInput.current?.click()}
                    disabled={
                      value.image_artifact_ids.length >=
                      (value.action === "image.describe" ? 4 : 8)
                    }
                  >
                    <ImagePlus size={15} /> Add images
                  </Button>
                  <LibraryPicker
                    kind="image"
                    existing={value.image_artifact_ids}
                    limit={8 - value.image_artifact_ids.length}
                    busy={busy}
                    onSelect={(items) =>
                      onChange({
                        ...value,
                        image_artifact_ids: [
                          ...value.image_artifact_ids,
                          ...items.map((a) => a.id),
                        ],
                      })
                    }
                  />
                </>
              )}
              <Button
                type="button"
                variant="ghost"
                onClick={() => voiceInput.current?.click()}
              >
                <Mic size={15} />{" "}
                {recordingInput
                  ? value.audio_artifact_id
                    ? "Replace recording"
                    : "Add recording"
                  : value.audio_artifact_id
                    ? "Replace voice"
                    : "Add voice"}
              </Button>
              <LibraryPicker
                kind="audio"
                audioMode={recordingInput ? "transcription" : "voice"}
                existing={
                  value.audio_artifact_id ? [value.audio_artifact_id] : []
                }
                limit={1}
                busy={busy}
                onSelect={(items) =>
                  onChange({
                    ...value,
                    audio_artifact_id: items[0].id,
                    upscale_result: false,
                  })
                }
              />
            </div>
          )}
        <input
          ref={voiceInput}
          hidden
          aria-label={
            recordingInput
              ? "Recording · WAV, MP3, M4A, Ogg, WebM or FLAC"
              : "Voice reference · WAV"
          }
          type="file"
          accept={
            recordingInput ? TRANSCRIPTION_AUDIO_ACCEPT : "audio/wav,.wav"
          }
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (!file) return;
            await attachAudio(file);
          }}
        />

        {((!value.action.startsWith("coding.") &&
          !value.action.startsWith("runtime.") &&
          value.action !== "image.generate_video" &&
          value.action !== "project.create" &&
          value.action !== "project.create_code" &&
          value.action !== "data.analyze" &&
          !["audio.music", "audio.effects"].includes(value.action) &&
          value.action !== "github.inspect") ||
          value.image_artifact_ids.length > 0) && (
          <div
            className="assistant-reference-area"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              void upload(Array.from(e.dataTransfer.files));
            }}
          >
            <input
              ref={imageInput}
              hidden
              aria-label="Image references"
              type="file"
              multiple
              accept="image/png,image/jpeg,image/webp"
              onChange={(e) => {
                const files = Array.from(e.target.files ?? []);
                e.target.value = "";
                void upload(files);
              }}
            />
            <p className="muted">
              Drop images here. Order matters — for example, person first,
              clothing second. Use the arrows to reorder.
            </p>
            <ComposerAttachments>
              <ImageReferenceStrip
                ids={value.image_artifact_ids}
                busy={busy}
                onChange={(image_artifact_ids) =>
                  onChange({
                    ...value,
                    image_artifact_ids,
                    speech_text:
                      image_artifact_ids.length === 1
                        ? value.speech_text
                        : null,
                  })
                }
              />
            </ComposerAttachments>
          </div>
        )}
        {value.action === "github.inspect" && (
          <label>
            GitHub repository
            <select
              aria-label="GitHub repository"
              value={value.github?.connector_id ?? ""}
              onChange={(event) => {
                const selected = repositories.data?.find(
                  (row) => row.id === event.target.value,
                );
                onChange({
                  ...value,
                  github: selected
                    ? {
                        connector_id: selected.id,
                        expected_updated_at: selected.updated_at,
                      }
                    : null,
                });
              }}
            >
              <option value="">Choose a connected repository</option>
              {repositories.data
                ?.filter((row) => row.kind === "github" && row.enabled)
                .map((row) => (
                  <option key={row.id} value={row.id}>
                    {row.name} · {row.repository}
                  </option>
                ))}
            </select>
            <span className="muted">
              Reads issue and PR titles through your host GitHub login. No
              source files or account data are sent to an AI provider.{" "}
              <Link to="/settings/integrations">Connect a repository</Link>
            </span>
            <ErrorNotice error={repositories.error} />
          </label>
        )}
        {value.action === "audio.effects" && (
          <ConversationEffectsScope
            value={value.effects ?? { video_artifact_id: null }}
            disabled={busy}
            onBusy={onUploading}
            onChange={(effects) => onChange({ ...value, effects })}
          />
        )}
        {value.action === "audio.music" && (
          <MusicScope
            value={value.music ?? {}}
            lyricsSource={value.music?.lyrics_source ?? "fixed"}
            descriptionLimit={
              value.music?.lyrics_source === "goal" ? 16000 : 512
            }
            onLyricsSourceChange={(lyrics_source) =>
              onChange({ ...value, music: { ...value.music, lyrics_source } })
            }
            descriptionLength={description?.trim().length}
            onChange={(music, rememberedSource) =>
              onChange({
                ...value,
                music: {
                  ...music,
                  lyrics_source:
                    music.instrumental !== false
                      ? "fixed"
                      : (rememberedSource ??
                        (value.music?.instrumental !== false
                          ? "goal"
                          : (value.music?.lyrics_source ?? "fixed"))),
                },
              })
            }
          />
        )}
        {value.action === "video.generate" && (
          <ConversationVideoScope
            value={value.media}
            disabled={busy}
            onFrameRateChange={setVideoFps}
            onChange={(media) =>
              onChange({
                ...value,
                media,
                effects: value.effects
                  ? { ...value.effects, cues: [] }
                  : value.effects,
              })
            }
          />
        )}
        {value.action === "video.generate" && (
          <section className="agent-media-scope" aria-label="New film sound">
            <label>
              <input
                type="checkbox"
                checked={!!value.effects}
                disabled={busy}
                onChange={(e) =>
                  onChange({
                    ...value,
                    effects: e.target.checked
                      ? {
                          prompt: "",
                          preview_mode: "mix",
                          video_artifact_id: null,
                        }
                      : null,
                  })
                }
              />{" "}
              Add sound to this film
            </label>
            {value.effects && (
              <ConversationEffectsScope
                newFilm
                frames={(value.media?.duration_seconds ?? 0) * videoFps}
                value={value.effects}
                disabled={busy}
                onBusy={onUploading}
                onChange={(effects) => onChange({ ...value, effects })}
              />
            )}
          </section>
        )}
        {value.action === "project.create_code" && (
          <NewProjectBuild
            busy={busy}
            value={value.new_project ?? newProjectScope}
            onChange={(new_project) => onChange({ ...value, new_project })}
          />
        )}
        {value.action === "coding.commit" && (
          <details open className="assistant-coding-scope">
            <summary>Reviewed commit</summary>
            <p className="muted">
              Only proposals from this conversation can be committed. The model
              cannot grant Git write permission.
            </p>
            <div>
              <span>Proposal</span>
              <ProposalChoiceList
                proposals={proposals.map((run) => ({
                  id: run.id,
                  title: `${run.summary || run.capability} · ${run.id.slice(0, 8)}`,
                  detail: run.executor_type,
                }))}
                value={commitSourceId}
                disabled={busy}
                onChange={(id) => {
                  setCommitSourceId(id);
                  setCommit(id, commitMessage, reviewed);
                }}
              />
            </div>
            {!proposals.length && (
              <p className="notice">
                Finish a coding task in this conversation and review its diff
                first.
              </p>
            )}
            <label>
              Commit message
              <input
                maxLength={2000}
                value={commitMessage}
                onChange={(event) => {
                  setCommitMessage(event.target.value);
                  setCommit(commitSourceId, event.target.value, reviewed);
                }}
              />
            </label>
            <ReviewChoiceList
              checked={reviewed}
              disabled={busy}
              onChange={(next) => {
                setReviewed(next);
                setCommit(commitSourceId, commitMessage, next);
              }}
            >
              I reviewed the diff and validation results.
            </ReviewChoiceList>
          </details>
        )}
        {value.action === "coding.publish" && (
          <details open className="assistant-coding-scope">
            <summary>GitHub publication</summary>
            <p className="muted">
              Approve the exact repository, commit and draft PR. This never
              merges. Enable task-branch push and integration PRs in the project
              first.
            </p>
            <div>
              <span>Reviewed commit</span>
              <CommitChoiceList
                commits={commits.map((run) => ({
                  id: run.id,
                  title: String(
                    (run.metadata?.git_commit as { commit?: string })?.commit ??
                      run.id,
                  ).slice(0, 12),
                  detail: run.executor_type,
                }))}
                value={publishSourceId}
                disabled={busy}
                onChange={(id) => {
                  setPublishSourceId(id);
                  setPublishApproved(false);
                  setPublish(id, publishTitle, publishBody, false);
                }}
              />
            </div>
            {!commits.length && (
              <p className="notice">
                Commit reviewed changes in this conversation before publishing.
              </p>
            )}
            <ErrorNotice error={preview.error} />
            {preview.data?.blocked_reason && (
              <p className="notice">{preview.data.blocked_reason}</p>
            )}
            {preview.data &&
              !preview.data.blocked_reason &&
              !preview.data.github_cli_available && (
                <p className="notice">
                  GitHub CLI is unavailable on the Host Runner.
                </p>
              )}
            {preview.data && (
              <p className="mono">
                {preview.data.repository}
                <br />
                {preview.data.base}
                <br />
                {preview.data.commit}
              </p>
            )}
            <label>
              PR title
              <input
                maxLength={200}
                value={publishTitle}
                onChange={(event) => {
                  setPublishTitle(event.target.value);
                  setPublish(
                    publishSourceId,
                    event.target.value,
                    publishBody,
                    publishApproved,
                  );
                }}
              />
            </label>
            <label>
              PR description
              <textarea
                rows={4}
                maxLength={20000}
                value={publishBody}
                onChange={(event) => {
                  setPublishBody(event.target.value);
                  setPublish(
                    publishSourceId,
                    publishTitle,
                    event.target.value,
                    publishApproved,
                  );
                }}
              />
            </label>
            <PublicationChoiceList
              checked={publishApproved}
              disabled={!preview.data || !!preview.data.blocked_reason || busy}
              onChange={(next) => {
                setPublishApproved(next);
                setPublish(publishSourceId, publishTitle, publishBody, next);
              }}
            >
              I approve publishing this commit and PR text to the GitHub
              repository shown above.
            </PublicationChoiceList>
          </details>
        )}
        {value.action === "runtime.load" && (
          <details open className="assistant-coding-scope">
            <summary>Owned llama.cpp load</summary>
            <p className="muted">
              Loads a discovered GGUF into a Localune-owned runtime. External
              Ollama or ComfyUI processes are not stopped. The model cannot
              choose a file or GPUs.
            </p>
            <ErrorNotice error={catalog.error ?? hardware.error} />
            <div>
              <span>GGUF model</span>
              <GgufChoiceList
                models={catalog.data?.models ?? []}
                value={value.load?.model_file_id ?? ""}
                disabled={busy}
                onChange={(id) => setLoad(id, selectedLoadGpus, loadContext)}
              />
            </div>
            {!catalog.isPending && !catalog.data?.models.length && (
              <p className="notice">
                No language-model GGUFs are discovered yet. Scan model folders
                in Models first.
              </p>
            )}
            <fieldset>
              <legend>GPUs</legend>
              <GpuChoiceList
                gpus={hardware.data?.gpus ?? []}
                selected={selectedLoadGpus}
                onChange={(next) => {
                  setLoadGpus(next);
                  setLoad(value.load?.model_file_id ?? "", next, loadContext);
                }}
              />
              <small>
                No cards selected uses CPU. Several cards split layers.
              </small>
            </fieldset>
            <label>
              Context size
              <input
                type="number"
                min={512}
                max={262144}
                step={256}
                aria-label="Context size"
                value={value.load?.context_size ?? loadContext}
                onChange={(event) => {
                  const context = Number(event.target.value);
                  setLoadContext(context);
                  setLoad(
                    value.load?.model_file_id ?? "",
                    selectedLoadGpus,
                    context,
                  );
                }}
              />
            </label>
          </details>
        )}
        {value.action === "runtime.stop" && (
          <details open className="assistant-coding-scope">
            <summary>Owned llama.cpp unload</summary>
            <p className="muted">
              Stops only the selected Localune-owned instance after its
              consumers finish. External runtimes are not touched.
            </p>
            <ErrorNotice error={catalog.error} />
            <div>
              <span>Runtime</span>
              <RuntimeChoiceList
                instances={ownedInstances}
                value={value.stop?.instance_id ?? ""}
                disabled={busy}
                onChange={setStop}
              />
            </div>
            {!ownedInstances.length && (
              <p className="notice">
                No owned llama.cpp instance is loaded. External servers cannot
                be unloaded here.
              </p>
            )}
          </details>
        )}
        {codingTask && (
          <details open className="assistant-coding-scope">
            <summary>Coding scope</summary>
            <div>
              <span>Project</span>
              <ProjectChoiceList
                projects={projects.data ?? []}
                value={projectId}
                disabled={busy}
                onChange={(id) => {
                  setProjectId(id);
                  setExternal(false);
                  setCodingModel("");
                  scope(
                    id,
                    files,
                    false,
                    value.action,
                    explore,
                    repairAttempts,
                    "",
                  );
                }}
              />
            </div>
            {externalCoding && (
              <div>
                <span>Model</span>
                <CodingModelChoiceList
                  models={codingCatalog.data?.models ?? []}
                  value={codingModel}
                  disabled={busy}
                  onChange={(id) => {
                    setCodingModel(id);
                    scope(
                      projectId,
                      files,
                      external,
                      value.action,
                      explore,
                      repairAttempts,
                      id,
                    );
                  }}
                />
                <ErrorNotice error={codingCatalog.error} />
                {codingCatalog.data?.notice && (
                  <small className="muted">{codingCatalog.data.notice}</small>
                )}
              </div>
            )}
            <ExploreChoiceList
              checked={explore}
              disabled={busy}
              onChange={(next) => {
                setExplore(next);
                setExternal(false);
                scope(projectId, files, false, value.action, next);
              }}
            >
              {value.action === "coding.local"
                ? "Let Local AI find the relevant files"
                : "Let the agent find the relevant files"}
            </ExploreChoiceList>
            {value.action === "coding.local" && explore && (
              <small>
                Public URLs in the task are fetched automatically. Local AI may
                GET further public pages and, when the Host Runner has search
                configured, query the public web. Private and loopback addresses
                are blocked. JavaScript is not executed; this is not a browser.
              </small>
            )}
            {value.action === "coding.local" && (
              <div>
                <span>Automatic repair</span>
                <RepairChoiceList
                  value={repairAttempts}
                  disabled={busy}
                  onChange={(attempts) => {
                    setRepairAttempts(attempts);
                    scope(
                      projectId,
                      files,
                      false,
                      value.action,
                      explore,
                      attempts,
                    );
                  }}
                />
              </div>
            )}
            {explore ? (
              <p className="muted">
                {value.action === "coding.local"
                  ? "Local source exploration in a new worktree. Review selected files and changes in the resulting Run."
                  : "Repository exploration in a new worktree. Cursor and Codex stay repository-only; they do not GET public pages."}
              </p>
            ) : (
              <FileChoiceList
                files={files}
                label="Selected files"
                onChange={(value) => {
                  setFiles(value);
                  setExternal(false);
                  scope(projectId, value, false);
                }}
              />
            )}
            {value.action === "coding.local" ? (
              <label>
                Coding model
                <select
                  value={localCodingAuto ? "auto" : "conversation"}
                  disabled={busy}
                  onChange={(event) => {
                    const automatic = event.target.value === "auto";
                    setLocalCodingAuto(automatic);
                    scope(
                      projectId,
                      files,
                      false,
                      value.action,
                      explore,
                      repairAttempts,
                      codingModel,
                      automatic,
                    );
                  }}
                >
                  <option value="auto">
                    Auto · local model with 100k+ context
                  </option>
                  <option value="conversation">
                    Use the conversation model
                  </option>
                </select>
                <small className="muted">
                  Changes stay in an isolated worktree. Review the diff and
                  validation before committing.
                </small>
              </label>
            ) : (
              <ConsentChoiceList
                checked={external}
                disabled={busy}
                onChange={(next) => {
                  setExternal(next);
                  scope(projectId, files, next);
                }}
              >
                Allow sending this instruction, project guidance and{" "}
                {explore
                  ? "relevant source files found by the agent"
                  : "the selected files"}{" "}
                to external{" "}
                {value.action === "coding.codex" ? "Codex" : "Cursor"}.
              </ConsentChoiceList>
            )}
            <ErrorNotice error={projects.error} />
          </details>
        )}
        <ErrorNotice error={error} />
      </fieldset>
      {recordingInput && (
        <div className="assistant-recording-toolbar">
          <RecordingButton
            disabled={busy}
            onBusy={onUploading}
            onRecorded={(file) => attachAudio(file, true)}
          />
        </div>
      )}
    </>
  );
}
