import { useState } from "react";
import { Copy, Download } from "lucide-react";
import { api } from "../api";
import { Button } from "../components/ui/button";
import { copyText } from "../lib/clipboard";
import type { InferenceEndpoint } from "./InferenceSettings";

import {
  checkMcpConnection,
  hermesProfile,
  type ChatEndpoint,
} from "./inference-hermes";

export default function HermesSetup({
  urls,
  endpoints,
  canManage,
}: {
  urls: string[];
  endpoints: InferenceEndpoint[];
  canManage: boolean;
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
  const [testStatus, setTestStatus] = useState("");
  const [mcpToken, setMcpToken] = useState("");
  const [mcpProbeToken, setMcpProbeToken] = useState("");
  const [mcpStatus, setMcpStatus] = useState("");
  const [creating, setCreating] = useState(false);

  const connectedUrl = urls.find(
    (url) => new URL(url).origin === window.location.origin,
  );
  const url = urls.includes(address) ? address : (connectedUrl ?? urls[0]);
  const main = chat.find((item) => item.alias === model) ?? chat[0];
  const auxiliary = chat.find((item) => item.alias === fastModel) ?? main;
  const vision = chat.find(
    (item) => item.alias === visionModel && item.profile.vision,
  );
  const configuration =
    url && main && auxiliary
      ? hermesProfile(url, main, auxiliary, vision, mcp)
      : "";

  async function createLocalMcp() {
    if (!main || !canManage) return;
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
      kind === "mcp" ? mcpProbeToken || mcpToken : testToken
    ).trim();
    if (!url || !main || url !== connectedUrl || !token) return;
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
            max_tokens: Math.min(
              main.profile.max_output_tokens,
              kind === "tool" ? 128 : 24,
            ),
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
          error?.error?.message || `Connection returned HTTP ${probe.status}.`,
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
    <details className="inference-advanced">
      <summary>Connect Hermes Agent</summary>
      {!configuration ? (
        <p>
          Enable a chat endpoint and choose an available station address to
          export a local Hermes configuration.
        </p>
      ) : (
        <>
          <div className="form-grid">
            <label>
              Station address
              <select
                value={url}
                onChange={(event) => setAddress(event.target.value)}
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
                onChange={(event) => setModel(event.target.value)}
              >
                {chat.map((item) => (
                  <option value={item.alias} key={item.id}>
                    {item.name} · {item.alias}
                  </option>
                ))}
              </select>
            </label>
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
          <label className="inference-check">
            <input
              type="checkbox"
              checked={mcp}
              onChange={(event) => setMcp(event.target.checked)}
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
          {mcp && canManage && (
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
                Enable the MCP Server below. This token is limited to the
                selected local model and local media tools.
              </small>
            </>
          )}
          <ol>
            <li>
              Create a separate profile with{" "}
              <code>hermes profile create ai-station-local</code>.
            </li>
            <li>
              Save the configuration below as that profile's{" "}
              <code>config.yaml</code>. Put{" "}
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
            Use a token that includes every selected alias. AI Station keeps
            inference local. Hermes's other tools and services have their own
            network access.
          </p>
          <textarea
            className="inference-config"
            aria-label="Hermes profile configuration"
            readOnly
            value={configuration}
            onFocus={(event) => event.target.select()}
          />
          <div className="inference-actions">
            <Button
              variant="secondary"
              type="button"
              onClick={() => {
                void copyText(configuration).then(
                  () => setCopyStatus("Configuration copied"),
                  () =>
                    setCopyStatus("Select and copy the configuration text."),
                );
              }}
            >
              <Copy size={15} /> Copy configuration
            </Button>
            <Button asChild variant="secondary">
              <a
                href={`data:application/yaml;charset=utf-8,${encodeURIComponent(configuration)}`}
                download="config.yaml"
              >
                <Download size={15} /> Download
              </a>
            </Button>
            <span role="status">{copyStatus}</span>
          </div>
          {url === connectedUrl && (
            <details className="inference-advanced">
              <summary>Test connection</summary>
              <label>
                Inference token
                <input
                  type="password"
                  autoComplete="off"
                  value={testToken}
                  onChange={(event) => setTestToken(event.target.value)}
                />
              </label>
              <div className="inference-actions">
                <Button
                  variant="secondary"
                  disabled={testing || !testToken.trim()}
                  onClick={() => void check("models")}
                >
                  Check token
                </Button>
                <Button
                  variant="secondary"
                  disabled={testing || !testToken.trim()}
                  onClick={() => void check("completion")}
                >
                  Test reply
                </Button>
                <Button
                  variant="secondary"
                  disabled={testing || !testToken.trim()}
                  onClick={() => void check("stream")}
                >
                  Test streaming
                </Button>
                <Button
                  variant="secondary"
                  disabled={testing || !testToken.trim()}
                  onClick={() => void check("tool")}
                >
                  Test tool call
                </Button>
              </div>
              {mcp && (
                <div className="inference-actions">
                  <label>
                    MCP token
                    <input
                      type="password"
                      autoComplete="off"
                      value={mcpProbeToken}
                      onChange={(event) => setMcpProbeToken(event.target.value)}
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
              <p role="status">{testStatus}</p>
            </details>
          )}
        </>
      )}
    </details>
  );
}
