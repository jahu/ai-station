import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useReplyStream, withReplay } from "./useReplyStream";
import { clearPrivateBrowserState } from "../lib/account-storage";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const reply = {
  id: "answer",
  role: "assistant",
  run_id: "child",
  content: "A",
  metadata: { partial: true, reasoning_text: "" },
};

function open() {
  vi.useFakeTimers();
  const cache = new QueryClient();
  const invalidate = vi.spyOn(cache, "invalidateQueries");
  class Source extends EventTarget {
    onmessage?: (event: MessageEvent) => void;
    close = vi.fn();
    send(sequence: number, text: string, event_type = "chat.delta") {
      this.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            run_id: "child",
            sequence,
            event_type,
            payload: { message_id: "answer", text },
          }),
        }),
      );
    }
    end(data = "{}") {
      this.dispatchEvent(new MessageEvent("end", { data }));
    }
  }
  const source = new Source();
  vi.stubGlobal(
    "EventSource",
    class {
      constructor() {
        return source;
      }
    },
  );
  const hook = renderHook(
    (run: string) => useReplyStream("conversation", run),
    {
      initialProps: "child",
      wrapper: ({ children }) => (
        <QueryClientProvider client={cache}>{children}</QueryClientProvider>
      ),
    },
  );
  return { source, invalidate, ...hook };
}

it("replays reasoning and text over a partial snapshot without a GET per event or duplicate prefixes", () => {
  const { source, invalidate, result } = open();
  act(() => {
    source.send(1, "thinking", "chat.reasoning_delta");
    source.send(2, "A");
    source.send(2, "A");
    for (let i = 3; i < 103; i++) source.send(i, "🐢");
    vi.advanceTimersByTime(40);
  });
  const expected = "A" + "🐢".repeat(100);
  const merged = withReplay(reply, result.current);
  expect(merged.content).toBe(expected);
  expect(merged.metadata.reasoning_text).toBe("thinking");
  expect(invalidate).not.toHaveBeenCalled();
  expect(
    withReplay({ ...reply, content: "different" }, result.current).content,
  ).toBe("different");
  expect(
    withReplay({ ...reply, content: expected + "!" }, result.current).content,
  ).toBe(expected + "!");
  for (const other of [
    { ...reply, id: "hidden" },
    { ...reply, run_id: "root" },
    { ...reply, role: "user" },
    { ...reply, metadata: { partial: false } },
  ])
    expect(withReplay(other, result.current)).toBe(other);
  act(() => source.end());
  expect(invalidate).toHaveBeenCalledTimes(2);
  expect(source.close).toHaveBeenCalled();
});

it("coalesces status bursts and refreshes immediately at controller handoff", () => {
  const { source, invalidate } = open();
  act(() => {
    for (let i = 1; i <= 30; i++) source.send(i, "", "run.status");
    vi.advanceTimersByTime(100);
  });
  expect(invalidate).toHaveBeenCalledTimes(1);
  act(() => source.send(31, "", "assistant.reply_queued"));
  expect(invalidate).toHaveBeenLastCalledWith(
    { queryKey: ["conversation", "conversation"] },
    { cancelRefetch: true },
  );
});

it.each([
  [3, "C"],
  [2, "[redacted]"],
] as const)(
  "falls back to snapshots on an incomplete or redacted log",
  (sequence, text) => {
    const { source, result } = open();
    act(() => {
      source.send(1, "A");
      source.send(sequence, text);
      source.send(sequence + 1, "tail");
      vi.advanceTimersByTime(40);
    });
    expect(withReplay(reply, result.current).content).toBe("A");
  },
);

it("drops a pending frame and closes the stream on device revocation", () => {
  const { source, result, invalidate } = open();
  const expired = vi.fn();
  window.addEventListener("ai-station:session-expired", expired, {
    once: true,
  });
  act(() => {
    source.send(1, "AB");
    source.end('{"authentication_required":true}');
    vi.advanceTimersByTime(100);
  });
  expect(expired).toHaveBeenCalledOnce();
  expect(result.current).toBeUndefined();
  expect(invalidate).not.toHaveBeenCalled();
});

it("ignores callbacks after an account switch", () => {
  const { source, result, invalidate } = open();
  act(() => {
    source.send(1, "AB");
    clearPrivateBrowserState();
    source.send(2, "C");
    source.end();
    vi.advanceTimersByTime(100);
  });
  expect(result.current).toBeUndefined();
  expect(invalidate).not.toHaveBeenCalled();
  expect(source.close).toHaveBeenCalled();
});
