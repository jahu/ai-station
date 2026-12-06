import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAccount } from "../account-context";
import { Badge, ErrorNotice, Loading } from "../components/common";
import { Button } from "../components/ui/button";
import { copyText } from "../lib/clipboard";

const CONFIG_CLIENTS = [
  "Hermes Agent",
  "Codex",
  "Claude Code",
  "Generic HTTP",
] as const;
type Client = (typeof CONFIG_CLIENTS)[number];
const clientSetup: Record<Client, string> = {
  "Hermes Agent":
    "Merge the ai_station entry into mcp_servers in your Hermes profile's config.yaml. Save AI_STATION_MCP_TOKEN in the profile's protected .env file. Check the connection with hermes mcp test ai_station.",
  Codex:
    "Add the entry to config.toml. Set AI_STATION_MCP_TOKEN in the environment that launches Codex. Check the entry with codex mcp list.",
  "Claude Code":
    "Merge the entry into mcpServers in .mcp.json. Set AI_STATION_MCP_TOKEN in the environment that launches Claude Code. Check the connection with /mcp.",
  "Generic HTTP":
    "Set the endpoint and transport shown below. Use your client's credential store to supply the token for the Authorization header.",
};
type Profile = "chat-first" | "extended" | "custom";
type Credential = {
  id: string;
  owner_id: string | null;
  name: string;
  profile: Profile | "strict-local";
  capabilities: string[];
  expires_at: string | null;
  revoked_at: string | null;
  expired: boolean;
  requires_rotation: boolean;
};
type RecentRequest = {
  responded_at: string;
  http_status: number;
  request_id: string;
  surface: "protocol" | "artifact";
  tool_name?: string;
  tool_status_code?: number;
};
type Settings = {
  enabled: boolean;
  operational: boolean;
  can_set_enabled: boolean;
  credential_management_available: boolean;
  endpoint: string;
  loopback_endpoint_available: boolean;
  loopback_operational?: boolean;
  private_https_endpoints?: string[];
  transport: "streamable-http";
  capabilities: string[];
  profile_capabilities?: Record<Exclude<Profile, "custom">, string[]>;
  credentials: Credential[];
  recent_requests?: Record<string, RecentRequest>;
  usage?: Record<
    string,
    { operations: number; active: number; last_submission: string }
  >;
};
type Grant = { credential: Credential; token: string };

const profiles: Record<Profile, string> = {
  "chat-first": "Chat-first",
  extended: "Extended",
  custom: "Custom",
};

function label(value: string) {
  if (value === "external_ai") return "External AI";
  if (value === "personal_memory") return "Personal memory";
  return value.charAt(0).toUpperCase() + value.slice(1);
}

