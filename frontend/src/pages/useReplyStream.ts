import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { streamNeedsAuthentication } from "../api";
import { accountEpoch } from "../lib/account-storage";

type Replay = {
  runId: string;
  epoch: number;
  messageId: string;
  content: string;
  reasoning: string;
};

type Reply = {
  id: string;
  run_id: string | null;
  role: string;
  content: string;
  metadata: { partial?: boolean; reasoning_text?: string };
};

// Replay starts at sequence one, including when opening an existing turn.
// Never append to an HTTP snapshot: it may already include some of the events.
export function withReplay<T extends Reply>(message: T, replay?: Replay): T {
  if (
    !replay ||
    message.role !== "assistant" ||
    !message.metadata.partial ||
    message.run_id !== replay.runId ||
    message.id !== replay.messageId
  )
    return message;
  const { content, reasoning } = replay;
  const previous = message.metadata.reasoning_text ?? "";
  const longer =
    content.length > message.content.length &&
    content.startsWith(message.content);
  const thinking =
    reasoning.length > previous.length && reasoning.startsWith(previous);
  if (!longer && !thinking) return message;
  return {
    ...message,
    content: longer ? content : message.content,
    metadata: thinking
      ? { ...message.metadata, reasoning_text: reasoning }
      : message.metadata,
  };
}

export function useReplyStream(id: string, runId?: string) {
  const cache = useQueryClient();
  const [replay, setReplay] = useState<Replay>();
  const epoch = accountEpoch();
  useEffect(() => {
    if (!runId) return;
    const source = new EventSource(`/api/runs/${runId}/stream`);
    let closed = false;
    let timer: number | undefined;
    let frame: number | undefined;
    let cursor = 0;
    let valid = true;
    const buffer: Replay = {
      runId,
      epoch,
      messageId: "",
      content: "",
      reasoning: "",
    };
    const close = () => {
      closed = true;
      window.clearTimeout(timer);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      source.close();
    };
    const current = () => !closed && epoch === accountEpoch();
    const refresh = (force = false) => {
      window.clearTimeout(timer);
      timer = undefined;
      if (!current()) return;
      void cache.invalidateQueries(
        { queryKey: ["conversation", id] },
        { cancelRefetch: force },
      );
    };
    const schedule = () => {
      if (timer === undefined) timer = window.setTimeout(refresh, 80);
    };
    source.onmessage = (event) => {
      if (!current()) return close();
      let row;
      try {
        row = JSON.parse(event.data);
      } catch {
        valid = false;
        return schedule();
      }
      if (row?.run_id !== runId || !Number.isSafeInteger(row.sequence)) {
        valid = false;
        return schedule();
      }
      if (row.sequence <= cursor) return;
      if (row.sequence !== cursor + 1) valid = false;
      cursor = row.sequence;
      if (row.event_type === "assistant.reply_queued") return refresh(true);
      const reasoning = row.event_type === "chat.reasoning_delta";
      if (!reasoning && row.event_type !== "chat.delta") return schedule();
      const { message_id: messageId, text } = row.payload ?? {};
      if (
        !valid ||
        typeof text !== "string" ||
        typeof messageId !== "string" ||
        (buffer.messageId && messageId !== buffer.messageId) ||
        text.includes("[redacted]")
      ) {
        // Fall back to the regular snapshot poll for incomplete or redacted logs.
        valid = false;
        return;
      }
      buffer.messageId = messageId;
      if (reasoning) buffer.reasoning += text;
      else buffer.content += text;
      if (frame === undefined)
        frame = window.requestAnimationFrame(() => {
          frame = undefined;
          if (current()) setReplay({ ...buffer });
        });
    };
    source.addEventListener("end", (event) => {
      if (!current()) return close();
      if (streamNeedsAuthentication(event)) {
        close();
        window.dispatchEvent(new Event("ai-station:session-expired"));
        return;
      }
      if (buffer.messageId) setReplay({ ...buffer });
      refresh(true);
      close();
      void cache.invalidateQueries({ queryKey: ["conversations"] });
    });
    return close;
  }, [runId, id, epoch, cache]);
  return replay?.runId === runId && replay?.epoch === epoch
    ? replay
    : undefined;
}
