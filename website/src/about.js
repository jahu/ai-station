const creator = document.querySelector(".signature");
const frame = creator.querySelector(".portrait-frame");
const welcome = frame.querySelector("video");
/** @type {HTMLButtonElement} */
const cover = frame.querySelector("button");
const transcript = creator.querySelector("details");

function showCover(visible) {
  const focused = document.activeElement === (visible ? welcome : cover);
  welcome.hidden = visible;
  cover.hidden = !visible;
  if (focused) (visible ? cover : welcome).focus({ preventScroll: true });
}

// A static host may ignore Range, which leaves the native scrubber stuck at zero.
// Probe on the first play only. A 206 response lets the player stream normally.
// If the host sends the entire film instead, reuse that response for local seeking.
let checkedPlayback = false;
async function playGreeting() {
  if (cover.getAttribute("aria-busy") === "true") return;
  if (!checkedPlayback && location.protocol !== "file:") {
    checkedPlayback = true;
    const label = cover.querySelector(".play-label");
    const text = label.textContent;
    cover.setAttribute("aria-busy", "true");
    label.textContent = cover.dataset.loading;
    try {
      const response = await fetch(welcome.src, {
        mode: "same-origin",
        headers: { Range: "bytes=0-0" },
      });
      if (response.status === 200 && response.headers.get("content-type")?.startsWith("video/")) {
        const url = URL.createObjectURL(await response.blob());
        welcome.src = url;
        window.addEventListener("pagehide", (event) => {
          if (!event.persisted) URL.revokeObjectURL(url);
        });
      } else {
        await response.body?.cancel();
      }
    } catch {
      // Keep native playback available if the probe fails.
    } finally {
      label.textContent = text;
      cover.removeAttribute("aria-busy");
    }
  }
  welcome.preload = "auto";
  showCover(false);
  welcome.play().catch((error) => {
    // Native controls remain available if the browser blocks playback.
    if (error.name !== "AbortError" && error.name !== "NotAllowedError") transcript.open = true;
  });
}

// Keep native video controls available when JavaScript is disabled.
showCover(true);
cover.addEventListener("click", playGreeting);
welcome.addEventListener("ended", () => {
  cover.querySelector(".play-label").textContent = cover.dataset.replay;
  showCover(true);
});
welcome.addEventListener("error", () => {
  transcript.open = true;
});
