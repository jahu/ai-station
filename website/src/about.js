const creator = document.querySelector(".signature");
const frame = creator.querySelector(".portrait-frame");
const welcome = frame.querySelector("video");
const cover = frame.querySelector("button");
const transcript = creator.querySelector("details");

function showCover(visible) {
  const focused = document.activeElement === (visible ? welcome : cover);
  welcome.hidden = visible;
  cover.hidden = !visible;
  if (focused) (visible ? cover : welcome).focus({ preventScroll: true });
}

function playGreeting() {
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
