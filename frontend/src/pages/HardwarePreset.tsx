import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Download, Layers, RefreshCw } from "lucide-react";
import { api } from "../api";
import { randomId } from "../lib/random-id";
import { Button } from "../components/ui/button";
import { ErrorNotice } from "../components/common";

type Component = {
  area: string;
  state: "install" | "ready" | "skipped";
  name?: string;
  model_role?: "chat" | "talk";
  gpus?: number[];
  context_size?: number;
  reason?: string;
  notice?: string;
  workload?: boolean;
  licenses?: { name: string; url: string }[];
  download_bytes?: number;
  size_unknown?: boolean;
};
type Plan = {
  profile: string;
  profiles: string[];
  recommended: string;
  items: Component[];
  manifest_sha256: string;
  download_bytes: number;
  free_bytes: number | null;
  required_bytes: number;
  can_install: boolean;
};
type Receipt = {
  id: string;
  profile: string;
  finished: boolean;
  jobs: { area: string; run_id: string; status: string }[];
};

const latestKey = ["setup-preset-receipt"];
const size = (n: number) =>
  n < 1024 ** 3
    ? Math.ceil(n / 1024 ** 2) + " MiB"
    : (n / 1024 ** 3).toFixed(1) + " GiB";
function label(key: string) {
  const [vram, ram] = key.split("-");
  const cards = vram.replace("x", " × ").replaceAll("+", " + ");
  return cards + " GiB VRAM · " + ram + " GiB RAM";
}

function ModelSummary({ items }: { items: Component[] }) {
  const chat = items.find((item) => item.model_role === "chat");
  const talk = items.find((item) => item.model_role === "talk");
  if (!chat) return null;
  const gpus = chat.gpus ?? [];
  return (
    <div className="preset-models">
      <div>
        <span>{chat.area}</span>
        <strong>{chat.name}</strong>
        <p className="muted">
          {gpus.length > 1 ? "Split across GPUs " : "GPU "}
          {gpus.join(" + ")}
          {chat.context_size && (
            <>
              {" "}
              · Estimated context of {chat.context_size.toLocaleString()} tokens
            </>
          )}
        </p>
      </div>
      {talk && (
        <div>
          <span>{talk.area}</span>
          <strong>{talk.name}</strong>
          <p className="muted">
            Use this smaller model for Talk to leave room for speech,
            transcription and facial animation.
          </p>
        </div>
      )}
      {(gpus.length > 1 || talk) && (
        <p className="muted">
          This profile selects downloads. Each tool checks GPU memory separately
          when it starts. Installation keeps your current model choices.
        </p>
      )}
    </div>
  );
}

function Review({
  plan,
  refresh,
  disabled,
}: {
  plan: Plan;
  refresh: () => void;
  disabled: boolean;
}) {
  const client = useQueryClient();
  const [accepted, setAccepted] = useState(false);
  const [workload, setWorkload] = useState(false);
  const [identity] = useState(randomId);
  const jobs = plan.items.filter((i) => i.state === "install");
  const others = plan.items.filter((i) => i.state !== "install");
  const recurrent = jobs.some((i) => i.workload);
  const submit = useMutation({
    mutationFn: () =>
      api<Receipt>("/setup/presets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          profile: plan.profile,
          manifest_sha256: plan.manifest_sha256,
          client_request_id: identity,
          license_accepted: accepted,
          workload_accepted: workload,
        }),
      }),
    onSuccess: (value) => {
      client.setQueryData(latestKey, value);
    },
  });
  return (
    <div className="preset-review">
      <ModelSummary items={plan.items} />
      <div className="row">
        <strong>
          {jobs.length ? (
            <>
              {jobs.length} to install ·{" "}
              {jobs.some((i) => i.size_unknown) ? "at least " : ""}
              {size(plan.download_bytes)}
            </>
          ) : (
            "No new downloads for this profile"
          )}
        </strong>
        <Button
          variant="ghost"
          disabled={disabled || submit.isPending}
          onClick={refresh}
        >
          <RefreshCw size={15} /> Check again
        </Button>
      </div>
      {jobs.length > 0 && (
        <p className="muted">
          Allow {size(plan.required_bytes)} of free space including installation
          files.{" "}
          {plan.free_bytes === null
            ? "Storage unknown."
            : size(plan.free_bytes) + " available."}{" "}
          Jobs continue after you close this page.
        </p>
      )}
      <div className="preset-grid">
        {jobs.map((item) => (
          <details key={item.area}>
            <summary>
              {item.area} ·{" "}
              {item.size_unknown
                ? "size varies"
                : size(item.download_bytes ?? 0)}
            </summary>
            <p>{item.name}</p>
            {item.notice && <p>{item.notice}</p>}
            {item.licenses?.map((t, index) => (
              <a
                key={index}
                target="_blank"
                rel="noreferrer"
                className="text-link"
                href={t.url}
              >
                {t.name}
              </a>
            ))}
          </details>
        ))}
      </div>
      {others.length > 0 && (
        <details className="preset-skip">
          <summary>Already set up or excluded ({others.length})</summary>
          {others.map((i) => (
            <p key={i.area}>
              <strong>{i.area}</strong> · {i.reason}
            </p>
          ))}
        </details>
      )}
      {jobs.length > 0 && (
        <>
          <label className="setup-license">
            <input
              type="checkbox"
              checked={accepted}
              onChange={(e) => setAccepted(e.target.checked)}
            />
            I accept the licenses listed under each component, including any
            noncommercial use restrictions.
          </label>
          {recurrent && (
            <label className="setup-license">
              <input
                type="checkbox"
                checked={workload}
                onChange={(e) => setWorkload(e.target.checked)}
              />
              I accept repeated CPU offloading for continuous video and its 18
              GiB memory workload.
            </label>
          )}
          {jobs.some((i) => i.area === "Semantic memory") && (
            <p className="muted">
              Includes activation of local semantic memory indexing.
            </p>
          )}
          {!plan.can_install && (
            <p className="notice">
              Check available disk space before installing this set.
            </p>
          )}
          <Button
            disabled={
              !plan.can_install ||
              !accepted ||
              (recurrent && !workload) ||
              disabled ||
              submit.isPending ||
              submit.isSuccess
            }
            onClick={() => submit.mutate()}
          >
            <Download size={16} />
            {submit.isPending
              ? "Checking installation…"
              : "Install recommended set"}
          </Button>
          <ErrorNotice error={submit.error} />
        </>
      )}
    </div>
  );
}

