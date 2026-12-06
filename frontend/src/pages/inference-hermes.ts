import type { InferenceEndpoint } from "./InferenceSettings";

export type ChatEndpoint = InferenceEndpoint & {
  profile: Extract<InferenceEndpoint["profile"], { kind: "chat" }>;
};

export function hermesProfile(
  url: string,
  main: ChatEndpoint,
  auxiliary: ChatEndpoint,
  vision: ChatEndpoint | undefined,
  includeMcp: boolean,
) {
  const localModel = (endpoint: ChatEndpoint) => ({
    provider: "custom",
    model: endpoint.alias,
    base_url: url,
    api_key: "${AI_STATION_INFERENCE_TOKEN}",
    timeout: Math.max(
      endpoint.queue.wait_seconds + endpoint.queue.inference_seconds + 15,
      60,
    ),
  });
  const primary = localModel(main);
  return JSON.stringify(
    {
      model: {
        provider: primary.provider,
        default: primary.model,
        base_url: primary.base_url,
        api_key: primary.api_key,
        context_length: main.profile.context_size,
        streaming: true,
      },
      providers: {
        custom: {
          models: {
            [main.alias]: {
              timeout_seconds: primary.timeout,
              stale_timeout_seconds: primary.timeout,
            },
          },
        },
      },
      fallback_providers: [],
      auxiliary: {
        compression: localModel(auxiliary),
        title_generation: { ...localModel(auxiliary), enabled: false },
        background_review: { ...localModel(auxiliary), enabled: false },
        session_search: localModel(auxiliary),
        // Keep the installed Hermes vision helper on the configured station.
        // A text-only endpoint rejects image requests with a capability error.
        vision: localModel(vision ?? main),
      },
      compression: { enabled: true },
      platform_toolsets: { cli: includeMcp ? ["mcp-ai_station"] : [] },
      ...(includeMcp
        ? {
            mcp_servers: {
              ai_station: {
                url: url.replace(/\/v1$/, "/mcp"),
                headers: { Authorization: "Bearer ${AI_STATION_MCP_TOKEN}" },
              },
            },
          }
        : {}),
    },
    null,
    2,
  );
}

export async function checkMcpConnection(baseUrl: string, token: string) {
  const url = baseUrl.replace(/\/v1$/, "/mcp");
  const headers = {
    Authorization: `Bearer ${token}`,
    Accept: "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
  };
  async function rpc(method: string, id?: number, params?: object) {
    const result = await fetch(url, {
      method: "POST",
      headers,
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
      body: JSON.stringify({ jsonrpc: "2.0", method, id, params }),
    });
    if (!result.ok)
      throw new Error(
        `MCP returned HTTP ${result.status}. Check the server and token.`,
      );
    if (id == null) return;
    const frames = result.headers
      .get("content-type")
      ?.includes("text/event-stream")
      ? (await result.text())
          .split("\n")
          .filter((line) => line.startsWith("data:"))
          .map((line) => JSON.parse(line.slice(5)))
      : [await result.json()];
    const reply = frames.find((entry) => entry?.id === id);
    if (!reply?.result || reply.error)
      throw new Error("MCP did not complete the connection check.");
    return reply.result;
  }
  await rpc("initialize", 1, {
    protocolVersion: "2025-11-25",
    capabilities: {},
    clientInfo: { name: "AI Station connection check", version: "1" },
  });
  await rpc("notifications/initialized");
  const available = await rpc("tools/list", 2);
  if (!available?.tools?.some((tool: { name: string }) => tool.name === "chat"))
    throw new Error("The MCP token cannot open the chat tool.");
  const check = await rpc("tools/call", 3, {
    name: "get_capabilities",
    arguments: {},
  });
  if (check?.isError)
    throw new Error("MCP could not inspect the token's capabilities.");
}
