import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Plus, Power, Server } from "lucide-react";
import { api, useHardware } from "../api";
import { Badge, ErrorNotice, Loading } from "../components/common";
import { Button } from "../components/ui/button";
import { copyText } from "../lib/clipboard";
import HermesSetup from "./HermesSetup";
import "./inference-settings.css";

export type InferenceEndpoint = {
  id: string;
  alias: string;
  name: string;
  model_definition_id: string;
  enabled: boolean;
  revision: number;
  profile:
    | {
        kind: "chat";
        context_size: number;
        max_output_tokens: number;
        execution: "cuda" | "cpu";
        cache_type: "f16" | "q8_0";
        device_identities: string[];
        placement: "dynamic" | "reserved";
        priority: "normal" | "interactive";
        residency: "ordinary" | "prefer_warm";
        idle_timeout_seconds: number;
        vision: boolean;
        local_only: true;
      }
    | { kind: "embedding" };
  queue: { depth: number; wait_seconds: number; inference_seconds: number };
};

type ChatProfile = Extract<InferenceEndpoint["profile"], { kind: "chat" }>;
type Draft = Omit<InferenceEndpoint, "id" | "revision" | "profile"> & {
  profile: ChatProfile;
  kind: "chat" | "embedding";
};
export type InferenceCredential = {
  id: string;
  name: string;
  endpoint_ids: string[];
  updated_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  expired: boolean;
  requires_rotation: boolean;
};
type Grant = { credential: InferenceCredential; token: string };
type Change = { path: string; options: RequestInit; hermes?: boolean };
type Observation = {
  id: string;
  alias: string;
  state: string;
  revision: number;
  runtime?: { id: string; status: string; devices: number[] } | null;
  error_code: string | null;
  created_at: string;
  statistics: {
    queue_seconds?: number;
    load_seconds?: number;
    first_output_seconds?: number;
    inference_seconds?: number;
    completion_tokens?: number;
  };
};
type Settings = {
  enabled: boolean;
  can_manage_endpoints: boolean;
  loopback_base_url: string | null;
  private_base_urls: string[];
  endpoints: InferenceEndpoint[];
  credentials: InferenceCredential[];
  requests: Observation[];
};
type ModelChoice = {
  id: string;
  name: string;
  size_bytes: number | null;
  cpu: { context_size: number; cache_type: "f16" | "q8_0" } | null;
  vision: boolean;
};

const emptyDraft: Draft = {
  kind: "chat",
  name: "",
  alias: "",
  model_definition_id: "",
  enabled: true,
  profile: {
    kind: "chat",
    context_size: 4096,
    max_output_tokens: 1024,
    execution: "cuda",
    cache_type: "q8_0",
    device_identities: [],
    placement: "dynamic",
    priority: "interactive",
    idle_timeout_seconds: 300,
    residency: "ordinary",
    vision: false,
    local_only: true,
  },
  queue: { depth: 4, wait_seconds: 90, inference_seconds: 180 },
};

function json(method: string, value: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(value),
  };
}

function aliasFor(name: string) {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 100)
    .replace(/-$/g, "");
}

