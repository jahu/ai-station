/** @type {HTMLFormElement} */
const brief = document.querySelector("#brief");
/** @type {HTMLSelectElement} */
const topic = brief.querySelector("#topic");
/** @type {HTMLInputElement} */
const company = brief.querySelector("#company");
/** @type {HTMLTextAreaElement} */
const project = brief.querySelector("#project");
/** @type {HTMLTextAreaElement} */
const draft = brief.querySelector("#draft");
/** @type {HTMLAnchorElement} */
const address = document.querySelector(".address");
const copy = brief.querySelector(".copy");
const feedback = brief.querySelector(".status");

/** @type {HTMLInputElement} */
const reply = brief.querySelector("#reply");
/** @type {HTMLButtonElement} */
const send = brief.querySelector(".button");
const label = send.querySelector("span");
const verification = document.getElementById("verification");
const endpoint = "/api/business";
let widget;
let sending = false;
let challenge = "";

// Static mirrors and previews keep the draft workflow. Only the two live
// hosts have a same-origin Worker and a Turnstile registration.
async function enableDelivery() {
  if (
    !["https://localune.dev", "https://www.localune.dev"].includes(
      location.origin,
    )
  )
    return;
  send.disabled = true;
  try {
    const response = await fetch(endpoint, {
      mode: "same-origin",
      signal: AbortSignal.timeout(6000),
    });
    if (!response.ok) return;
    const { sitekey } = await response.json();
    if (!sitekey) return;
    const script = document.createElement("script");
    script.src =
      "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
    await new Promise((resolve, reject) => {
      const timer = setTimeout(reject, 10000);
      script.onload = () => {
        clearTimeout(timer);
        resolve(true);
      };
      script.onerror = reject;
      document.head.append(script);
    });
    verification.hidden = false;
    widget = window["turnstile"].render(verification, {
      sitekey,
      action: "business",
      language: document.documentElement.lang,
      size: "flexible",
      appearance: "interaction-only",
      callback: (token) => {
        challenge = token;
      },
      "expired-callback": () => {
        challenge = "";
      },
      "error-callback": () => {
        challenge = "";
        feedback.textContent = brief.dataset.failed;
        return true;
      },
    });
    document.getElementById("contact-details").hidden = false;
    reply.required = true;
    brief.querySelector("p").textContent = brief.dataset.direct;
    document.getElementById("hint").textContent = brief.dataset.directHint;
    label.textContent = brief.dataset.send;
  } catch {
    // When the verification script is blocked, the original contact options remain available.
    verification.hidden = true;
  } finally {
    send.disabled = false;
  }
}

async function deliver() {
  if (!challenge) {
    feedback.textContent = brief.dataset.check;
    return;
  }
  sending = true;
  const fields = [topic, reply, company, project, send];
  fields.forEach((field) => {
    field.disabled = true;
  });
  label.textContent = brief.dataset.sending;
  try {
    const response = await fetch(endpoint, {
      method: "POST",
      mode: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        topic: topic.selectedIndex,
        email: reply.value.trim(),
        company: company.value.trim(),
        project: project.value,
        token: challenge,
      }),
      signal: AbortSignal.timeout(25000),
    });
    if (!response.ok || (await response.json()).ok !== true)
      throw Error("Delivery failed");
    brief.reset();
    feedback.textContent = brief.dataset.sent;
  } catch {
    feedback.textContent = brief.dataset.failed;
  } finally {
    sending = false;
    fields.forEach((field) => {
      field.disabled = false;
    });
    label.textContent = brief.dataset.send;
    challenge = "";
    window["turnstile"].reset(widget);
  }
}

function compose() {
  const subject = [topic.value, company.value.trim()]
    .filter(Boolean)
    .join(" · ");
  return [brief.dataset.greeting, subject, project.value.trim()].join("\n\n");
}

brief.hidden = false;
void enableDelivery();
brief.addEventListener("input", () => {
  feedback.textContent = "";
  draft.hidden = true;
  draft.value = "";
});

brief.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (sending || (send.disabled && event.submitter !== copy)) return;
  project.value = project.value.trim();
  if (!project.value) {
    project.reportValidity();
    return;
  }
  const message = compose();
  draft.hidden = true;
  if (event.submitter !== copy) {
    if (!brief.reportValidity()) return;
    if (reply.required) return deliver();
    const subject = encodeURIComponent(
      brief.dataset.subject + " · " + topic.value,
    );
    const body = encodeURIComponent(message.replaceAll("\n", "\r\n"));
    const mail = document.createElement("a");
    mail.href = address.href + "?subject=" + subject + "&body=" + body;
    mail.click();
    feedback.textContent = brief.dataset.fallback;
    return;
  }
  try {
    await navigator.clipboard.writeText(message);
    if (compose() === message) feedback.textContent = brief.dataset.success;
  } catch {
    // Insecure contexts or a denied clipboard permission still allow manual copying.
    if (compose() !== message) return;
    feedback.textContent = brief.dataset.manual;
    draft.value = message;
    draft.hidden = false;
    draft.focus();
    draft.select();
  }
});
