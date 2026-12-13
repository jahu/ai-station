import { canReadDocument } from "../../pages/document-context";
import { TRANSCRIPTION_AUDIO_TYPES } from "../../recording-formats";
import { useId, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  AudioLines,
  Check,
  FileSpreadsheet,
  Library,
  Search,
  X,
} from "lucide-react";
import { type Artifact } from "../../api";
import { useLibraryAssets } from "./useLibraryAssets";
import LibraryMore from "./LibraryMore";
import ArtifactThumbnail from "./ArtifactThumbnail";
import { ErrorNotice, Loading } from "../common";
import { Button } from "../ui/button";
import { useListKeyboard } from "../../pages/useListKeyboard";

export default function LibraryPicker({
  kind,
  audioMode = "voice",
  documentMode = "data",
  existing,
  limit,
  busy,
  onSelect,
}: {
  kind: "image" | "video" | "audio" | "document";
  audioMode?: "voice" | "transcription" | "podcast";
  documentMode?: "data" | "reference";
  existing: string[];
  limit: number;
  busy: boolean;
  onSelect: (artifacts: Artifact[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Artifact[]>([]);
  const query = useLibraryAssets(
    kind === "document" && documentMode === "reference" ? "references" : kind,
    search,
    open,
  );
  const available = (query.data?.pages.flat() ?? []).filter((a) =>
    kind === "audio"
      ? (audioMode !== "voice"
          ? TRANSCRIPTION_AUDIO_TYPES
          : ["audio/wav"]
        ).includes(a.mime_type) &&
        (a.metadata?.duration_seconds === undefined ||
          a.metadata.duration_seconds <=
            (audioMode === "podcast"
              ? 14400
              : audioMode === "transcription"
                ? 300
                : 60))
      : kind === "document"
        ? documentMode === "reference"
          ? canReadDocument(a.mime_type, a.size_bytes)
          : a.metadata.data_input === true &&
            /\.(csv|xlsx|json)$/i.test(a.original_filename)
        : kind === "video"
          ? a.type === "video" &&
            a.mime_type === "video/mp4" &&
            !a.metadata.partial &&
            !a.metadata.internal_media
          : ["image/png", "image/jpeg", "image/webp"].includes(a.mime_type),
  );
  const headingId = useId();
  const labelId = useId();
  const { listRef, onKeyDown, itemProps } = useListKeyboard(
    available,
    (artifact) => artifact.id,
  );
  return (
    <Dialog.Root
      open={open}
      onOpenChange={(next) => {
        if (next) {
          setSearch("");
          setSelected([]);
        }
        setOpen(next);
      }}
    >
      <Dialog.Trigger asChild>
        <Button type="button" variant="ghost" disabled={busy || limit < 1}>
          <Library size={15} />{" "}
          {kind === "document"
            ? documentMode === "reference"
              ? "Documents from Library"
              : "Data from Library"
            : kind === "image"
              ? "Images from Library"
              : kind === "video"
                ? "Videos from Library"
                : audioMode === "podcast"
                  ? "Podcast from Library"
                  : audioMode === "transcription"
                    ? "Recordings from Library"
                    : "Voice from Library"}
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="library-picker-dialog">
          <div className="library-dialog-heading">
            <Dialog.Title>
              {kind === "document"
                ? documentMode === "reference"
                  ? "Choose documents"
                  : "Choose data files"
                : kind === "image"
                  ? "Choose image references"
                  : kind === "video"
                    ? "Choose a video"
                    : audioMode === "podcast"
                      ? "Choose a podcast"
                      : audioMode === "transcription"
                        ? "Choose a recording"
                        : "Choose a voice recording"}
            </Dialog.Title>
            <Dialog.Close
              className="icon-button"
              aria-label="Close Library picker"
            >
              <X size={19} />
            </Dialog.Close>
          </div>
          <Dialog.Description>
            {kind === "document"
              ? documentMode === "reference"
                ? "Choose stored PDF, text or Markdown files. Reading starts only when the agent runs."
                : "Choose stored CSV, Excel or JSON inputs. Original files remain unchanged."
              : kind === "image"
                ? "Select images in the order you want the assistant to use them. Existing files are reused without another upload."
                : kind === "video"
                  ? "Choose a completed MP4 from your Library. The original file is kept."
                  : audioMode === "podcast"
                    ? "Choose the original episode. Add a separate voice sample in Chat."
                    : audioMode === "transcription"
                      ? "Choose audio to transcribe locally. Duration is checked by the transcription job."
                      : "Select a PCM WAV recording for speech or portrait animation."}
          </Dialog.Description>
          <label className="model-search">
            <Search size={16} />
            <span className="sr-only">Search input Library</span>
            <input
              maxLength={200}
              placeholder="Search names and notes…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          <ErrorNotice error={query.error} />
          {query.isPending ? (
            <Loading />
          ) : (
            <section aria-labelledby={headingId}>
              <h3 id={headingId} className="sr-only">
                Reusable artifacts
              </h3>
              <p id={labelId} className="dashboard-note">
                Arrow keys choose an artifact while the grid is focused. Enter
                selects or deselects it.
              </p>
              <div
                ref={listRef}
                className="library-picker-grid"
                role="group"
                aria-labelledby={labelId}
                onKeyDown={onKeyDown}
              >
                {available.map((a, i) => {
                  const chosen = selected.findIndex((item) => item.id === a.id);
                  const attached = existing.includes(a.id);
                  const name = a.title || a.original_filename;
                  return (
                    <button
                      type="button"
                      key={a.id}
                      className="library-picker-card"
                      aria-label={`Choose ${name} ${a.id.slice(0, 8)}`}
                      aria-pressed={chosen >= 0 || attached}
                      {...itemProps(i, a.id)}
                      disabled={
                        busy ||
                        attached ||
                        (kind !== "audio" &&
                          selected.length >= limit &&
                          chosen < 0)
                      }
                      onClick={() =>
                        setSelected(
                          chosen >= 0
                            ? selected.filter((item) => item.id !== a.id)
                            : kind === "audio"
                              ? [a]
                              : [...selected, a],
                        )
                      }
                    >
                      {kind === "image" || kind === "video" ? (
                        <ArtifactThumbnail id={a.id} kind={kind} />
                      ) : (
                        <div className="library-picker-audio">
                          {kind === "document" ? (
                            <FileSpreadsheet size={28} />
                          ) : (
                            <AudioLines size={28} />
                          )}
                        </div>
                      )}
                      <strong>{a.title || a.original_filename}</strong>
                      <small>
                        {attached
                          ? "Already attached"
                          : chosen >= 0
                            ? `Selected ${chosen + 1}`
                            : kind === "image" || kind === "video"
                              ? `${a.metadata.width ?? "?"} × ${a.metadata.height ?? "?"}`
                              : kind === "document"
                                ? documentMode === "reference"
                                  ? a.mime_type === "application/pdf"
                                    ? "PDF"
                                    : "Text / Markdown"
                                  : /\.json$/i.test(a.original_filename)
                                    ? "JSON"
                                    : "CSV / Excel"
                                : "PCM WAV"}
                      </small>
                      {(chosen >= 0 || attached) && (
                        <span className="library-picker-check">
                          {attached ? <Check size={14} /> : chosen + 1}
                        </span>
                      )}
                    </button>
                  );
                })}
                <LibraryMore {...query} />
              </div>
            </section>
          )}
          {!query.isPending && !available.length && (
            <p className="model-empty">
              {search.trim()
                ? "No matching files. Try a different name or note."
                : "No compatible files in Library yet. Upload one in the composer."}
            </p>
          )}
          <div className="library-dialog-footer">
            <span className="muted">
              {selected.length} selected{" "}
              {kind !== "audio" && `· up to ${limit}`}
            </span>
            <Button
              type="button"
              disabled={busy || !selected.length || selected.length > limit}
              onClick={() => {
                onSelect(selected);
                setOpen(false);
              }}
            >
              Attach{" "}
              {selected.length === 1 ? "file" : `${selected.length} files`}
            </Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
