import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Copy, Download, Plug } from "lucide-react";
import { api } from "../api";
import { ErrorNotice } from "../components/common";
import { Button } from "../components/ui/button";
import { copyText } from "../lib/clipboard";
import type {
  InferenceCredential,
  InferenceEndpoint,
} from "./InferenceSettings";

import {
  checkMcpConnection,
  hermesProfile,
  type ChatEndpoint,
} from "./inference-hermes";

export default function HermesSetup({
  urls,
  endpoints,
  canManage,
  gatewayEnabled,
  credentials,
  busy,
  issuingToken,
  issueError,
  onNewEndpoint,
  onIssueToken,
  issuedGrant,
  tokenReceipt,
}: {
  urls: string[];
  endpoints: InferenceEndpoint[];
  canManage: boolean;
  gatewayEnabled: boolean;
  credentials: InferenceCredential[];
  busy: boolean;
  issuingToken: boolean;
  issueError: Error | null;
  onNewEndpoint: () => void;
  onIssueToken: (alias: string, ids: string[]) => void;
  issuedGrant?: { credential: InferenceCredential; token: string };
  tokenReceipt?: ReactNode;
}) {
  const chat = endpoints.filter(
    (endpoint): endpoint is ChatEndpoint => endpoint.profile.kind === "chat",
  );
  const [address, setAddress] = useState("");
  const [model, setModel] = useState("");
  const [fastModel, setFastModel] = useState("");
  const [visionModel, setVisionModel] = useState("");
  const [mcp, setMcp] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [testToken, setTestToken] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    scope: string;
    message: string;
  } | null>(null);
  const [mcpToken, setMcpToken] = useState("");
  const [mcpProbeToken, setMcpProbeToken] = useState("");
  const [mcpStatus, setMcpStatus] = useState("");
  const [creating, setCreating] = useState(false);

  const cache = useQueryClient();
  const mcpSettings = useQuery({
    queryKey: ["mcp-settings"],
    queryFn: () =>
      api<{ enabled: boolean; can_set_enabled: boolean }>("/mcp/settings"),
    enabled: mcp,
  });
  const enableMcp = useMutation({
    mutationFn: () =>
      api("/mcp/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: true }),
      }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["mcp-settings"] }),
  });
  const mcpEnabled = mcpSettings.data?.enabled === true;

  const connectedUrl = urls.find(
    (url) => new URL(url).origin === window.location.origin,
  );
  const url = urls.includes(address) ? address : (connectedUrl ?? urls[0]);
  const main = chat.find((item) => item.alias === model) ?? chat[0];
  const auxiliary = chat.find((item) => item.alias === fastModel) ?? main;
  const vision = chat.find(
    (item) => item.alias === visionModel && item.profile.vision,
  );
  const selectedIds = [
    ...new Set(
      [main?.id, auxiliary?.id, vision?.id].filter((id) => id !== undefined),
    ),
  ];
  const coversSelection = (credential: InferenceCredential) =>
    selectedIds.every((id) => credential.endpoint_ids.includes(id));
  const existingToken = credentials.some(
    (credential) =>
      !credential.expired &&
      !credential.revoked_at &&
      !credential.requires_rotation &&
      coversSelection(credential),
  );
  const currentToken =
    testToken.trim() ||
    (issuedGrant && coversSelection(issuedGrant.credential)
      ? issuedGrant.token
      : "");
  const scope = JSON.stringify([
    gatewayEnabled,
    mcp,
    mcpEnabled,
    url,
    main?.alias,
    main?.revision,
  ]);
  const configuration =
    gatewayEnabled && url && main && auxiliary && (!mcp || mcpEnabled)
      ? hermesProfile(url, main, auxiliary, vision, mcp)
      : "";
  const readiness = !gatewayEnabled
    ? "Gateway off"
    : !main
      ? "Chat endpoint needed"
      : !url
        ? "Station address needed"
        : mcp && !mcpEnabled
          ? "MCP server required"
          : "Local model available";

  async function createLocalMcp() {
    if (!gatewayEnabled || !mcpEnabled || !main || !canManage) return;
    setCreating(true);
    setMcpStatus("");
    setMcpToken("");
    try {
      const result = await api<{ token: string }>("/mcp/credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: `Hermes · ${main.alias}`.slice(0, 100),
          profile: "strict-local",
          local_endpoint_id: main.id,
        }),
      });
      setMcpToken(result.token);
    } catch (error) {
      setMcpStatus(
        error instanceof Error
          ? error.message
          : "Could not create the local MCP token.",
      );
    } finally {
      setCreating(false);
    }
  }

  async function check(
    kind: "models" | "completion" | "stream" | "tool" | "mcp",
  ) {
    const token = (
      kind === "mcp" ? mcpProbeToken || mcpToken : currentToken
    ).trim();
    if (
      !gatewayEnabled ||
      !url ||
      !main ||
      url !== connectedUrl ||
      !token ||
      (kind === "mcp" && !mcpEnabled)
    )
      return;
    const setTestStatus = (message: string) =>
      setTestResult({ scope, message });
    setTesting(true);
    setTestStatus("Checking…");
    const headers = {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    };
    try {
      if (kind === "mcp") {
        await checkMcpConnection(url, token);
        setTestStatus("MCP tools and token capabilities verified.");
        return;
      }
      const prompt = {
        role: "user",
        content:
          kind === "tool"
            ? "Call local_check with the number 7. Then report only the returned value."
            : "Reply with OK.",
      };
      const tools = [
        {
          type: "function",
          function: {
            name: "local_check",
            parameters: {
              type: "object",
              properties: { value: { type: "integer" } },
              required: ["value"],
            },
          },
        },
      ];
      const complete = (body: object) =>
        fetch(`${url}/chat/completions`, {
          method: "POST",
          headers,
          cache: "no-store",
          body: JSON.stringify({
            model: main.alias,
            max_tokens: Math.min(main.profile.max_output_tokens, 128),
            temperature: 0,
            ...body,
          }),
        });
      const probe =
        kind === "models"
          ? await fetch(`${url}/models`, { headers, cache: "no-store" })
          : await complete({
              messages: [prompt],
              stream: kind === "stream",
              ...(kind === "tool" ? { tool_choice: "required", tools } : {}),
            });
      if (!probe.ok) {
        const error = await probe.json().catch(() => null);
        throw new Error(
          probe.status === 401
            ? "Check that the gateway is on and the inference token is active for this alias."
            : error?.error?.message ||
                `Connection returned HTTP ${probe.status}.`,
        );
      }
      if (kind === "stream") {
        const stream = await probe.text();
        if (!stream.includes("data: [DONE]"))
          throw new Error("The streaming check ended early.");
        setTestStatus("Streaming completion received.");
      } else {
        const result = await probe.json();
        if (kind === "models") {
          if (
            !result.data?.some((item: { id: string }) => item.id === main.alias)
          )
            throw new Error("The token cannot access the selected alias.");
          setTestStatus("Token and alias verified.");
        } else if (kind === "tool") {
          const choice = result.choices?.[0];
          const call = choice?.message?.tool_calls?.[0];
          if (
            choice?.finish_reason !== "tool_calls" ||
            call?.function?.name !== "local_check" ||
            JSON.parse(call.function.arguments).value !== 7
          )
            throw new Error(
              "The model did not return the expected native tool call.",
            );
          const followUp = await complete({
            messages: [
              prompt,
              {
                role: "assistant",
                content: choice.message.content,
                tool_calls: [call],
              },
              { role: "tool", tool_call_id: call.id, content: "7" },
            ],
            tools,
            tool_choice: "none",
          });
          const answer = await followUp.json().catch(() => null);
          if (
            !followUp.ok ||
            !/\b7\b/.test(answer?.choices?.[0]?.message?.content ?? "")
          )
            throw new Error("The model did not continue from the tool result.");
          setTestStatus("Native tool round trip verified.");
        } else {
          if (!result.choices?.[0]?.message?.content)
            throw new Error("The model returned no text.");
          setTestStatus("Local completion received.");
        }
      }
    } catch (error) {
      setTestStatus(
        error instanceof Error ? error.message : "The connection check failed.",
      );
    } finally {
      setTesting(false);
    }
  }

  return (
    <details className="hermes-setup">
      <summary>
        <span className="inference-service-icon">
          <Plug size={18} aria-hidden="true" />
        </span>
        <span className="hermes-setup-title">
          <strong>Connect Hermes Agent</strong>
          <small>Model, credentials and profile download</small>
        </span>
        <span
          className="hermes-readiness"
          data-ready={
            gatewayEnabled && Boolean(main && url) && (!mcp || mcpEnabled)
          }
        >
          {readiness}
        </span>
        <ChevronDown className="hermes-chevron" size={17} aria-hidden="true" />
      </summary>
      <div className="hermes-setup-body">
        {!gatewayEnabled ? (
          <p>
            {canManage
              ? "Use Enable gateway above. Hermes cannot use a model or test a token while the gateway is off."
              : "A station administrator must enable the gateway before Hermes can connect."}
          </p>
        ) : !main ? (
          <div className="inference-actions">
            <p>
              {canManage
                ? "Hermes needs an enabled chat endpoint with a local model."
                : "Ask a station administrator to grant access to an enabled chat endpoint."}
            </p>
            {canManage && (
              <Button type="button" onClick={onNewEndpoint}>
                New chat endpoint
              </Button>
            )}
          </div>
        ) : !url ? (
          <p>
            Set up private HTTPS in Private access to make this station
            reachable from your client.
          </p>
        ) : (
          <>
            <div className="form-grid">
              <label>
                Station address
                <select
                  value={url}
                  onChange={(event) => {
                    setAddress(event.target.value);
                    setTestResult(null);
                  }}
                >
                  {urls.map((value) => (
                    <option value={value} key={value}>
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Main chat model
                <select
                  value={main.alias}
                  disabled={creating || testing}
                  onChange={(event) => {
                    setModel(event.target.value);
                    setMcpToken("");
                    setMcpProbeToken("");
                    setMcpStatus("");
                    setTestResult(null);
                  }}
                >
                  {chat.map((item) => (
                    <option value={item.alias} key={item.id}>
                      {item.name} · {item.alias}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <details className="inference-advanced">
              <summary>Auxiliary models</summary>
              <div className="form-grid">
                <label>
                  Auxiliary text
                  <select
                    value={fastModel}
                    onChange={(event) => setFastModel(event.target.value)}
                  >
                    <option value="">Use the main model</option>
                    {chat.map((item) => (
                      <option value={item.alias} key={item.id}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
                {chat.some((item) => item.profile.vision) && (
                  <label>
                    Auxiliary vision
                    <select
                      value={vision?.alias ?? ""}
                      onChange={(event) => setVisionModel(event.target.value)}
                    >
                      <option value="">No separate vision endpoint</option>
                      {chat
                        .filter((item) => item.profile.vision)
                        .map((item) => (
                          <option value={item.alias} key={item.id}>
                            {item.name}
                          </option>
                        ))}
                    </select>
                  </label>
                )}
              </div>
            </details>
            <div className="hermes-credentials">
              <h4>Inference token</h4>
              <p>
                {existingToken
                  ? "You can use an existing token that covers the selected models."
                  : "Use an inference token scoped to the selected models."}
              </p>
              {canManage ? (
                <Button
                  type="button"
                  variant={existingToken ? "secondary" : "default"}
                  disabled={busy}
                  onClick={() => onIssueToken(main.alias, selectedIds)}
                >
                  {issuingToken
                    ? "Creating token…"
                    : existingToken
                      ? "Create another Hermes token"
                      : "Create Hermes inference token"}
                </Button>
              ) : (
                !existingToken && (
                  <p>
                    Ask a station administrator for a token that covers the
                    selected models.
                  </p>
                )
              )}
              <ErrorNotice error={issueError} />
              {tokenReceipt}
            </div>
            <label className="inference-check">
              <input
                type="checkbox"
                checked={mcp}
                onChange={(event) => {
                  setMcp(event.target.checked);
                  setTestResult(null);
                }}
              />
              Connect the AI Station MCP Server using a separate token
            </label>
            {main.profile.max_output_tokens < 1024 && (
              <p className="inference-warning" role="status">
                This output limit may cut off tool arguments. Increase it in the
                endpoint settings before running multi-step tasks.
              </p>
            )}
            {main.profile.context_size < 64000 && (
              <p role="status">
                Hermes 0.23.5 requires at least 64,000 context tokens. Choose
                another alias or configure a larger window that fits your
                hardware.
              </p>
            )}
            {mcp && !mcpEnabled && (
              <div className="inference-actions">
                <ErrorNotice error={mcpSettings.error ?? enableMcp.error} />
                <p>
                  {mcpSettings.isPending
                    ? "Checking the MCP server…"
                    : mcpSettings.data?.can_set_enabled
                      ? "Enable the MCP server to include AI Station tools in this profile."
                      : "The MCP server must be enabled to include AI Station tools in this profile."}
                </p>
                {mcpSettings.data?.can_set_enabled && (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={enableMcp.isPending}
                    onClick={() => enableMcp.mutate()}
                  >
                    Enable MCP server
                  </Button>
                )}
              </div>
            )}
            {mcp && mcpEnabled && canManage && (
              <>
                <div className="inference-actions">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={creating}
                    onClick={() => void createLocalMcp()}
                  >
                    Create strict local MCP token
                  </Button>
                  {mcpStatus && <span role="status">{mcpStatus}</span>}
                </div>
                {mcpToken && (
                  <div className="inference-actions">
                    <input
                      aria-label="New local MCP token"
                      readOnly
                      value={mcpToken}
                      onFocus={(event) => event.target.select()}
                    />
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() => {
                        void copyText(mcpToken).then(
                          () => setMcpStatus("MCP token copied"),
                          () => setMcpStatus("Select and copy the token."),
                        );
                      }}
                    >
                      Copy token
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      onClick={() => setMcpToken("")}
                    >
                      Done
                    </Button>
                  </div>
                )}
                <small>
                  This separate token gives Hermes local AI Station tools
                  through the selected chat endpoint.
                </small>
              </>
            )}
            {configuration && (
              <div className="hermes-profile-export">
                <h4>Install the Hermes profile</h4>
                <ol>
                  <li>
                    Create a separate profile with{" "}
                    <code>
                      hermes profile create ai-station-local --no-credentials
                    </code>
                    .
                  </li>
                  <li>
                    Save the configuration below as that profile's{" "}
                    <code>config.yaml</code> in{" "}
                    <code>~/.hermes/profiles/ai-station-local/</code>. Set{" "}
                    <code>AI_STATION_INFERENCE_TOKEN</code>
                    {mcp ? (
                      <>
                        {" "}
                        and <code>AI_STATION_MCP_TOKEN</code>
                      </>
                    ) : null}{" "}
                    in its protected <code>.env</code>.
                  </li>
                  <li>
                    Start the local chat with{" "}
                    <code>hermes --profile ai-station-local chat</code>.
                  </li>
                </ol>
                <p>
                  Use a token that includes every selected alias. AI Station
                  keeps inference local. Hermes's other tools and services have
                  their own network access.
                </p>
                <details className="inference-advanced">
                  <summary>Preview config.yaml</summary>
                  <textarea
                    className="inference-config"
                    aria-label="Hermes profile configuration"
                    readOnly
                    value={configuration}
                    onFocus={(event) => event.target.select()}
                  />
                </details>
                <div className="inference-actions">
                  <Button
                    variant="secondary"
                    type="button"
                    onClick={() => {
                      void copyText(configuration).then(
                        () => setCopyStatus("Configuration copied"),
                        () =>
                          setCopyStatus(
                            "Select and copy the configuration text.",
                          ),
                      );
                    }}
                  >
                    <Copy size={15} /> Copy configuration
                  </Button>
                  <Button asChild>
                    <a
                      href={`data:application/yaml;charset=utf-8,${encodeURIComponent(configuration)}`}
                      download="config.yaml"
                    >
                      <Download size={15} /> Download config.yaml
                    </a>
                  </Button>
                  <span role="status">{copyStatus}</span>
                </div>
              </div>
            )}
            {url === connectedUrl ? (
              <details className="inference-advanced">
                <summary>Test connection</summary>
                {issuedGrant &&
                  coversSelection(issuedGrant.credential) &&
                  !testToken.trim() && (
                    <p>The newly issued inference token is ready to test.</p>
                  )}
                <label>
                  {currentToken && !testToken.trim()
                    ? "Different inference token (optional)"
                    : "Inference token"}
                  <input
                    type="password"
                    autoComplete="off"
                    value={testToken}
                    onChange={(event) => {
                      setTestToken(event.target.value);
                      setTestResult(null);
                    }}
                  />
                </label>
                <div className="inference-actions">
                  <Button
                    variant="secondary"
                    disabled={testing || !currentToken}
                    onClick={() => void check("models")}
                  >
                    Check token
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={testing || !currentToken}
                    onClick={() => void check("completion")}
                  >
                    Test reply
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={testing || !currentToken}
                    onClick={() => void check("stream")}
                  >
                    Test streaming
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={testing || !currentToken}
                    onClick={() => void check("tool")}
                  >
                    Test tool call
                  </Button>
                </div>
                {mcp && mcpEnabled && (
                  <div className="inference-actions">
                    <label>
                      MCP token
                      <input
                        type="password"
                        autoComplete="off"
                        value={mcpProbeToken}
                        onChange={(event) =>
                          setMcpProbeToken(event.target.value)
                        }
                      />
                    </label>
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={testing || !(mcpProbeToken || mcpToken).trim()}
                      onClick={() => void check("mcp")}
                    >
                      Test MCP tools
                    </Button>
                  </div>
                )}
                <p role="status">
                  {testResult?.scope === scope ? testResult.message : ""}
                </p>
              </details>
            ) : (
              <p>
                Open Settings at the selected station address to test the
                connection from your browser.
              </p>
            )}
          </>
        )}
      </div>
    </details>
  );
}
