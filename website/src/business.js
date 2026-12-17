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

function compose() {
  const subject = [topic.value, company.value.trim()].filter(Boolean).join(" · ");
  return [brief.dataset.greeting, subject, project.value.trim()].join("\n\n");
}

brief.hidden = false;
brief.addEventListener("input", () => {
  feedback.textContent = "";
  draft.hidden = true;
  draft.value = "";
});

brief.addEventListener("submit", async (event) => {
  event.preventDefault();
  project.value = project.value.trim();
  if (!brief.reportValidity()) return;
  const message = compose();
  draft.hidden = true;
  if (event.submitter !== copy) {
    const subject = encodeURIComponent(brief.dataset.subject + " · " + topic.value);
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
