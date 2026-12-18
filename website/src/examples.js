/* global seekMedia */
// Progressive enhancement: native audio controls remain usable without JavaScript.
(() => {
  const showcase = document.querySelector("#showcase, [data-demos]");
  if (!showcase) return;
  const polish = document.documentElement.lang === "pl";
  /** @type {NodeListOf<HTMLAnchorElement>} */
  const languageLinks = document.querySelectorAll(".langs a, .guide-langs a");
  function syncLanguageLinks() {
    languageLinks.forEach((link) => (link.hash = location.hash));
  }
  syncLanguageLinks();
  window.addEventListener("hashchange", syncLanguageLinks);

  /** @type {NodeListOf<HTMLMediaElement>} */
  const players = showcase.querySelectorAll("audio, video");
  players.forEach((player) =>
    player.addEventListener("play", () => {
      players.forEach((other) => {
        if (other !== player) other.pause();
      });
    }),
  );
  showcase.querySelectorAll("[data-audio-sample]").forEach((card) => {
    const audio = card.querySelector("audio");
    /** @type {HTMLElement} */
    const transport = card.querySelector(".voice-transport");
    const button = card.querySelector(".voice-toggle");
    const name = card.querySelector("h3").textContent;
    const sampleLabel =
      card.getAttribute("data-sample-label") ||
      (polish ? `syntetyczna próbka · ${name}` : `synthetic ${name} sample`);
    const action = card.querySelector(".voice-action");
    /** @type {HTMLInputElement | HTMLProgressElement} */
    const progress = card.querySelector("progress, .music-seek");
    const time = card.querySelector(".voice-time");
    const error = card.querySelector(".voice-error");
    if (!audio || !transport || !button) return;
    const format = (seconds) =>
      `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
    const update = () => {
      const playing = !audio.paused && !audio.ended;
      card.classList.toggle("is-playing", playing);
      button.setAttribute("aria-pressed", String(playing));
      button.setAttribute(
        "aria-label",
        polish
          ? `${playing ? "Wstrzymaj" : "Odtwórz"} · ${sampleLabel}`
          : `${playing ? "Pause" : "Play"} ${sampleLabel}`,
      );
      if (action)
        action.textContent = playing
          ? polish
            ? "Teraz słuchasz"
            : "Now playing"
          : audio.ended
            ? polish
              ? "Odtwórz ponownie"
              : "Play again"
            : audio.currentTime > 0
              ? polish
                ? "Słuchaj dalej"
                : "Continue listening"
              : polish
                ? "Posłuchaj próbki"
                : "Listen to the sample";
      const fraction = Number.isFinite(audio.duration) && audio.duration > 0
        ? audio.currentTime / audio.duration
        : 0;
      if (progress instanceof HTMLInputElement) {
        progress.valueAsNumber = fraction;
        progress.setAttribute("aria-valuetext", format(audio.currentTime));
        progress.disabled = !Number.isFinite(audio.duration) || audio.duration <= 0;
        progress.style.setProperty("--played", `${fraction * 100}%`);
      } else progress.value = fraction;
      time.textContent = format(
        playing || audio.currentTime > 0
          ? audio.currentTime
          : Number.isFinite(audio.duration)
            ? audio.duration
            : 0,
      );
    };
    ["play", "pause", "ended", "timeupdate", "loadedmetadata"].forEach((event) =>
      audio.addEventListener(event, update),
    );
    if (progress instanceof HTMLInputElement)
      progress.addEventListener("input", () => {
        if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
        const seconds = progress.valueAsNumber * audio.duration;
        // The homepage can recover from a host that ignores byte ranges.
        if (typeof seekMedia === "function") {
          const resume = audio.paused
            ? null
            : () => audio.play().catch((reason) => {
                if (reason.name !== "AbortError") audio.controls = true;
              });
          seekMedia(audio, seconds, resume);
        } else audio.currentTime = seconds;
      });
    button.addEventListener("click", async () => {
      error.textContent = "";
      if (!audio.paused) {
        audio.pause();
        return;
      }
      try {
        await audio.play();
      } catch (reason) {
        if (reason.name === "AbortError") return;
        error.textContent = polish
          ? "Nie udało się rozpocząć odtwarzania. Spróbuj ponownie lub użyj odtwarzacza poniżej."
          : "Playback could not start. Try again or use the audio controls below.";
        audio.controls = true;
      }
    });
    const loadError = () => {
      error.textContent = polish
        ? "Nie udało się wczytać nagrania. Spróbuj ponownie."
        : "This sample could not load. Please try again.";
      audio.controls = true;
      update();
    };
    audio.addEventListener("error", loadError);
    // Failed <source> downloads do not bubble their error to <audio>.
    audio
      .querySelectorAll("source")
      .forEach((source) => source.addEventListener("error", loadError));
    transport.hidden = false;
    audio.controls = false;
    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver(
        ([entry]) => {
          if (!entry.isIntersecting) return;
          audio.preload = "metadata";
          observer.disconnect();
        },
        { rootMargin: "240px" },
      );
      observer.observe(card);
    } else audio.preload = "metadata";
    update();
  });
})();