function EndpointEditor({
  endpoint,
  forHermes,
  onSave,
  onClose,
  busy,
}: {
  endpoint?: InferenceEndpoint;
  forHermes: boolean;
  onSave: (draft: Draft, expectedRevision?: number) => void;
  onClose: () => void;
  busy: boolean;
}) {
  const hardware = useHardware();
  const catalog = useQuery({
    queryKey: ["inference-models"],
    queryFn: () =>
      api<{
        models: ModelChoice[];
        embedding_models?: { id: string; name: string }[];
      }>("/inference/models"),
  });
  const [draft, setDraft] = useState<Draft>(
    endpoint
      ? {
          ...endpoint,
          kind: endpoint.profile.kind,
          profile:
            endpoint.profile.kind === "chat"
              ? endpoint.profile
              : emptyDraft.profile,
        }
      : forHermes
        ? {
            ...emptyDraft,
            profile: {
              ...emptyDraft.profile,
              context_size: 65536,
              max_output_tokens: 4096,
              cache_type: "q8_0",
            },
          }
        : emptyDraft,
  );
  const [aliasEdited, setAliasEdited] = useState(Boolean(endpoint));
  const [expectedRevision] = useState(endpoint?.revision);
  const models: ModelChoice[] =
    draft.kind === "embedding"
      ? (catalog.data?.embedding_models ?? []).map((item) => ({
          ...item,
          size_bytes: null,
          cpu: null,
          vision: false,
        }))
      : (catalog.data?.models ?? []);
  const model = models.find((item) => item.id === draft.model_definition_id);
  const gpuIds = new Set(hardware.data?.gpus.map((gpu) => gpu.uuid));
  const missing = draft.profile.device_identities.filter(
    (id) => !gpuIds.has(id),
  );
  const cpu = draft.profile.execution === "cpu";
  const cudaUnavailable =
    draft.kind === "chat" &&
    !cpu &&
    hardware.data !== undefined &&
    (!hardware.data.gpus.length || missing.length > 0);
  function updateProfile<K extends keyof ChatProfile>(
    key: K,
    value: ChatProfile[K],
  ) {
    setDraft((current) => ({
      ...current,
      profile: { ...current.profile, [key]: value },
    }));
  }
  function toggleDevice(id: string) {
    updateProfile(
      "device_identities",
      draft.profile.device_identities.includes(id)
        ? draft.profile.device_identities.filter((value) => value !== id)
        : [...draft.profile.device_identities, id],
    );
  }
  function selectModel(id: string) {
    const next = models.find((item) => item.id === id);
    setDraft((current) => ({
      ...current,
      model_definition_id: id,
      profile: {
        ...current.profile,
        ...(current.profile.execution === "cpu" && next?.cpu
          ? next.cpu
          : { execution: "cuda" as const }),
        vision: current.profile.vision && Boolean(next?.vision),
      },
    }));
  }

  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    nameInput.current?.focus();
  }, []);

  return (
    <form
      className="inference-editor"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(draft, expectedRevision);
      }}
    >
      <h3>{endpoint ? "Edit endpoint" : "New endpoint"}</h3>
      <ErrorNotice error={catalog.error} />
      {cudaUnavailable && (
        <p role="status">
          The selected CUDA policy cannot run on the currently detected devices.
        </p>
      )}
      <div className="form-grid">
        <label>
          Display name
          <input
            ref={nameInput}
            required
            maxLength={100}
            value={draft.name}
            onChange={(event) => {
              const name = event.target.value;
              setDraft({
                ...draft,
                name,
                alias: aliasEdited ? draft.alias : aliasFor(name),
              });
            }}
          />
        </label>
        <label>
          API alias
          <input
            required
            maxLength={100}
            pattern="[a-z0-9]([a-z0-9\-]{0,98}[a-z0-9])?"
            readOnly={Boolean(endpoint)}
            value={draft.alias}
            onChange={(event) => {
              setAliasEdited(true);
              setDraft({ ...draft, alias: event.target.value });
            }}
          />
        </label>
        {!endpoint && (catalog.data?.embedding_models?.length ?? 0) > 0 && (
          <label>
            Endpoint type
            <select
              value={draft.kind}
              onChange={(event) => {
                const kind = event.target.value as Draft["kind"];
                setDraft({
                  ...draft,
                  kind,
                  model_definition_id: "",
                  profile: emptyDraft.profile,
                });
              }}
            >
              <option value="chat">Chat and native tools</option>
              <option value="embedding">Local embeddings</option>
            </select>
          </label>
        )}
        <label>
          Installed model
          <select
            required
            value={draft.model_definition_id}
            onChange={(event) => selectModel(event.target.value)}
          >
            <option value="">
              {catalog.isPending
                ? "Loading installed models…"
                : "Choose a model"}
            </option>
            {draft.model_definition_id && !model && !catalog.isPending && (
              <option value={draft.model_definition_id}>
                Previously selected model unavailable
              </option>
            )}
            {models.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
                {item.size_bytes == null
                  ? " · 384 dimensions"
                  : ` · ${(item.size_bytes / 2 ** 30).toFixed(1)} GiB`}
              </option>
            ))}
          </select>
        </label>
        {draft.kind === "chat" && (
          <label>
            Execution
            <select
              value={draft.profile.execution}
              onChange={(event) => {
                const execution = event.target
                  .value as ChatProfile["execution"];
                setDraft({
                  ...draft,
                  profile: {
                    ...draft.profile,
                    execution,
                    ...(execution === "cpu" && model?.cpu
                      ? {
                          ...model.cpu,
                          placement: "dynamic",
                          device_identities: [],
                          vision: false,
                        }
                      : {}),
                  },
                });
              }}
            >
              <option value="cuda">NVIDIA CUDA</option>
              <option value="cpu" disabled={!model?.cpu}>
                Prepared local CPU profile
              </option>
            </select>
          </label>
        )}
      </div>
      {draft.kind === "chat" && (
        <details className="inference-advanced" open={forHermes || undefined}>
          <summary>Context, devices and queue</summary>
          {forHermes && (
            <p>
              Start with 65,536 context tokens if your model and hardware
              support it. Hermes 0.23.5 needs at least 64,000.
            </p>
          )}
          <div className="form-grid">
            <label>
              Context window
              <input
                type="number"
                min={512}
                max={262144}
                step={256}
                readOnly={cpu}
                value={draft.profile.context_size}
                onChange={(event) =>
                  updateProfile("context_size", +event.target.value)
                }
              />
            </label>
            <label>
              Maximum output tokens
              <input
                type="number"
                min={1}
                max={draft.profile.context_size - 1}
                value={draft.profile.max_output_tokens}
                onChange={(event) =>
                  updateProfile("max_output_tokens", +event.target.value)
                }
              />
            </label>
            {!cpu && (
              <>
                <label>
                  Device policy
                  <select
                    value={draft.profile.placement}
                    onChange={(event) =>
                      updateProfile(
                        "placement",
                        event.target.value as ChatProfile["placement"],
                      )
                    }
                  >
                    <option value="dynamic">Use available devices</option>
                    <option value="reserved">Reserve selected devices</option>
                  </select>
                </label>
                <label>
                  KV cache
                  <select
                    value={draft.profile.cache_type}
                    onChange={(event) =>
                      updateProfile(
                        "cache_type",
                        event.target.value as ChatProfile["cache_type"],
                      )
                    }
                  >
                    <option value="q8_0">Q8 · lower VRAM use</option>
                    <option value="f16">F16</option>
                  </select>
                </label>
              </>
            )}
            <label>
              Priority
              <select
                value={draft.profile.priority}
                onChange={(event) =>
                  updateProfile(
                    "priority",
                    event.target.value as ChatProfile["priority"],
                  )
                }
              >
                <option value="interactive">Interactive</option>
                <option value="normal">Standard</option>
              </select>
            </label>
            <label>
              Idle residency
              <select
                value={draft.profile.residency}
                onChange={(event) =>
                  updateProfile(
                    "residency",
                    event.target.value as ChatProfile["residency"],
                  )
                }
              >
                <option value="ordinary">Unload when idle</option>
                <option value="prefer_warm">
                  Keep warm when resources allow
                </option>
              </select>
            </label>
            {draft.profile.residency === "ordinary" && (
              <label>
                Idle timeout (seconds)
                <input
                  type="number"
                  min={0}
                  max={3600}
                  value={draft.profile.idle_timeout_seconds}
                  onChange={(event) =>
                    updateProfile("idle_timeout_seconds", +event.target.value)
                  }
                />
              </label>
            )}
            <label>
              Queued requests
              <input
                type="number"
                min={0}
                max={64}
                value={draft.queue.depth}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    queue: { ...draft.queue, depth: +event.target.value },
                  })
                }
              />
            </label>
            <label>
              Maximum wait (seconds)
              <input
                type="number"
                min={1}
                max={300}
                value={draft.queue.wait_seconds}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    queue: {
                      ...draft.queue,
                      wait_seconds: +event.target.value,
                    },
                  })
                }
              />
            </label>
            <label>
              Inference timeout (seconds)
              <input
                type="number"
                min={1}
                max={900}
                value={draft.queue.inference_seconds}
                onChange={(event) =>
                  setDraft({
                    ...draft,
                    queue: {
                      ...draft.queue,
                      inference_seconds: +event.target.value,
                    },
                  })
                }
              />
            </label>
          </div>
          {!cpu && (
            <fieldset className="inference-device-list">
              <legend>CUDA devices</legend>
              <p>
                {draft.profile.placement === "reserved"
                  ? "Selected devices are set aside for this endpoint."
                  : "Leave all devices unselected to let AI Station choose a compatible group."}
              </p>
              {hardware.data?.gpus.map((gpu) => (
                <label key={gpu.uuid} className="inference-check">
                  <input
                    type="checkbox"
                    checked={draft.profile.device_identities.includes(gpu.uuid)}
                    onChange={() => toggleDevice(gpu.uuid)}
                  />
                  <span>
                    {gpu.name} · GPU {gpu.index} ·{" "}
                    {gpu.memory_total_mib == null
                      ? "VRAM unknown"
                      : `${(gpu.memory_total_mib / 1024).toFixed(1)} GiB`}
                  </span>
                </label>
              ))}
              {hardware.data?.gpus.length === 0 && (
                <p>No CUDA devices detected.</p>
              )}
              {missing.map((id) => (
                <label key={id} className="inference-check">
                  <input
                    type="checkbox"
                    checked
                    onChange={() => toggleDevice(id)}
                  />
                  <span>Unavailable device · {id}</span>
                </label>
              ))}
              {!cpu && model?.vision && (
                <label className="inference-check">
                  <input
                    type="checkbox"
                    checked={draft.profile.vision}
                    onChange={(event) =>
                      updateProfile("vision", event.target.checked)
                    }
                  />
                  Allow inline image input
                </label>
              )}
            </fieldset>
          )}
        </details>
      )}
      <label className="inference-check">
        <input
          type="checkbox"
          checked={draft.enabled}
          onChange={(event) =>
            setDraft({ ...draft, enabled: event.target.checked })
          }
        />
        Enable endpoint
      </label>
      <div className="inference-actions">
        <Button
          type="submit"
          disabled={
            busy ||
            !model ||
            (draft.enabled && cudaUnavailable) ||
            (draft.profile.placement === "reserved" &&
              !draft.profile.device_identities.length)
          }
        >
          Save endpoint
        </Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function TokenReceipt({
  token,
  onDone,
}: {
  token: string;
  onDone: () => void;
}) {
  const [copyStatus, setCopyStatus] = useState("");
  return (
    <div className="inference-secret">
      <strong>Copy this token now. It is shown once.</strong>
      <div className="inference-actions">
        <input
          aria-label="New inference token"
          readOnly
          value={token}
          onFocus={(event) => event.target.select()}
        />
        <Button
          type="button"
          variant="secondary"
          onClick={() => {
            void copyText(token).then(
              () => setCopyStatus("Token copied"),
              () => setCopyStatus("Select and copy the token."),
            );
          }}
        >
          <Copy size={14} /> Copy token
        </Button>
        <Button type="button" variant="ghost" onClick={onDone}>
          Done
        </Button>
        <span role="status">{copyStatus}</span>
      </div>
    </div>
  );
}

