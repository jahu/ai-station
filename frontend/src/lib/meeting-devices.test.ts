import { afterEach, expect, it, vi } from "vitest";
import { routes, MeetingDevices, headphones } from "./meeting-devices";

const devices = ["Mic", "Return", "Voice", "Meeting"].map(
  (name, i) =>
    ({
      label: "Localune " + name,
      deviceId: "device" + i,
      kind: i < 2 ? "audioinput" : "audiooutput",
    }) as MediaDeviceInfo,
);
it("routes the remote speaker back to Talk and the reply to its own microphone", () => {
  expect(routes(devices)).toEqual({
    input: "device1",
    output: "device2",
    mic: "device0",
    speaker: "device3",
  });
  for (const list of [
    devices.slice(1),
    [...devices, devices[1]],
    [...devices.slice(1), { ...devices[0], deviceId: "default" }],
  ]) {
    expect(() => routes(list)).toThrow(/cannot identify/);
  }
});
it("only draws the popout, without reading or uploading canvas pixels", () => {
  const helper = new MeetingDevices(vi.fn());
  const ctx = { getImageData: vi.fn() } as unknown as CanvasRenderingContext2D;
  helper.publish(ctx);
  expect(ctx.getImageData).not.toHaveBeenCalled();
});

it("never monitors through the meeting or voice route", () => {
  const headset = {
    kind: "audiooutput",
    deviceId: "wired",
    label: "Headphones",
  } as MediaDeviceInfo;
  expect(
    headphones([...devices, headset, { ...headset, deviceId: "default" }]),
  ).toEqual([{ id: "wired", label: "Headphones" }]);
});

function audioFixture() {
  const enumerateDevices = vi.fn().mockResolvedValue(devices);
  const stop = vi.fn();
  const getUserMedia = vi
    .fn()
    .mockResolvedValue({ getTracks: () => [{ stop }] });
  vi.stubGlobal("navigator", {
    mediaDevices: {
      enumerateDevices,
      getUserMedia,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });
  const audio = {
    setSinkId: vi.fn(async (id: string) => {
      audio.sinkId = id;
    }),
    sinkId: "",
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createMediaStreamDestination: () => ({ stream: { getTracks: () => [] } }),
  };
  return {
    enumerateDevices,
    getUserMedia,
    stop,
    audio: audio as typeof audio & AudioContext,
    meeting: new MeetingDevices(vi.fn()),
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("starts without a physical input and waits for virtual devices to appear", async () => {
  vi.useFakeTimers();
  const { meeting, enumerateDevices, getUserMedia, audio } = audioFixture();
  enumerateDevices.mockResolvedValueOnce([]);
  meeting.checkSupport(audio);
  expect(enumerateDevices).not.toHaveBeenCalled();
  expect(getUserMedia).not.toHaveBeenCalled();
  const opened = meeting.open(audio);
  await vi.advanceTimersByTimeAsync(200);
  expect((await opened).device).toBe("device1");
  expect(audio.setSinkId).toHaveBeenCalledWith("device2");
  expect(getUserMedia).not.toHaveBeenCalled();
  meeting.close();
});

it("retries a disappearing permission probe and stops it before routing", async () => {
  vi.useFakeTimers();
  const { meeting, enumerateDevices, getUserMedia, stop, audio } =
    audioFixture();
  const hidden = [{ kind: "audioinput", label: "" }];
  enumerateDevices.mockResolvedValueOnce(hidden).mockResolvedValueOnce(hidden);
  getUserMedia.mockRejectedValueOnce(
    new DOMException("Requested device not found", "NotFoundError"),
  );
  const opened = meeting.open(audio);
  await vi.advanceTimersByTimeAsync(200);
  expect((await opened).device).toBe("device1");
  expect(stop).toHaveBeenCalledOnce();
  expect(stop.mock.invocationCallOrder[0]).toBeLessThan(
    vi.mocked(audio.setSinkId).mock.invocationCallOrder[0],
  );
  meeting.close();
});

it("respects refusal without retrying or routing to a default", async () => {
  const { meeting, enumerateDevices, getUserMedia, audio } = audioFixture();
  enumerateDevices.mockResolvedValueOnce([{ kind: "audioinput", label: "" }]);
  getUserMedia.mockRejectedValueOnce(
    new DOMException("Denied", "NotAllowedError"),
  );
  await expect(meeting.open(audio)).rejects.toMatchObject({
    name: "NotAllowedError",
  });
  expect(getUserMedia).toHaveBeenCalledOnce();
  expect(audio.setSinkId).not.toHaveBeenCalled();
  meeting.close();
});