export default function HardwarePreset() {
  const [profile, setProfile] = useState("");
  const [open, setOpen] = useState(false);
  const latest = useQuery({
    queryKey: latestKey,
    queryFn: () => api<Receipt | null>("/setup/presets/latest"),
    refetchInterval: (q) =>
      q.state.data && !q.state.data.finished ? 2500 : false,
    retry: false,
  });
  const active = !!latest.data && !latest.data.finished;
  const plan = useQuery({
    queryKey: ["setup-presets", profile, latest.data?.id],
    queryFn: () =>
      api<Plan>(
        "/setup/presets" +
          (profile ? "?profile=" + encodeURIComponent(profile) : ""),
      ),
    enabled: open && !active,
    refetchOnWindowFocus: false,
    retry: false,
  });
  const receipt = latest.data;
  return (
    <section className="panel preset-card" aria-label="Hardware presets">
      <div className="row">
        <Layers size={21} />
        <div>
          <h2>Set up this computer</h2>
          <p className="muted">
            Get compatible models and engines across the app in one
            installation.
          </p>
        </div>
        {!active && (
          <Button
            variant="secondary"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            {open ? "Close presets" : "Review hardware presets"}
          </Button>
        )}
      </div>
      {receipt && (
        <details key={receipt.id} open={active}>
          <summary>
            {active ? "Installing" : "Last installation"} ·{" "}
            {label(receipt.profile)} ·{" "}
            {receipt.jobs.filter((j) => j.status === "succeeded").length}/
            {receipt.jobs.length} succeeded
          </summary>
          <div className="preset-grid">
            {receipt.jobs.map((j) => (
              <Link
                className="text-link"
                key={j.run_id}
                to={"/runs/" + j.run_id}
              >
                {j.area} · {j.status}
              </Link>
            ))}
          </div>
        </details>
      )}
      <ErrorNotice error={latest.error} />
      {open && !active && (
        <>
          <ErrorNotice error={plan.error} />
          {plan.error && (
            <Button
              variant="secondary"
              onClick={() => {
                setProfile("");
                void plan.refetch();
              }}
            >
              Retry detection
            </Button>
          )}
          {plan.isFetching && (
            <p role="status">
              Checking hardware, storage and installed models…
            </p>
          )}
          {plan.data && (
            <>
              <label>
                Hardware profile
                {plan.data.recommended === plan.data.profile
                  ? " · Recommended"
                  : ""}
                <select
                  value={plan.data.profile}
                  onChange={(e) => setProfile(e.target.value)}
                >
                  {plan.data.profiles.map((k) => (
                    <option key={k} value={k}>
                      {label(k)}
                      {k === plan.data.recommended && plan.data.profile !== k
                        ? " · Recommended"
                        : ""}
                    </option>
                  ))}
                </select>
              </label>
              <Review
                key={plan.data.manifest_sha256}
                plan={plan.data}
                disabled={plan.isFetching || !!plan.error}
                refresh={() => void plan.refetch()}
              />
            </>
          )}
        </>
      )}
    </section>
  );
}