export default function InferenceSettings() {
  const cache = useQueryClient();
  const settings = useQuery({
    queryKey: ["inference-settings"],
    queryFn: async () => {
      const config = await api<Settings>("/inference/settings");
      if (
        !Array.isArray(config?.endpoints) ||
        !Array.isArray(config.credentials) ||
        !Array.isArray(config.private_base_urls) ||
        !Array.isArray(config.requests)
      ) {
        throw new Error(
          "Managed inference settings are unavailable on this server.",
        );
      }
      return config;
    },
    refetchInterval: 10000,
  });
  const [editor, setEditor] = useState<string | null>(null);
  const [credentialName, setCredentialName] = useState("");
  const [endpointIds, setEndpointIds] = useState<string[]>([]);
  const [expiry, setExpiry] = useState("");
  const [grant, setGrant] = useState<{
    result: Grant;
    hermes?: boolean;
  } | null>(null);
  const mutation = useMutation({
    mutationFn: ({ path, options }: Change) =>
      api<Grant | undefined>(path, options),
    onSuccess: async (result, change) => {
      if (result?.token) {
        setGrant({ result, hermes: change.hermes });
        setCredentialName("");
        setEndpointIds([]);
      }
      if (change.path.startsWith("/inference/endpoints")) setEditor(null);
      await cache.invalidateQueries({ queryKey: ["inference-settings"] });
    },
  });
  const data = settings.data;
  if (!data)
    return (
      <section
        className="panel settings-general"
        aria-label="Managed inference"
      >
        <h2>Managed inference</h2>
        <ErrorNotice error={settings.error} />
        {settings.isPending && <Loading />}
      </section>
    );

  const selected = data.endpoints.find((endpoint) => endpoint.id === editor);
  const urls = [
    ...(data.loopback_base_url ? [data.loopback_base_url] : []),
    ...data.private_base_urls,
  ];
  const activeEndpoints = data.endpoints.filter((endpoint) => endpoint.enabled);
  const busy = mutation.isPending;
  function save(draft: Draft, expectedRevision?: number) {
    const body = {
      name: draft.name,
      model_definition_id: draft.model_definition_id,
      enabled: draft.enabled,
      profile:
        draft.kind === "chat"
          ? draft.profile
          : { kind: "embedding", local_only: true },
      queue: draft.queue,
    };
    mutation.mutate({
      path: selected
        ? `/inference/endpoints/${selected.id}`
        : "/inference/endpoints",
      options: selected
        ? json("PUT", { ...body, expected_revision: expectedRevision })
        : json("POST", { ...body, alias: draft.alias }),
    });
  }
  function issue(event: FormEvent) {
    event.preventDefault();
    mutation.mutate({
      path: "/inference/credentials",
      options: json("POST", {
        name: credentialName,
        endpoint_ids: endpointIds,
        ...(expiry ? { expires_at: new Date(expiry).toISOString() } : {}),
      }),
    });
  }

  return (
    <section className="panel settings-general inference-settings">
      <div className="panel-heading">
        <h2>
          <Server size={17} aria-hidden="true" /> Managed inference
        </h2>
      </div>
      <div className="inference-gateway" data-enabled={data.enabled}>
        <div className="inference-gateway-status">
          <span className="inference-service-icon">
            <Power size={18} aria-hidden="true" />
          </span>
          <div>
            <strong role="status">
              {data.enabled ? "Gateway on" : "Gateway off"}
            </strong>
            <p>
              {data.enabled
                ? "Authorized clients can use enabled aliases. Models load on demand."
                : data.can_manage_endpoints
                  ? "Enable the gateway to connect Hermes and other clients to your local models."
                  : "Ask a station administrator to enable the gateway before connecting a client."}
            </p>
          </div>
        </div>
        {data.can_manage_endpoints && (
          <Button
            variant={data.enabled ? "secondary" : "default"}
            type="button"
            disabled={busy}
            onClick={() =>
              mutation.mutate({
                path: "/inference/settings",
                options: json("PUT", { enabled: !data.enabled }),
              })
            }
          >
            {mutation.isPending &&
            mutation.variables.path === "/inference/settings"
              ? "Saving gateway…"
              : data.enabled
                ? "Disable gateway"
                : "Enable gateway"}
          </Button>
        )}
      </div>
      <ErrorNotice
        error={
          settings.error ?? (mutation.variables?.hermes ? null : mutation.error)
        }
      />
      <HermesSetup
        urls={urls}
        endpoints={activeEndpoints}
        canManage={data.can_manage_endpoints}
        gatewayEnabled={data.enabled}
        credentials={data.credentials}
        busy={busy}
        issuingToken={busy && mutation.variables.hermes === true}
        issueError={mutation.variables?.hermes ? mutation.error : null}
        onNewEndpoint={() => setEditor("hermes-new")}
        onIssueToken={(alias, ids) =>
          mutation.mutate({
            path: "/inference/credentials",
            options: json("POST", {
              name: `Hermes · ${alias}`.slice(0, 100),
              endpoint_ids: ids,
            }),
            hermes: true,
          })
        }
        issuedGrant={grant?.hermes ? grant.result : undefined}
        tokenReceipt={
          grant?.hermes && (
            <TokenReceipt
              key={grant.result.credential.updated_at}
              token={grant.result.token}
              onDone={() => setGrant(null)}
            />
          )
        }
      />
      <div className="inference-section-heading">
        <h3>Model endpoints</h3>
        {data.can_manage_endpoints && (
          <Button
            variant="secondary"
            type="button"
            onClick={() => setEditor("new")}
          >
            <Plus size={15} /> New endpoint
          </Button>
        )}
      </div>
      {editor &&
        (editor === "new" || editor === "hermes-new" || selected) &&
        data.can_manage_endpoints && (
          <EndpointEditor
            key={editor}
            endpoint={selected}
            forHermes={editor === "hermes-new"}
            onSave={save}
            onClose={() => setEditor(null)}
            busy={busy}
          />
        )}
      <div className="inference-endpoints">
        {data.endpoints.map((endpoint) => (
          <article key={endpoint.id} className="inference-endpoint">
            <div>
              <strong>{endpoint.name}</strong>
              <code>{endpoint.alias}</code>
              <small>
                {endpoint.profile.kind === "chat"
                  ? `${endpoint.profile.execution.toUpperCase()} · ${endpoint.profile.context_size.toLocaleString()} context tokens · ${endpoint.profile.vision ? "Text and image input" : "Text input"}`
                  : "Local embeddings"}
              </small>
            </div>
            <Badge status={endpoint.enabled ? "enabled" : "disabled"} />
            {endpoint.enabled && !data.enabled && <small>Gateway off</small>}
            {data.can_manage_endpoints && (
              <Button
                variant="secondary"
                type="button"
                onClick={() => setEditor(endpoint.id)}
              >
                Edit
              </Button>
            )}
          </article>
        ))}
        {!data.endpoints.length && (
          <p>
            {data.can_manage_endpoints
              ? "Create an endpoint to give an installed model a stable API alias."
              : "Your account has no assigned inference aliases."}
          </p>
        )}
      </div>

      {(data.can_manage_endpoints || data.credentials.length > 0) && (
        <details className="inference-advanced">
          <summary>Integration tokens</summary>
          {data.can_manage_endpoints && data.endpoints.length > 0 && (
            <form className="inference-editor" onSubmit={issue}>
              <div className="form-grid">
                <label>
                  Name{" "}
                  <input
                    required
                    value={credentialName}
                    maxLength={100}
                    onChange={(event) => setCredentialName(event.target.value)}
                  />
                </label>
                <label>
                  Expiration (optional){" "}
                  <input
                    type="datetime-local"
                    value={expiry}
                    onChange={(event) => setExpiry(event.target.value)}
                  />
                </label>
              </div>
              <fieldset className="inference-device-list">
                <legend>Allow these aliases</legend>
                {data.endpoints.map((endpoint) => (
                  <label key={endpoint.id} className="inference-check">
                    <input
                      type="checkbox"
                      checked={endpointIds.includes(endpoint.id)}
                      onChange={(event) =>
                        setEndpointIds(
                          event.target.checked
                            ? [...endpointIds, endpoint.id]
                            : endpointIds.filter((id) => id !== endpoint.id),
                        )
                      }
                    />
                    {endpoint.alias}
                  </label>
                ))}
              </fieldset>
              <Button
                disabled={busy || !endpointIds.length || !credentialName.trim()}
              >
                Create inference token
              </Button>
            </form>
          )}
          {grant && !grant.hermes && (
            <TokenReceipt
              key={grant.result.credential.updated_at}
              token={grant.result.token}
              onDone={() => setGrant(null)}
            />
          )}
          {data.credentials.map((credential) => (
            <article key={credential.id} className="inference-endpoint">
              <div>
                <strong>{credential.name}</strong>
                <small>
                  {data.endpoints
                    .filter((endpoint) =>
                      credential.endpoint_ids.includes(endpoint.id),
                    )
                    .map((endpoint) => endpoint.alias)
                    .join(", ") || "No remaining aliases"}
                </small>
              </div>
              <Badge
                status={
                  credential.revoked_at
                    ? "revoked"
                    : credential.expired
                      ? "expired"
                      : credential.requires_rotation
                        ? "rotate"
                        : "active"
                }
              />
              {!credential.revoked_at && !credential.expired && (
                <div className="inference-actions">
                  <Button
                    variant="secondary"
                    disabled={busy}
                    onClick={() =>
                      mutation.mutate({
                        path: `/inference/credentials/${credential.id}/rotate`,
                        options: { method: "POST" },
                      })
                    }
                  >
                    Rotate
                  </Button>
                  <Button
                    variant="ghost"
                    disabled={busy}
                    onClick={() =>
                      mutation.mutate({
                        path: `/inference/credentials/${credential.id}`,
                        options: { method: "DELETE" },
                      })
                    }
                  >
                    Revoke
                  </Button>
                </div>
              )}
            </article>
          ))}
        </details>
      )}
      {data.requests?.length > 0 && (
        <details className="inference-advanced">
          <summary>Active and recent requests</summary>
          {data.requests.map((request) => (
            <article key={request.id} className="inference-endpoint">
              <div>
                <strong>{request.alias}</strong>
                <small>
                  {new Date(request.created_at).toLocaleString()} · Revision{" "}
                  {request.revision}
                  {request.error_code &&
                    ` · ${request.error_code.replaceAll("_", " ")}`}
                </small>
                {request.runtime && (
                  <small>
                    Runtime {request.runtime.status}
                    {request.runtime.devices.length > 0
                      ? ` · GPU ${request.runtime.devices.join(", ")}`
                      : " · CPU"}
                  </small>
                )}
                <small>
                  {[
                    request.statistics.queue_seconds != null &&
                      `${request.statistics.queue_seconds.toFixed(2)} s wait`,
                    request.statistics.load_seconds != null &&
                      `${request.statistics.load_seconds.toFixed(2)} s model startup`,
                    request.statistics.first_output_seconds != null &&
                      `${request.statistics.first_output_seconds.toFixed(2)} s first output`,
                    request.statistics.inference_seconds != null &&
                      `${request.statistics.inference_seconds.toFixed(2)} s inference`,
                    request.statistics.completion_tokens != null &&
                      `${request.statistics.completion_tokens} output tokens`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
              </div>
              <Badge status={request.state} />
            </article>
          ))}
        </details>
      )}
    </section>
  );
}