function json(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

function snippet(client: Client, endpoint: string) {
  const bearer = "Bearer ${AI_STATION_MCP_TOKEN}";
  switch (client) {
    case "Hermes Agent":
      return `mcp_servers:\n  ai_station:\n    url: ${JSON.stringify(endpoint)}\n    headers:\n      Authorization: "${bearer}"`;
    case "Codex":
      return `[mcp_servers.ai_station]\nurl = ${JSON.stringify(endpoint)}\nbearer_token_env_var = "AI_STATION_MCP_TOKEN"`;
    case "Claude Code":
      return JSON.stringify(
        {
          mcpServers: {
            ai_station: {
              type: "http",
              url: endpoint,
              headers: { Authorization: bearer },
            },
          },
        },
        null,
        2,
      );
    case "Generic HTTP":
      return `${endpoint}\nTransport: Streamable HTTP\nAuthorization: Bearer <token from credential store>`;
  }
}

function endpointStatus(state: Settings, selected: string, current?: string) {
  if (!state.enabled) return "Enable MCP to connect to this endpoint.";
  if (selected === state.endpoint) {
    return (state.loopback_operational ?? state.operational)
      ? "Available for clients running on this station."
      : "Loopback is unavailable.";
  }
  if (selected === current) {
    return state.operational
      ? "Private HTTPS is available at this address."
      : "Private HTTPS is unavailable at this address.";
  }
  return "Open Settings at this private HTTPS address to verify access.";
}

type Change = {
  path: string;
  options: RequestInit;
  returnsGrant?: boolean;
};

export default function McpSettings() {
  const account = useAccount();
  const cache = useQueryClient();
  const settings = useQuery({
    queryKey: ["mcp-settings"],
    queryFn: () => api<Settings>("/mcp/settings"),
  });
  const [name, setName] = useState("");
  const [profile, setProfile] = useState<Profile>("chat-first");
  const [scopes, setScopes] = useState(["text"]);
  const [expiry, setExpiry] = useState("");
  const [grant, setGrant] = useState<Grant | null>(null);
  const [client, setClient] = useState<Client>("Hermes Agent");
  const [endpoint, setEndpoint] = useState("");
  const [copyStatus, setCopyStatus] = useState<{
    message: string;
    configuration?: string;
  } | null>(null);
  const [confirm, setConfirm] = useState<{
    credential: Credential;
    action: "Rotate" | "Revoke";
  } | null>(null);
  const mutation = useMutation({
    mutationFn: async (change: Change) => {
      if (change.returnsGrant) {
        setGrant(await api<Grant>(change.path, change.options));
      } else {
        await api(change.path, change.options);
      }
    },
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["mcp-settings"] });
    },
  });

  function apply(change: Change) {
    setGrant(null);
    setCopyStatus(null);
    mutation.mutate(change);
  }

  async function copy(value: string, kind: "token" | "configuration") {
    let message = kind === "token" ? "Token copied" : "Configuration copied";
    try {
      await copyText(value);
    } catch {
      message = "Select and copy the text.";
    }
    setCopyStatus({
      message,
      configuration: kind === "configuration" ? value : undefined,
    });
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    apply({
      path: "/mcp/credentials",
      returnsGrant: true,
      options: json("POST", {
        name: name.trim(),
        profile,
        ...(profile === "custom" ? { capabilities: scopes } : {}),
        ...(expiry ? { expires_at: new Date(expiry).toISOString() } : {}),
      }),
    });
  }

  const state = settings.data;
  const presetCapabilities =
    profile === "custom" ? undefined : state?.profile_capabilities?.[profile];
  const busy = mutation.isPending;
  const endpoints = state
    ? [
        ...(state.loopback_endpoint_available !== false
          ? [state.endpoint]
          : []),
        ...(state.private_https_endpoints ?? []),
      ]
    : [];
  const currentEndpoint = endpoints.find(
    (url) => new URL(url).origin === window.location.origin,
  );
  const selected = endpoints.includes(endpoint)
    ? endpoint
    : (currentEndpoint ?? endpoints[0]);
  const configuration = selected ? snippet(client, selected) : null;
  const showCopyStatus = copyStatus?.configuration
    ? copyStatus.configuration === configuration
    : Boolean(grant);

  return (
    <section className="panel settings-general">
      <div className="panel-heading">
        <h2>MCP Server</h2>
        {state && (
          <Badge
            status={
              state.operational || state.loopback_operational
                ? "available"
                : state.enabled
                  ? "unavailable"
                  : "disabled"
            }
          />
        )}
      </div>
      <p>
        Connect an external assistant to AI Station's conversation and local
        tools over Streamable HTTP.
      </p>
      <ErrorNotice error={settings.error ?? mutation.error} />
      {settings.isPending && <Loading />}
      {state && (
        <>
          {state.can_set_enabled && (
            <Button
              disabled={busy}
              variant="secondary"
              onClick={() =>
                apply({
                  path: "/mcp/settings",
                  options: json("PUT", { enabled: !state.enabled }),
                })
              }
            >
              {state.enabled ? "Disable MCP server" : "Enable MCP server"}
            </Button>
          )}
          {!state.credential_management_available && (
            <p>
              <Link to="/settings/access">Set an operator password</Link> to
              manage integration credentials.
            </p>
          )}
          {state.credential_management_available && (
            <>
              <div className="row spread">
                <h3>Integration credentials</h3>
                <Button
                  variant="secondary"
                  disabled={settings.isFetching}
                  onClick={() => void settings.refetch()}
                >
                  Refresh diagnostics
                </Button>
              </div>
              <p className="muted">
                Account {account.user?.username ?? "Local operator"}
              </p>
              <form className="form-grid" onSubmit={create}>
                <label>
                  Integration name
                  <input
                    required
                    maxLength={100}
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                  />
                </label>
                <label>
                  Tool profile
                  <select
                    value={profile}
                    aria-describedby={
                      presetCapabilities
                        ? "mcp-profile-capabilities"
                        : undefined
                    }
                    onChange={(event) =>
                      setProfile(event.target.value as Profile)
                    }
                  >
                    {Object.entries(profiles).map(([id, title]) => (
                      <option key={id} value={id}>
                        {title}
                      </option>
                    ))}
                  </select>
                </label>
                {presetCapabilities && (
                  <p className="muted" id="mcp-profile-capabilities">
                    Grants {presetCapabilities.map(label).join(", ")}
                  </p>
                )}
                {profile === "custom" && (
                  <fieldset>
                    <legend>Capabilities</legend>
                    {state.capabilities.map((scope) => (
                      <label key={scope}>
                        <input
                          type="checkbox"
                          checked={scopes.includes(scope)}
                          onChange={(event) =>
                            setScopes(
                              event.target.checked
                                ? [...scopes, scope]
                                : scopes.filter((item) => item !== scope),
                            )
                          }
                        />{" "}
                        {label(scope)}
                      </label>
                    ))}
                  </fieldset>
                )}
                <label>
                  Expiration (optional)
                  <input
                    type="datetime-local"
                    value={expiry}
                    onChange={(event) => setExpiry(event.target.value)}
                  />
                </label>
                <div>
                  <Button
                    disabled={
                      busy ||
                      !name.trim() ||
                      (profile === "custom" && !scopes.length)
                    }
                    type="submit"
                  >
                    Create credential
                  </Button>
                </div>
              </form>
              {grant && (
                <div
                  className="panel content-panel"
                  aria-label="New integration credential"
                >
                  <strong>Copy the token for {grant.credential.name}</strong>
                  <p>
                    Save it in the client's private credential store. AI Station
                    displays it once.
                  </p>
                  <code className="break-all">{grant.token}</code>
                  <div className="row">
                    <Button
                      variant="secondary"
                      onClick={() => void copy(grant.token, "token")}
                    >
                      Copy token
                    </Button>
                    <Button variant="ghost" onClick={() => setGrant(null)}>
                      Dismiss token
                    </Button>
                  </div>
                </div>
              )}
              {state.credentials.length > 0 && (
                <ul
                  className="diagnostic-list"
                  aria-label="Saved integration credentials"
                >
                  {state.credentials.map((row) => {
                    const expired = row.expired;
                    const live = !(
                      row.revoked_at ||
                      expired ||
                      row.requires_rotation
                    );
                    const usage = state.usage?.[row.id];
                    const recent = live
                      ? state.recent_requests?.[row.id]
                      : null;
                    return (
                      <li key={row.id} className="row spread">
                        <div>
                          <strong>{row.name}</strong>
                          <p>
                            {row.profile === "strict-local"
                              ? "Strict local"
                              : profiles[row.profile]}{" "}
                            · {row.capabilities.map(label).join(", ")}
                          </p>
                          <p className="muted">
                            {row.revoked_at
                              ? "Revoked"
                              : expired
                                ? "Expired"
                                : row.requires_rotation
                                  ? "Rotate token to reconnect"
                                  : row.expires_at
                                    ? `Expires ${new Date(row.expires_at).toLocaleString()}`
                                    : "Active credential"}
                            {usage &&
                              ` · ${usage.operations} operations, ${usage.active} active`}
                          </p>
                          {live && (
                            <p className="muted">
                              {recent
                                ? `${recent.surface === "artifact" ? "Last artifact request" : "Last MCP request"} · ${new Date(recent.responded_at).toLocaleString()} · HTTP ${recent.http_status}`
                                : "No recent authenticated MCP request"}
                              {recent?.tool_status_code !== undefined &&
                                ` · ${recent.tool_name ?? "Tool"} error ${recent.tool_status_code}`}
                            </p>
                          )}
                          {recent && (
                            <p className="muted">
                              Request ID{" "}
                              <code className="break-all">
                                {recent.request_id}
                              </code>
                            </p>
                          )}
                        </div>
                        {!row.revoked_at && (
                          <div className="row">
                            {!expired && (
                              <Button
                                variant="secondary"
                                aria-label={`Rotate ${row.name}`}
                                disabled={busy}
                                onClick={() =>
                                  setConfirm({
                                    credential: row,
                                    action: "Rotate",
                                  })
                                }
                              >
                                Rotate
                              </Button>
                            )}
                            <Button
                              variant="ghost"
                              aria-label={`Revoke ${row.name}`}
                              disabled={busy}
                              onClick={() =>
                                setConfirm({
                                  credential: row,
                                  action: "Revoke",
                                })
                              }
                            >
                              Revoke
                            </Button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
              {confirm && (
                <div
                  className="row"
                  role="group"
                  aria-label="Confirm credential change"
                >
                  <span>
                    {confirm.action} {confirm.credential.name}? Its current
                    token will stop working.
                  </span>
                  <Button
                    disabled={busy}
                    onClick={() => {
                      const path = `/mcp/credentials/${confirm.credential.id}`;
                      apply(
                        confirm.action === "Rotate"
                          ? {
                              path: `${path}/rotate`,
                              options: { method: "POST" },
                              returnsGrant: true,
                            }
                          : { path, options: { method: "DELETE" } },
                      );
                      setConfirm(null);
                    }}
                  >
                    {confirm.action} credential
                  </Button>
                  <Button variant="ghost" onClick={() => setConfirm(null)}>
                    Cancel
                  </Button>
                </div>
              )}
            </>
          )}
          {!selected && (
            <p className="muted">
              {state.can_set_enabled ? (
                <Link to="/settings/access">Configure private HTTPS</Link>
              ) : (
                "Ask a station administrator to configure private HTTPS"
              )}{" "}
              to connect an MCP client over the network.
            </p>
          )}
          {selected && configuration && (
            <>
              <h3>Client configuration</h3>
              <div className="form-grid">
                <label>
                  Endpoint
                  <select
                    value={selected}
                    aria-describedby="mcp-endpoint-status"
                    onChange={(event) => setEndpoint(event.target.value)}
                  >
                    {endpoints.map((url) => (
                      <option key={url}>{url}</option>
                    ))}
                  </select>
                </label>
                <label>
                  MCP client
                  <select
                    value={client}
                    onChange={(event) =>
                      setClient(event.target.value as Client)
                    }
                  >
                    {CONFIG_CLIENTS.map((item) => (
                      <option key={item}>{item}</option>
                    ))}
                  </select>
                </label>
              </div>
              <p id="mcp-endpoint-status" className="muted">
                {endpointStatus(state, selected, currentEndpoint)}
              </p>
              <p className="muted">{clientSetup[client]}</p>
              <pre className="content-panel">
                <code>{configuration}</code>
              </pre>
              <Button
                variant="secondary"
                onClick={() => void copy(configuration, "configuration")}
              >
                Copy configuration
              </Button>
            </>
          )}
          {copyStatus && showCopyStatus && (
            <p role="status">{copyStatus.message}</p>
          )}
          <p>
            <a href="https://github.com/jahu/ai-station/blob/develop/docs/mcp.md">
              MCP setup and troubleshooting
            </a>
          </p>
        </>
      )}
    </section>
  );
}
