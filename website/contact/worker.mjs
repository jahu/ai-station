// Only the verified inbox configured by the operator can receive these messages.
const topics = [
  "Internal deployment",
  "Rebranding",
  "Client licensing",
  "Other",
];
const origins = new Set(["https://localune.dev", "https://www.localune.dev"]);
const replyAddress =
  /^[a-z0-9_+-]+(?:\.[a-z0-9_+-]+)*@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i;

function result(status) {
  return Response.json(
    { ok: status === 200 },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

async function parse(request) {
  const size = Number(request.headers.get("content-length"));
  if (!Number.isSafeInteger(size) || size < 1 || size > 12288) return null;
  const data = await request.json();
  if (!data || typeof data !== "object") return null;
  const { topic, email, company, project, token } = data;
  if (!Number.isInteger(topic) || !topics[topic]) return null;
  if (
    typeof email !== "string" ||
    email.length > 254 ||
    !replyAddress.test(email)
  )
    return null;
  if (
    typeof company !== "string" ||
    company.length > 90 ||
    /[\r\n\0]/.test(company)
  )
    return null;
  if (
    typeof project !== "string" ||
    !project.trim() ||
    project.length > 1200 ||
    project.includes("\0")
  )
    return null;
  if (typeof token !== "string" || !token || token.length > 2048) return null;
  return { topic: topics[topic], email, company, project, token };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!origins.has(url.origin) || url.pathname !== "/api/business")
      return result(404);
    if (request.method === "GET") {
      return Response.json(
        { sitekey: env.TURNSTILE_SITEKEY },
        { headers: { "Cache-Control": "no-store" } },
      );
    }
    if (request.method !== "POST") return result(405);
    if (request.headers.get("origin") !== url.origin) return result(403);
    if (
      request.headers.get("content-type")?.split(";")[0] !== "application/json"
    )
      return result(415);
    const data = await parse(request).catch(() => null);
    if (!data) return result(400);
    try {
      const verification = await fetch(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        {
          method: "POST",
          body: new URLSearchParams({
            secret: env.TURNSTILE_SECRET,
            response: data.token,
          }),
          signal: AbortSignal.timeout(8000),
        },
      );
      if (!verification.ok) return result(503);
      const check = await verification.json();
      if (
        check.success !== true ||
        check.hostname !== url.hostname ||
        check.action !== "business"
      ) {
        return result(403);
      }
      const sent = await env.EMAIL.send({
        from: "business@forms.localune.dev",
        to: env.BUSINESS_INBOX,
        replyTo: data.email,
        subject: "Localune · " + data.topic,
        text: [
          "Reply to: " + data.email,
          "Company: " + (data.company || "—"),
          "",
          data.project.trim(),
        ].join("\n"),
      });
      return result(sent?.messageId ? 200 : 502);
    } catch {
      return result(503);
    }
  },
};
