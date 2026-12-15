import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import VideoSwap from "./VideoSwap";

vi.mock("../api", () => ({ api: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
function mount() {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={cache}>
      <MemoryRouter>
        <VideoSwap />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return cache;
}
it.each([false, true])(
  "uploads files and cancels an owned render (voice %s)",
  async (voice) => {
    const requests: Record<string, string>[] = [];
    let status = "";
    const item = () => ({
      run: {
        id: "run",
        created_at: "2026-01-01",
        parameters: requests[0],
        status,
      },
      output_id: null,
    });
    vi.mocked(api).mockImplementation(async (path, options) => {
      if (path === "/video-swap/capabilities") return { available: true };
      if (path.endsWith("/uploads")) {
        const file = (options?.body as FormData).get("file") as File;
        return { id: file.name, original_filename: file.name };
      }
      if (path === "/video-swap/runs" && options?.method === "POST") {
        requests.push(JSON.parse(String(options.body)));
        status = "queued";
        return item();
      }
      if (path === "/video-swap/runs") return status ? [item()] : [];
      if (path === "/runs/run/cancel") {
        status = "canceled";
        return {};
      }
      return {};
    });
    mount();
    const submit = screen.getByRole("button", {
      name: "Render MP4",
    }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    async function attach(label: string, name: string, type: string) {
      fireEvent.change(screen.getByLabelText(label), {
        target: { files: [new File(["fixture"], name, { type })] },
      });
      await screen.findByText(name);
    }
    await attach("Upload video", "film.mov", "video/quicktime");
    expect(submit.disabled).toBe(true);
    await attach("Upload portrait", "face.png", "image/png");
    if (voice) await attach("Upload voice sample", "sample.mp3", "audio/mpeg");
    await waitFor(() => expect(submit.disabled).toBe(false));
    fireEvent.click(submit);
    fireEvent.click(await screen.findByRole("button", { name: "Stop render" }));
    await screen.findByText("canceled");
    expect(requests).toEqual([
      {
        client_request_id: expect.any(String),
        video_artifact_id: "film.mov",
        image_artifact_id: "face.png",
        voice_artifact_id: voice ? "sample.mp3" : null,
      },
    ]);
  },
);
it("restores finished renders even if the native environment is offline", async () => {
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("capabilities")
      ? { available: false, reason: "Offline" }
      : [
          {
            run: {
              id: "run",
              status: "succeeded",
              parameters: { video_artifact_id: "input" },
              created_at: "2026-01-01",
            },
            output_id: "output",
          },
        ],
  );
  mount();
  expect(
    (await screen.findByLabelText("Rendered video")).getAttribute("src"),
  ).toBe("/api/artifacts/output/file");
  expect(screen.getByText("Open in Library").getAttribute("href")).toBe(
    "/library/output",
  );
  expect(screen.getByText("Download MP4").getAttribute("download")).toBe(
    "video-swap.mp4",
  );
});

it("keeps the playhead on a before and after comparison", async () => {
  vi.mocked(api).mockImplementation(async (path) =>
    path.endsWith("capabilities")
      ? { available: true }
      : [
          {
            run: {
              id: "run",
              status: "succeeded",
              parameters: { video_artifact_id: "input" },
              created_at: "2026-01-01",
            },
            output_id: "output",
          },
        ],
  );
  mount();
  const video = (await screen.findByLabelText(
    "Rendered video",
  )) as HTMLVideoElement;
  Object.defineProperties(video, {
    readyState: { value: 1 },
    duration: { value: 5 },
    pause: { value: vi.fn() },
  });
  video.currentTime = 2.5;
  fireEvent.click(screen.getByRole("button", { name: "Original" }));
  expect(video.getAttribute("src")).toBe("/api/artifacts/input/file");
  video.currentTime = 0;
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(2.5);
  fireEvent.click(screen.getByRole("button", { name: "Video Swap" }));
  expect(video.getAttribute("src")).toBe("/api/artifacts/output/file");
});
