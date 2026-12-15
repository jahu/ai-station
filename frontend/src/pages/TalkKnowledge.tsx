import { useState } from "react";
import { BookOpen, X } from "lucide-react";
import { Button } from "../components/ui/button";

export type KnowledgeFile = { name: string; text: string };
const limit = 160000;

export function TalkKnowledge({
  files,
  disabled,
  onChange,
  onBusy,
}: {
  files: KnowledgeFile[];
  disabled: boolean;
  onChange: (files: KnowledgeFile[]) => void;
  onBusy: (value: boolean) => void;
}) {
  const [error, setError] = useState("");
  const count = files.reduce((total, file) => total + file.text.length, 0);
  async function add(selected: File[]) {
    if (!selected.length) return;
    setError("");
    onBusy(true);
    try {
      if (files.length + selected.length > 12)
        throw new Error("Choose up to 12 files in total.");
      const next = [...files];
      let size = count;
      for (const file of selected) {
        const name = file.name.trim();
        if (
          !/\.(txt|md|csv)$/i.test(name) ||
          name.length > 120 ||
          file.size > 320000
        )
          throw new Error(
            "Use UTF-8 TXT, MD or CSV files up to 80,000 characters each. Use names up to 120 characters.",
          );
        if (next.some((item) => item.name.toLowerCase() === name.toLowerCase()))
          throw new Error(
            "Remove the previous copy of " + name + " before replacing it.",
          );
        const text = new TextDecoder("utf-8", { fatal: true })
          .decode(await file.arrayBuffer())
          .trim();
        size += text.length;
        if (!text || text.includes("\0") || text.length > 80000 || size > limit)
          throw new Error(
            "Use nonempty text files up to 80,000 characters each and 160,000 in total.",
          );
        next.push({ name, text });
      }
      onChange(next);
    } catch (e) {
      setError(
        e instanceof TypeError
          ? "Save the document as UTF-8 plain text first."
          : (e as Error).message,
      );
    } finally {
      onBusy(false);
    }
  }
  return (
    <div className="talk-library">
      <strong>
        <BookOpen size={16} /> Knowledge base
      </strong>
      <p className="muted">
        Add an FAQ, a price list or story notes. Localune searches this
        profile’s files for each reply. Anyone in the call may hear their
        contents.
      </p>
      {files.map((file) => (
        <div className="talk-file" key={file.name}>
          <span>{file.name}</span>
          <Button
            type="button"
            variant="secondary"
            disabled={disabled}
            aria-label={"Remove " + file.name}
            onClick={() => {
              setError("");
              onChange(files.filter((item) => item !== file));
            }}
          >
            <X size={14} />
          </Button>
        </div>
      ))}
      <label>
        Add files · TXT, MD, CSV
        <input
          type="file"
          multiple
          accept=".txt,.md,.csv"
          disabled={disabled || files.length >= 12}
          onChange={(e) => {
            const picked = Array.from(e.target.files ?? []);
            e.target.value = "";
            void add(picked);
          }}
        />
      </label>
      <small className="muted">
        {files.length}/12 files · {count.toLocaleString()} of 160,000 characters
      </small>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
