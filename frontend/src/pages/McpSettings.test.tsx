import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { copyText } from "../lib/clipboard";
import Settings from "./Settings";

vi.mock("../lib/clipboard", () => ({
  copyText: vi.fn().mockResolvedValue(undefined),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

function renderSettings() {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <MemoryRouter initialEntries={["/settings/integrations"]}>
        <Routes>
          <Route path="/settings/:section" element={<Settings />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("creates a scoped integration and shows its token once in Settings", async () => {
  const settings = {
    enabled: true,
    operational: true,
    can_set_enabled: true,
    credential_management_available: true,
    endpoint: "http://127.0.0.1:8765/mcp",
    private_https_endpoints: ["https://fixture.private.ts.net:443/mcp"],
    transport: "streamable-http",
    capabilities: ["text", "images", "research", "personal_memory"],
    profile_capabilities: {
      "chat-first": ["text", "images"],
      extended: ["text", "images", "research"],
    },
    credentials: [] as Record<string, unknown>[],
    recent_requests: {} as Record<string, unknown>,
  };
  const credential = {
    id: "fixture-id",
    name: "Fixture client",
    profile: "custom",
    capabilities: ["text", "images", "personal_memory"],
    owner_id: null,
    expires_at: null,
    revoked_at: null,
    updated_at: "2026-11-28T00:00:00Z",
  };
  let request: unknown;
  vi.stubGlobal("location", { origin: "https://fixture.private.ts.net" });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      if (path === "/api/mcp/credentials" && init?.method === "POST") {
        request = JSON.parse(String(init.body));
        settings.credentials = [credential];
        return {
          ok: true,
          json: async () => ({ credential, token: "fixture-grant-once" }),
        };
      }
      return {
        ok: true,
        json: async () => (path === "/api/mcp/settings" ? { ...settings } : []),
      };
    }),
  );
  renderSettings();
  await screen.findByRole("heading", { name: "MCP Server" });
  const endpoint = (await screen.findByLabelText(
    "Endpoint",
  )) as HTMLSelectElement;
  expect(endpoint.value).toBe(settings.private_https_endpoints[0]);
  fireEvent.change(endpoint, { target: { value: settings.endpoint } });
  expect(endpoint.value).toBe(settings.endpoint);
  fireEvent.change(await screen.findByLabelText("Integration name"), {
    target: { value: "Fixture client" },
  });
  const profile = screen.getByLabelText("Tool profile");
  expect(screen.getByText("Grants Text, Images")).toBeTruthy();
  fireEvent.change(profile, { target: { value: "extended" } });
  expect(screen.getByText("Grants Text, Images, Research")).toBeTruthy();
  expect(screen.queryByLabelText("Personal memory")).toBeNull();
  fireEvent.change(profile, {
    target: { value: "custom" },
  });
  expect(screen.queryByText("Grants Text, Images, Research")).toBeNull();
  fireEvent.click(screen.getByLabelText("Images"));
  const memory = screen.getByRole("checkbox", { name: "Personal memory" });
  expect((memory as HTMLInputElement).checked).toBe(false);
  fireEvent.click(memory);
  fireEvent.click(screen.getByRole("button", { name: "Create credential" }));
  await screen.findByText("fixture-grant-once");
  expect(request).toEqual({
    name: "Fixture client",
    profile: "custom",
    capabilities: ["text", "images", "personal_memory"],
  });
  const clients = screen.getByLabelText("MCP client");
  const examples = [
    [
      "Hermes Agent",
      /config\.yaml/,
      'Authorization: "Bearer ${AI_STATION_MCP_TOKEN}"',
    ],
    ["Codex", /config\.toml/, 'bearer_token_env_var = "AI_STATION_MCP_TOKEN"'],
    [
      "Claude Code",
      /\.mcp\.json/,
      '"Authorization": "Bearer ${AI_STATION_MCP_TOKEN}"',
    ],
    [
      "Generic HTTP",
      /client's credential store/,
      "Authorization: Bearer <token from credential store>",
    ],
  ] as const;
  for (const [index, [client, guidance, placeholder]] of examples.entries()) {
    fireEvent.change(clients, { target: { value: client } });
    expect(screen.getByText(guidance)).toBeTruthy();
    expect(screen.queryByText("Configuration copied")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy configuration" }));
    await screen.findByText("Configuration copied");
    const [copied] = vi.mocked(copyText).mock.calls[index];
    expect(copied).toContain(settings.endpoint);
    expect(copied).toContain(placeholder);
    expect(copied).not.toContain("fixture-grant-once");
  }
  fireEvent.click(screen.getByRole("button", { name: "Dismiss token" }));
  expect(screen.queryByText("fixture-grant-once")).toBeNull();
  await screen.findByRole("button", { name: "Rotate Fixture client" });
  expect(screen.getByText("No recent authenticated MCP request")).toBeTruthy();
  settings.recent_requests[credential.id] = {
    responded_at: "2026-11-28T00:15:00Z",
    http_status: 413,
    request_id: "synthetic-correlation-id",
    surface: "protocol",
  };
  fireEvent.click(screen.getByRole("button", { name: "Refresh diagnostics" }));
  await screen.findByText(/HTTP 413/);
  expect(screen.getByText("synthetic-correlation-id")).toBeTruthy();

  settings.recent_requests[credential.id] = {
    responded_at: "2026-11-28T00:16:00Z",
    http_status: 200,
    request_id: "synthetic-tool-correlation-id",
    surface: "protocol",
    tool_name: "chat",
    tool_status_code: 422,
  };
  fireEvent.click(screen.getByRole("button", { name: "Refresh diagnostics" }));
  await screen.findByText(/HTTP 200 · chat error 422/);
  expect(screen.getByText("synthetic-tool-correlation-id")).toBeTruthy();

  settings.credentials = [{ ...credential, requires_rotation: true }];
  settings.recent_requests = {};
  fireEvent.click(screen.getByRole("button", { name: "Refresh diagnostics" }));
  await screen.findByText("Rotate token to reconnect");
  expect(
    screen.getByRole("button", { name: "Rotate Fixture client" }),
  ).toBeTruthy();
  expect(screen.queryByText("synthetic-tool-correlation-id")).toBeNull();
});

it("reports whether the selected endpoint is available for client setup", async () => {
  const current = "https://current.fixture.ts.net:443/mcp";
  const other = "https://other.fixture.ts.net/mcp";
  const local = "http://127.0.0.1:8765/mcp";
  let privateAvailable = false;
  vi.stubGlobal("location", { origin: "https://current.fixture.ts.net" });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => ({
      ok: true,
      json: async () =>
        path === "/api/mcp/settings"
          ? {
              enabled: true,
              operational: privateAvailable,
              can_set_enabled: true,
              credential_management_available: true,
              endpoint: local,
              loopback_endpoint_available: true,
              loopback_operational: true,
              private_https_endpoints: [current, other],
              transport: "streamable-http",
              capabilities: ["text"],
              credentials: [],
            }
          : [],
    })),
  );
  renderSettings();
  const endpoints = (await screen.findByLabelText(
    "Endpoint",
  )) as HTMLSelectElement;
  expect(endpoints.value).toBe(current);
  expect(
    screen.getByText("Private HTTPS is unavailable at this address."),
  ).toBeTruthy();
  fireEvent.change(endpoints, { target: { value: local } });
  expect(
    screen.getByText("Available for clients running on this station."),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Copy configuration" }));
  await screen.findByText("Configuration copied");
  expect(vi.mocked(copyText).mock.lastCall?.[0]).toContain(local);
  expect(
    screen.getByText(/Merge the ai_station entry into mcp_servers/),
  ).toBeTruthy();

  fireEvent.change(endpoints, { target: { value: other } });
  expect(
    screen.getByText(
      "Open Settings at this private HTTPS address to verify access.",
    ),
  ).toBeTruthy();
  expect(screen.queryByText("Configuration copied")).toBeNull();
  fireEvent.change(endpoints, { target: { value: current } });
  privateAvailable = true;
  fireEvent.click(screen.getByRole("button", { name: "Refresh diagnostics" }));
  await screen.findByText("Private HTTPS is available at this address.");
});

it("guides an operator to private HTTPS when no MCP endpoint is available", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => ({
      ok: true,
      json: async () =>
        path === "/api/mcp/settings"
          ? {
              enabled: true,
              operational: false,
              can_set_enabled: true,
              credential_management_available: true,
              endpoint: "http://127.0.0.1:8765/mcp",
              loopback_endpoint_available: false,
              private_https_endpoints: [],
              transport: "streamable-http",
              capabilities: ["text"],
              credentials: [],
            }
          : [],
    })),
  );
  renderSettings();
  const configure = await screen.findByRole("link", {
    name: "Configure private HTTPS",
  });
  expect(configure.getAttribute("href")).toBe("/settings/access");
  expect(
    screen.queryByRole("button", { name: "Copy configuration" }),
  ).toBeNull();
  expect(screen.queryByLabelText("Endpoint")).toBeNull();
});
