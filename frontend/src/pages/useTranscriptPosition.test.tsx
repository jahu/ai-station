import { cleanup, fireEvent, render, act } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useTranscriptPosition } from "./useTranscriptPosition";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function Transcript({ id }: { id: string }) {
  const { viewport, onScroll, answer, jump, readingEarlier } =
    useTranscriptPosition("chat", id);
  return (
    <section ref={viewport} onScroll={onScroll}>
      <div className="chat-messages">
        <div ref={answer}>First line</div>
      </div>
      {readingEarlier && <button onClick={jump}>Jump</button>}
    </section>
  );
}

it("keeps the first line visible as tokens and source cards arrive, respects scrolling and resets on the next turn", () => {
  let resize = () => {};
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        resize = callback;
      }
      observe() {}
      disconnect() {}
    },
  );
  const { container, getByText, rerender } = render(<Transcript id="one" />);
  const panel = container.querySelector("section")!;
  let height = 840;
  Object.defineProperties(panel, {
    scrollHeight: { get: () => height },
    clientHeight: { value: 400 },
  });
  vi.spyOn(getByText("First line"), "getBoundingClientRect").mockImplementation(
    () => ({ top: 720 - panel.scrollTop }) as DOMRect,
  );
  act(resize);
  expect(panel.scrollTop).toBe(440);
  height = 1700;
  act(resize);
  expect(panel.scrollTop).toBe(704);
  fireEvent.scroll(panel);
  height = 2300;
  act(resize);
  expect(panel.scrollTop).toBe(704);
  panel.scrollTop = 850;
  fireEvent.scroll(panel);
  act(resize);
  expect(panel.scrollTop).toBe(850);
  fireEvent.click(getByText("Jump"));
  expect(panel.scrollTop).toBe(1900);
  height += 100;
  act(resize);
  expect(panel.scrollTop).toBe(2000);
  rerender(<Transcript id="two" />);
  expect(panel.scrollTop).toBe(704);
});
