import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, type Run } from "../../api";
import { randomId } from "../../lib/random-id";
import { Button } from "../ui/button";
import { ErrorNotice } from "../common";

type Bundle = {
  id: string;
  manifest_sha256: string;
  name: string;
  license: string;
  license_url: string;
  size_bytes: number;
  source_url: string;
  model_file_ids: string[];
  files: { filename: string }[];
};
type Download = {
  id: string;
  catalog_id: string;
  run: Run;
  resume_allowed: boolean;
  progress: { verified_bytes?: number };
};
function size(bytes: number) {
  return (bytes / 1024 ** 3).toFixed(2) + " GiB";
}

export default function WanAvatarSetup({
  reason,
  q4 = false,
}: {
  reason?: string;
  q4?: boolean;
}) {
  const profile = q4 ? "wan22-s2v-q4-k-avatar-v1" : "wan22-s2v-avatar-v1";
  const [open, setOpen] = useState(false);
  const [accepted, setAccepted] = useState("");
  const cache = useQueryClient();
  const catalog = useQuery({
    queryKey: ["avatar-weights"],
    enabled: open,
    queryFn: () =>
      api<{ can_prepare: boolean; bundles: Bundle[] }>(
        "/setup/bundles/catalog",
      ),
  });
  const bundle = catalog.data?.bundles.find((b) => b.id === profile);
  const downloads = useQuery({
    queryKey: ["avatar-downloads", profile],
    enabled: open && !!bundle,
    queryFn: async () =>
      (await api<Download[]>("/setup/bundles/downloads")).find(
        (item) => item.catalog_id === profile,
      ) ?? null,
    refetchInterval: (q) =>
      q.state.data &&
      !q.state.data.resume_allowed &&
      !["succeeded", "canceled"].includes(q.state.data.run.status)
        ? 3000
        : false,
  });
  const current = downloads.data;
  const verified =
    bundle && bundle.model_file_ids.length === bundle.files.length;
  const success = current?.run.status === "succeeded";
  useEffect(() => {
    if (success) {
      void cache.invalidateQueries({ queryKey: ["avatar-weights"] });
      void cache.invalidateQueries({ queryKey: ["whole-avatar-capabilities"] });
    }
  }, [cache, success]);
  const command = useMutation({
    mutationFn: async (action: "start" | "resume" | "cancel") => {
      if (!bundle) throw new Error("Refresh the model catalog.");
      return api<Download>(
        "/setup/bundles/downloads" +
          (action === "start" ? "" : "/" + current?.id + "/" + action),
        {
          method: "POST",
          body:
            action === "cancel"
              ? undefined
              : JSON.stringify({
                  client_request_id: randomId(),
                  ...(action === "start"
                    ? {
                        catalog_id: profile,
                        manifest_sha256: bundle.manifest_sha256,
                        license_accepted: accepted === bundle.manifest_sha256,
                      }
                    : { expected_run_id: current?.run.id }),
                }),
        },
      );
    },
    onSuccess: (row) => cache.setQueryData(["avatar-downloads", profile], row),
  });
  const active = current && !current.resume_allowed && !success;
  return (
    <details
      onToggle={(event) => setOpen(event.currentTarget.open)}
      className="avatar-whole-profile"
    >
      <summary>Set up {q4 ? "Q4_K" : "Quality"} · Wan 20</summary>
      <p>{reason}</p>
      <p>
        Uses the shared{" "}
        <Link to="/setup/models?capability=video">SVI Pro video engine</Link>,
        one 12 GiB GPU and at least 24 GiB of RAM. Prepare the engine before
        rendering.
      </p>
      {bundle && (
        <>
          <p>
            <a href={bundle.source_url} target="_blank" rel="noreferrer">
              {bundle.name}
            </a>{" "}
            · {size(bundle.size_bytes)}
          </p>
          <ul>
            {bundle.files.map((file) => (
              <li key={file.filename}>{file.filename}</li>
            ))}
          </ul>
          {verified ? (
            <p>Weights downloaded. Refresh the engine check after setup.</p>
          ) : !catalog.data?.can_prepare ? (
            <p>An administrator can prepare these model files.</p>
          ) : active ? (
            <p role="status">
              {current.run.status} ·{" "}
              {size(current.progress.verified_bytes ?? 0)} verified
            </p>
          ) : (
            <>
              <label>
                <input
                  type="checkbox"
                  checked={accepted === bundle.manifest_sha256}
                  onChange={(event) =>
                    setAccepted(
                      event.target.checked ? bundle.manifest_sha256 : "",
                    )
                  }
                />{" "}
                I accept the{" "}
                <a href={bundle.license_url} target="_blank" rel="noreferrer">
                  {bundle.license} license
                </a>{" "}
                for these model files.
              </label>
              <Button
                type="button"
                disabled={
                  command.isPending ||
                  !downloads.isSuccess ||
                  accepted !== bundle.manifest_sha256
                }
                onClick={() =>
                  command.mutate(current?.resume_allowed ? "resume" : "start")
                }
              >
                {current?.resume_allowed
                  ? "Resume download"
                  : q4
                    ? "Download Q4_K weights"
                    : "Download quality weights"}
              </Button>
            </>
          )}
          {active && (
            <Button
              variant="ghost"
              type="button"
              disabled={command.isPending}
              onClick={() => command.mutate("cancel")}
            >
              Cancel download
            </Button>
          )}
          {current?.run.error_message && (
            <p role="alert">{current.run.error_message}</p>
          )}
          <Button
            variant="ghost"
            type="button"
            onClick={() =>
              cache.invalidateQueries({
                queryKey: ["whole-avatar-capabilities"],
              })
            }
          >
            Check engine
          </Button>
        </>
      )}
      <ErrorNotice error={catalog.error ?? downloads.error ?? command.error} />
    </details>
  );
}
