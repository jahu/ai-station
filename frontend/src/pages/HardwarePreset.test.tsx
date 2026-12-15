import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import HardwarePreset from "./HardwarePreset";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("reviews one immutable set, resets consent on profile change and tracks the queued jobs", async () => {
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/latest")) return Response.json(null);
      if (init?.method === "POST") {
        writes.push(JSON.parse(String(init.body)));
        return Response.json({
          id: "batch",
          profile: "8-16",
          finished: false,
          jobs: [{ area: "Chat engine", run_id: "run", status: "queued" }],
        });
      }
      const small = url.includes("8-16");
      return Response.json({
        profile: small ? "8-16" : "2x12-32",
        profiles: ["8-16", "16+12-32", "2x12-32"],
        recommended: "2x12-32",
        can_install: true,
        manifest_sha256: small ? "b" : "a",
        download_bytes: 1024,
        free_bytes: 90000,
        required_bytes: 2000,
        items: [
          {
            area: "Chat engine",
            name: "Local engine",
            state: "install",
            licenses: [{ name: "MIT", url: "https://example.org" }],
          },
          ...(small
            ? []
            : [
                {
                  area: "Chat & orchestration",
                  model_role: "chat",
                  name: "Large chat model",
                  state: "ready",
                  gpus: [2, 0],
                  context_size: 8192,
                },
                {
                  area: "Avatar language model",
                  model_role: "talk",
                  name: "Small avatar model",
                  state: "ready",
                },
                {
                  area: "Continuous video",
                  name: "Video",
                  workload: true,
                  state: "install",
                },
              ]),
          { area: "Memory", state: "ready", reason: "Already installed" },
        ],
      });
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <HardwarePreset />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText("Review hardware presets"));
  const install = await screen.findByText("Install recommended set");
  expect(
    screen.getByRole("option", { name: /2 × 12 GiB VRAM · 32 GiB RAM/ }),
  ).toBeTruthy();
  expect(
    screen.getByRole("option", { name: /16 \+ 12 GiB VRAM/ }),
  ).toBeTruthy();
  expect(screen.getByText(/Split across GPUs 2 \+ 0/)).toBeTruthy();
  expect(screen.getByText("Small avatar model")).toBeTruthy();
  const disabled = () =>
    (install.closest("button") as HTMLButtonElement).disabled;
  expect(disabled()).toBe(true);
  fireEvent.click(screen.getByLabelText(/I accept the licenses/));
  expect(disabled()).toBe(true);
  fireEvent.click(screen.getByLabelText(/I accept repeated CPU/));
  expect(disabled()).toBe(false);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "8-16" } });
  await screen.findByText(/1 to install/);
  expect(screen.queryByText("Small avatar model")).toBeNull();
  expect(
    (screen.getByLabelText(/I accept the licenses/) as HTMLInputElement)
      .checked,
  ).toBe(false);
  expect(writes).toEqual([]);
  fireEvent.click(screen.getByLabelText(/I accept the licenses/));
  fireEvent.click(screen.getByText("Install recommended set"));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({
    profile: "8-16",
    manifest_sha256: "b",
    license_accepted: true,
    workload_accepted: false,
  });
  expect(
    (await screen.findByText(/Chat engine · queued/)).getAttribute("href"),
  ).toBe("/runs/run");
});
