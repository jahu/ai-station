import assert from "node:assert/strict";
import test from "node:test";
import worker from "./worker.mjs";

const origin = "https://localune.dev";
const valid = {
  topic: 1,
  company: "Demo",
  email: "hello+test@example.com",
  project: "Żółty",
  token: "proof",
};
function request(payload, source = origin) {
  const body = JSON.stringify(payload);
  return new Request(origin + "/api/business", {
    method: "POST",
    headers: {
      origin: source,
      "content-type": "application/json",
      "content-length": String(Buffer.byteLength(body)),
    },
    body,
  });
}
const proof = { success: true, hostname: "localune.dev", action: "business" };
const mock = (t, value) =>
  t.mock.method(globalThis, "fetch", async () => Response.json(value));

test("only the configured inbox is used, with visitor email as reply-to", async (t) => {
  const verify = mock(t, proof);
  const send = t.mock.fn(async () => ({ messageId: "test" }));
  const res = await worker.fetch(
    request({ ...valid, to: "other@example.com" }),
    {
      EMAIL: { send },
      BUSINESS_INBOX: "inbox@example.com",
      TURNSTILE_SECRET: "server",
    },
  );
  assert.equal(res.status, 200);
  assert.equal(
    verify.mock.calls[0].arguments[1].body.get("response"),
    valid.token,
  );
  assert.equal(send.mock.callCount(), 1);
  const [message] = send.mock.calls[0].arguments;
  assert.equal(message.to, "inbox@example.com");
  assert.equal(message.replyTo, valid.email);
  assert.equal(message.from, "business@forms.localune.dev");
  assert.match(message.text, /Żółty/);
  assert.deepEqual(await res.json(), { ok: true });
});

test("reject bad fields and cross-site requests before verification", async (t) => {
  const verify = mock(t, proof);
  for (const bad of [
    { email: "a@b.co\r\nBcc: other@example.com" },
    { project: " " },
    { company: 123 },
    { topic: -1 },
    { topic: 4 },
    { token: "" },
    { token: "x".repeat(2049) },
    { project: "x".repeat(1201) },
  ]) {
    assert.equal(
      (await worker.fetch(request({ ...valid, ...bad }), {})).status,
      400,
    );
  }
  assert.equal(
    (await worker.fetch(request(valid, "https://other.example"), {})).status,
    403,
  );
  assert.equal(verify.mock.callCount(), 0);
});

for (const invalid of [
  { success: false },
  { hostname: "example.com" },
  { action: "login" },
]) {
  test("reject invalid challenge " + JSON.stringify(invalid), async (t) => {
    mock(t, { ...proof, ...invalid });
    const send = t.mock.fn();
    assert.equal(
      (await worker.fetch(request(valid), { EMAIL: { send } })).status,
      403,
    );
    assert.equal(send.mock.callCount(), 0);
  });
}

test("do not report delivery when the provider fails", async (t) => {
  mock(t, proof);
  for (const send of [
    async () => ({}),
    async () => {
      throw Error("private provider details");
    },
  ]) {
    const res = await worker.fetch(request(valid), { EMAIL: { send } });
    assert.ok(res.status >= 500);
    assert.deepEqual(await res.json(), { ok: false });
  }
});
