import { useLayoutEffect, useRef, useState, type UIEvent } from "react";

// Follow a new turn only as far as the start of its answer. Sources and later
// tokens can grow below it. A deliberate scroll gives the reader control.
export function useTranscriptPosition(conversation: string, turn?: string) {
  const viewport = useRef<HTMLElement>(null);
  const answer = useRef<HTMLDivElement>(null);
  const follow = useRef<"start" | "end" | "manual">("start");
  const expected = useRef(0);
  const [readingEarlier, setReadingEarlier] = useState(false);

  function position() {
    const panel = viewport.current;
    if (!panel) return;
    if (follow.current !== "manual") {
      const start = answer.current;
      const limit =
        follow.current === "start" && start
          ? start.getBoundingClientRect().top -
            panel.getBoundingClientRect().top +
            panel.scrollTop -
            16
          : panel.scrollHeight;
      panel.scrollTop = Math.min(
        panel.scrollHeight - panel.clientHeight,
        Math.max(0, limit),
      );
      expected.current = panel.scrollTop;
    }
    setReadingEarlier(
      panel.scrollHeight - panel.clientHeight - panel.scrollTop > 80,
    );
  }

  useLayoutEffect(() => {
    follow.current = "start";
    position();
    const panel = viewport.current;
    if (!panel || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(position);
    observer.observe(panel);
    const list = panel.querySelector(".chat-messages");
    if (list) observer.observe(list);
    return () => observer.disconnect();
  }, [conversation, turn]);

  function onScroll(event: UIEvent<HTMLElement>) {
    const panel = event.currentTarget;
    const remaining = panel.scrollHeight - panel.clientHeight - panel.scrollTop;
    if (Math.abs(panel.scrollTop - expected.current) > 1)
      follow.current = remaining <= 1 ? "end" : "manual";
    setReadingEarlier(remaining > 80);
  }

  function jump() {
    follow.current = "end";
    position();
  }

  return { viewport, answer, onScroll, jump, readingEarlier };
}
