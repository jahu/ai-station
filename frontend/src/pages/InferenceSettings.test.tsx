import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import InferenceSettings, { type InferenceEndpoint } from "./InferenceSettings";
import { checkMcpConnection, hermesProfile } from "./inference-hermes";

const settings = {
  enabled: true,
  can_manage_endpoints: true,
  loopback_base_url: "http://127.0.0.1:8765/v1",
  private_base_urls: [],
  endpoints: [],
  credentials: [],
  requests: [],
};

const create = (
  profile?: Partial<Extract<InferenceEndpoint["profile"], { kind: "chat" }>>,
) => ({
  id: "endpoint",
  alias: "test-local",
  name: "Local model",
  model_definition_id: "definition",
  enabled: true,
  revision: 1,
  queue: { depth: 4, wait_seconds: 90, inference_seconds: 180 },
  profile: {
    kind: "chat" as const,
    context_size: 8192,
    max_output_tokens: 1024,
    execution: "cuda" as const,
    cache_type: "q8_0" as const,
    device_identities: [],
    placement: "dynamic" as const,
    priority: "interactive" as const,
    residency: "ordinary" as const,
    idle_timeout_seconds: 300,
    vision: false,
    local_only: true as const,
    ...profile,
  },
});

describe("Managed inference Settings", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows a primary gateway action and keeps Hermes export unavailable while it is off", async () => {
    let enabled = false;
    const fetch = vi.fn(async (path: string, init?: RequestInit) => {
      if (path.endsWith("/inference/settings") && init?.method === "PUT") {
        expect(JSON.parse(String(init.body))).toEqual({ enabled: true });
        enabled = true;
        return Response.json({ enabled });
      }
      return Response.json({ ...settings, enabled, endpoints: [create()] });
    });
    vi.stubGlobal("fetch", fetch);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <InferenceSettings />
      </QueryClientProvider>,
    );

    const enable = await screen.findByRole("button", {
      name: "Enable gateway",
    });
    fireEvent.click(screen.getByText("Connect Hermes Agent"));
    expect(
      screen.getByText(/Hermes cannot use a model or test a token/),
    ).toBeTruthy();
    expect(
      screen.queryByRole("link", { name: "Download config.yaml" }),
    ).toBeNull();

    fireEvent.click(enable);
    await screen.findByText("Gateway on");
    expect(
      screen.getByRole("button", { name: "Disable gateway" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "Download config.yaml" }),
    ).toBeTruthy();
  });

  it("explains gateway access to a member who cannot enable it", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          ...settings,
          enabled: false,
          can_manage_endpoints: false,
        }),
      ),
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <InferenceSettings />
      </QueryClientProvider>,
    );
    expect(
      await screen.findByText(
        /Ask a station administrator to enable the gateway/,
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Enable gateway" })).toBeNull();
    fireEvent.click(screen.getByText("Connect Hermes Agent"));
    expect(
      screen.getByText(/administrator must enable the gateway/),
    ).toBeTruthy();
  });

  it("issues a token for the selected Hermes aliases and enables optional MCP in place", async () => {
    let mcpEnabled = false;
    const endpoints = [
      create(),
      { ...create(), id: "auxiliary", alias: "local-fast" },
      { ...create(), id: "unselected", alias: "unselected" },
    ];
    const fetch = vi.fn(async (path: string, init?: RequestInit) => {
      if (path.endsWith("/mcp/settings")) {
        if (init?.method === "PUT") {
          expect(JSON.parse(String(init.body))).toEqual({ enabled: true });
          mcpEnabled = true;
        }
        return Response.json({ enabled: mcpEnabled, can_set_enabled: true });
      }
      if (path.endsWith("/inference/credentials")) {
        const { name, endpoint_ids } = JSON.parse(String(init?.body));
        expect(name).toBe("Hermes · test-local");
        expect(endpoint_ids).toEqual(["endpoint", "auxiliary"]);
        return Response.json({
          token: "fixture-token",
          credential: { endpoint_ids, updated_at: "fixture" },
        });
      }
      return Response.json({ ...settings, endpoints });
    });
    vi.stubGlobal("fetch", fetch);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <InferenceSettings />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByText("Connect Hermes Agent"));
    fireEvent.click(screen.getByText("Auxiliary models"));
    fireEvent.change(screen.getByLabelText("Auxiliary text"), {
      target: { value: "local-fast" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Create Hermes inference token" }),
    );
    expect(
      (await screen.findByLabelText<HTMLInputElement>("New inference token"))
        .value,
    ).toBe("fixture-token");
    fireEvent.click(screen.getByLabelText(/Connect the AI Station MCP Server/));
    expect(
      screen.queryByRole("link", { name: "Download config.yaml" }),
    ).toBeNull();
    fireEvent.click(
      await screen.findByRole("button", { name: "Enable MCP server" }),
    );
    await screen.findByRole("button", {
      name: "Create strict local MCP token",
    });
    expect(
      screen.getByRole("link", { name: "Download config.yaml" }),
    ).toBeTruthy();
  });

  it("opens the endpoint editor with Hermes-specific context and output defaults", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json(settings)),
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <InferenceSettings />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByText("Connect Hermes Agent"));
    fireEvent.click(screen.getByRole("button", { name: "New chat endpoint" }));

    expect(document.activeElement).toBe(screen.getByLabelText("Display name"));
    expect(
      screen.getByLabelText<HTMLInputElement>("Context window").value,
    ).toBe("65536");
    expect(
      screen.getByLabelText<HTMLInputElement>("Maximum output tokens").value,
    ).toBe("4096");
    expect(screen.getByLabelText<HTMLSelectElement>("KV cache").value).toBe(
      "q8_0",
    );
  });

  it("uses stable identities for arbitrary detected GPUs and suggests a stable alias", async () => {
    const fetch = vi.fn(async (path: string, init?: RequestInit) => {
      if (path.includes("/inference/models"))
        return Response.json({
          models: [
            {
              id: "definition",
              name: "Installed local model",
              size_bytes: 4096,
              cpu: null,
              vision: false,
            },
          ],
        });
      if (path.includes("/system/hardware"))
        return Response.json({
          gpus: [
            {
              index: 4,
              uuid: "GPU-four",
              name: "Device A",
              memory_total_mib: 7680,
            },
            {
              index: 17,
              uuid: "GPU-seventeen",
              name: "Device B",
              memory_total_mib: 14000,
            },
            {
              index: 38,
              uuid: "GPU-thirty-eight",
              name: "Device C",
              memory_total_mib: 32000,
            },
          ],
        });
      if (path.endsWith("/inference/endpoints") && init?.method === "POST")
        return Response.json(create());
      return Response.json(settings);
    });
    vi.stubGlobal("fetch", fetch);
    render(
      <QueryClientProvider
        client={
          new QueryClient({ defaultOptions: { queries: { retry: false } } })
        }
      >
        <InferenceSettings />
      </QueryClientProvider>,
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "New endpoint" }),
    );
    fireEvent.change(screen.getByLabelText("Display name"), {
      target: { value: "Hermes Local" },
    });
    expect(screen.getByLabelText<HTMLInputElement>("API alias").value).toBe(
      "hermes-local",
    );
    await screen.findByRole("option", { name: /Installed local model/ });
    fireEvent.change(screen.getByLabelText("Installed model"), {
      target: { value: "definition" },
    });
    fireEvent.click(screen.getByText("Context, devices and queue"));
    fireEvent.click(await screen.findByLabelText(/Device B.*GPU 17/));
    fireEvent.change(screen.getByLabelText("Device policy"), {
      target: { value: "reserved" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save endpoint" }));
    await waitFor(() => {
      const call = fetch.mock.calls.find(
        ([path, init]) =>
          path.endsWith("/inference/endpoints") && init?.method === "POST",
      );
      expect(call).toBeDefined();
      const request = JSON.parse(String(call?.[1]?.body));
      expect(request.alias).toBe("hermes-local");
      expect(request.profile.device_identities).toEqual(["GPU-seventeen"]);
      expect(request.profile.placement).toBe("reserved");
    });
  });

  it("exports separate local inference and MCP credentials and no fallback provider", () => {
    const main = create();
    const vision = { ...create({ vision: true }), alias: "local-vision" };
    const generated = JSON.parse(
      hermesProfile(
        "https://station.example.ts.net/v1",
        main,
        main,
        vision,
        true,
      ),
    );
    expect(generated.model).toMatchObject({
      provider: "custom",
      default: "test-local",
      api_key: "${AI_STATION_INFERENCE_TOKEN}",
      context_length: 8192,
    });
    expect(generated.auxiliary.vision.model).toBe("local-vision");
    expect(generated.auxiliary.compression.base_url).toBe(
      generated.model.base_url,
    );
    const requestDeadline =
      main.queue.wait_seconds + main.queue.inference_seconds + 15;
    expect(generated.providers.custom.models[main.alias]).toEqual({
      timeout_seconds: requestDeadline,
      stale_timeout_seconds: requestDeadline,
    });
    expect(generated.fallback_providers).toEqual([]);
    expect(generated.mcp_servers.ai_station.headers.Authorization).toBe(
      "Bearer ${AI_STATION_MCP_TOKEN}",
    );
    expect(generated.mcp_servers.ai_station.url).toBe(
      "https://station.example.ts.net/mcp",
    );
  });
});

it("verifies MCP discovery and actual scoped tool invocation over SSE", async () => {
  const requests: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body));
      requests.push(request.method);
      expect(new Headers(init.headers).get("Authorization")).toBe(
        "Bearer fixture-token",
      );
      if (request.method === "notifications/initialized")
        return new Response(null, { status: 202 });
      const result =
        request.method === "initialize"
          ? {}
          : request.method === "tools/list"
            ? { tools: [{ name: "chat" }] }
            : { isError: false, structuredContent: { capabilities: ["text"] } };
      return new Response(
        `data: ${JSON.stringify({ jsonrpc: "2.0", id: request.id, result })}\n\n`,
        {
          headers: { "Content-Type": "text/event-stream" },
        },
      );
    }),
  );
  try {
    await checkMcpConnection("http://127.0.0.1:8765/v1", "fixture-token");
    expect(requests).toEqual([
      "initialize",
      "notifications/initialized",
      "tools/list",
      "tools/call",
    ]);
  } finally {
    vi.unstubAllGlobals();
  }
});
