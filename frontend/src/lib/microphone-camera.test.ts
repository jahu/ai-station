import { afterEach, expect, it, vi } from "vitest";
import {
  openCameraMicrophone,
  missingInput,
  disconnectedInput,
} from "./microphone-camera";

function fixture() {
  vi.useFakeTimers();
  const getUserMedia = vi
    .fn()
    .mockRejectedValue(
      new DOMException("Requested device not found", "NotFoundError"),
    );
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
  return getUserMedia;
}
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
it("waits for the default microphone to appear without requesting a camera", async () => {
  const open = fixture();
  const stream = {};
  const waiting = vi.fn();
  const result = openCameraMicrophone("", () => true, waiting);
  await vi.advanceTimersByTimeAsync(500);
  open.mockResolvedValue(stream);
  await vi.advanceTimersByTimeAsync(300);
  expect(await result).toBe(stream);
  expect(waiting).toHaveBeenCalledOnce();
  expect(open).toHaveBeenCalledTimes(3);
  for (const [request] of open.mock.calls) {
    expect(request.video).toBe(false);
    expect(request.audio.deviceId).toBeUndefined();
  }
});
it.each(["", "specific"])(
  "explains a missing input while preserving choice %s",
  async (id) => {
    const open = fixture();
    if (id)
      open.mockRejectedValue(new DOMException("stale", "OverconstrainedError"));
    const result = expect(
      openCameraMicrophone(id, () => true, vi.fn()),
    ).rejects.toThrow(id ? disconnectedInput : missingInput);
    await vi.advanceTimersByTimeAsync(3500);
    await result;
    if (id)
      for (const [request] of open.mock.calls)
        expect(request.audio.deviceId).toEqual({ exact: id });
  },
);
it("stops waiting when the user stops the camera", async () => {
  const open = fixture();
  let active = true;
  const result = openCameraMicrophone("", () => active, vi.fn());
  await vi.advanceTimersByTimeAsync(50);
  active = false;
  await vi.advanceTimersByTimeAsync(5000);
  expect(await result).toBeUndefined();
  expect(open).toHaveBeenCalledOnce();
});
it("respects a denied microphone immediately", async () => {
  const open = fixture().mockRejectedValue(
    new DOMException("denied", "NotAllowedError"),
  );
  await expect(
    openCameraMicrophone("", () => true, vi.fn()),
  ).rejects.toMatchObject({ name: "NotAllowedError" });
  expect(open).toHaveBeenCalledOnce();
});
