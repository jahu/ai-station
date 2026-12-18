// Preserve published links to the examples that used to live on the home page.
const galleryLinks = [
  "showcase",
  "text-to-video",
  "film-title",
  "workflow-title",
  "avatar-title",
  "reference-voices-title",
  "agents-title",
  "text-video-title",
  "music-title",
  "agents-showcase",
  "market-agent-title",
];
/** @type {HTMLAnchorElement} */
const gallery = document.querySelector(".all");
function followExample() {
  if (galleryLinks.includes(location.hash.slice(1)))
    location.replace(gallery.href + location.hash);
}
followExample();
window.addEventListener("hashchange", followExample);

/** @type {HTMLButtonElement} */
const menu = document.querySelector(".menu");
const links = document.querySelector("#links");
/** @type {HTMLDetailsElement} */
const platform = links.querySelector(".platform");
/** @type {HTMLDetailsElement} */
const install = document.querySelector("#install");
const summary = install.querySelector("summary");
function menuOpen(open) {
  menu.setAttribute("aria-expanded", String(open));
}
menu.hidden = false;
menu.addEventListener("click", () => {
  const open = menu.getAttribute("aria-expanded") !== "true";
  menuOpen(open);
  if (open) platform.querySelector("summary").focus();
});
function dismiss(event) {
  const followLink = event.type === "click" && event.target.closest("a");
  if (!menu.contains(event.target) && (!links.contains(event.target) || followLink))
    menuOpen(false);
  if (!platform.contains(event.target) || followLink) platform.open = false;
  if (!install.contains(event.target)) install.open = false;
}
document.addEventListener("click", dismiss);
document.addEventListener("focusin", dismiss);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (platform.open) {
    platform.open = false;
    platform.querySelector("summary").focus();
    return;
  }
  if (menu.getAttribute("aria-expanded") === "true") {
    menuOpen(false);
    menu.focus();
  }
  if (install.open) {
    install.open = false;
    summary.focus();
  }
});
// Keep direct links and repeated clicks useful even after a visitor closes a panel.
function showTarget(hash) {
  const panel = document.getElementById(hash.slice(1));
  if (panel instanceof HTMLDetailsElement) panel.open = true;
}
showTarget(location.hash);
window.addEventListener("hashchange", () => showTarget(location.hash));
document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const link = event.target.closest('a[href^="#"]');
  if (link instanceof HTMLAnchorElement) showTarget(link.hash);
});

function pauseMedia(container) {
  /** @type {NodeListOf<HTMLMediaElement>} */
  const players = container.querySelectorAll("audio,video");
  players.forEach((player) => player.pause());
}

function enableTabs(list, preview) {
  const tabs = [...list.querySelectorAll("a")];
  const panels = tabs.map((tab) => document.getElementById("sample-" + tab.id));
  list.setAttribute("role", "tablist");
  function select(index) {
    tabs.forEach((tab, i) => {
      const selected = index === i;
      tab.tabIndex = selected ? 0 : -1;
      tab.setAttribute("aria-selected", String(selected));
      panels[i].hidden = !selected;
      if (!selected) pauseMedia(panels[i]);
    });
  }
  tabs.forEach((tab, i) => {
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", panels[i].id);
    panels[i].setAttribute("role", "tabpanel");
    panels[i].setAttribute("aria-labelledby", tab.id);
    panels[i].tabIndex = 0;
    tab.removeAttribute("aria-current");
    tab.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      select(i);
    });
    tab.addEventListener("keydown", (event) => {
      const keys = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 };
      let next;
      if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      else if (event.key === " ") next = i;
      else if (keys[event.key]) next = (i + keys[event.key] + tabs.length) % tabs.length;
      else return;
      event.preventDefault();
      select(next);
      tabs[next].focus();
    });
  });
  select(panels.findIndex((panel) => !panel.hidden));
  function followTab() {
    const i = panels.findIndex((panel) => "#" + panel.id === location.hash);
    if (i < 0) return;
    select(i);
    list.closest("section").scrollIntoView();
  }
  followTab();
  window.addEventListener("hashchange", followTab);
  if (preview) {
    /** @type {NodeListOf<HTMLAnchorElement>} */
    const previews = document.querySelectorAll("[data-preview]");
    previews.forEach((link) => {
      link.href = "#sample-" + link.dataset.preview;
      link.addEventListener("click", (event) => {
        if (!event.metaKey && !event.ctrlKey && link.hash === location.hash) {
          event.preventDefault();
          followTab();
        }
      });
    });
  }
}
enableTabs(document.querySelector(".tabs"), true);
enableTabs(document.querySelector(".tasks"), false);
enableTabs(document.querySelector(".goal-tabs"), false);
enableTabs(document.querySelector(".demo-modes"), false);
enableTabs(document.querySelector(".route-tabs"), false);

// Some static hosts ignore Range and Chrome exposes a zero-length seek window
// even after downloading the whole file. Only fetch a seekable copy when a
// visitor requests a jump. Reuse it for later jumps and rapid slider changes.
const seekCopies = new WeakMap();
let pendingSeek;
async function seekMedia(media, seconds, resume) {
  const wasPlaying = !media.paused;
  const request = {};
  pendingSeek = request;
  const ranges = media.seekable;
  const canSeek = Array.from({ length: ranges.length }, (_, i) =>
    ranges.start(i) <= seconds && seconds <= ranges.end(i)
  ).some(Boolean);
  if (seconds && !canSeek && !media.src.startsWith("blob:") && location.protocol !== "file:") {
    if (!seekCopies.has(media)) {
      // Chrome may hold the cache entry open while it buffers just part of a
      // song. Waiting for that entry can block seeking for minutes.
      const copy = fetch(media.src, { mode: "same-origin", cache: "no-store" }).then((response) => {
        if (!response.ok) throw new Error("Media unavailable");
        return response.blob();
      });
      seekCopies.set(media, copy);
    }
    try {
      const blob = await seekCopies.get(media);
      if (request !== pendingSeek) return;
      if (wasPlaying && media.paused) resume = null;
      media.src = URL.createObjectURL(blob);
      seekCopies.delete(media);
    } catch {
      seekCopies.delete(media);
      if (request !== pendingSeek) return;
      // Preserve the original URL and native controls on a failed download.
    }
  }
  media.preload = "auto";
  media.currentTime = seconds;
  resume?.();
}
document.addEventListener("play", () => { pendingSeek = null; }, true);

/** @type {HTMLAnchorElement} */
const watch = document.querySelector(".watch");
document.querySelectorAll(".film").forEach((frame) => {
  const movie = frame.querySelector("video");
  /** @type {HTMLButtonElement} */
  const play = frame.querySelector(".play");
  function nativeControls() {
    movie.controls = true;
    play.hidden = true;
  }
  movie.controls = false;
  play.hidden = false;
  function start(seconds) {
    nativeControls();
    movie.focus({ preventScroll: true });
    const resume = () => movie.play().catch(nativeControls);
    if (seconds === undefined) resume();
    else seekMedia(movie, seconds, resume);
  }
  play.addEventListener("click", () => start());
  if (frame.closest("#sample-trailer")) {
    watch.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      document.getElementById("trailer").click();
      frame.scrollIntoView({ block: "center" });
      start();
    });
  }
  /** @type {HTMLButtonElement} */
  const jump = frame.parentElement.querySelector("[data-jump]");
  if (jump) {
    jump.hidden = false;
    jump.addEventListener("click", () => start(Number(jump.dataset.jump)));
  }
  movie.addEventListener("ended", () => {
    movie.controls = false;
    play.hidden = false;
  });
});
/** @type {HTMLAnchorElement} */
const hostLink = document.querySelector(".open-host");
hostLink.addEventListener("click", (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  document.getElementById("sample-trailer").querySelector("video").pause();
  document.getElementById("avatar-film").click();
  document.getElementById("sample-avatar-film").querySelector("details").open = false;
});
const tour = document.querySelector("dialog");
if (typeof tour.showModal === "function") {
  /** @type {NodeListOf<HTMLAnchorElement>} */
  const screens = document.querySelectorAll(".screen, .capture, .proof");
  screens.forEach((link) => {
    link.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      pauseMedia(document);
      const image = tour.querySelector("img");
      image.src = link.href;
      image.alt = link.querySelector("img")?.alt || link.dataset.title;
      tour.querySelector("a").href = link.href;
      const panel = link.closest("[role=tabpanel]");
      tour.querySelector("span").textContent =
        link.dataset.title ||
        document.getElementById(panel.getAttribute("aria-labelledby")).textContent.trim();
      tour.showModal();
    });
  });
  tour.addEventListener("click", (event) => {
    if (event.target !== tour) return;
    const box = tour.getBoundingClientRect();
    if (
      event.clientX < box.left ||
      event.clientX > box.right ||
      event.clientY < box.top ||
      event.clientY > box.bottom
    )
      tour.close();
  });
}

// Each movie already contains both sides, so the two faces cannot drift apart.
function enableSwap(section) {
  const movies = [...section.querySelectorAll("video")];
  const choices = [...section.querySelectorAll(".casting a")].map((link, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.append(...link.childNodes);
    button.setAttribute("aria-pressed", String(!movies[index].hidden));
    link.replaceWith(button);
    return button;
  });
  let active = movies.find((movie) => !movie.hidden);
  let position = 0;
  let resume = false;
  choices.forEach((choice, index) => {
    choice.addEventListener("click", () => {
      const next = movies[index];
      if (next === active) return;
      if (active.readyState) {
        position = active.ended ? 0 : active.currentTime;
        resume = !active.paused;
      }
      next.muted = active.muted;
      next.volume = active.volume;
      next.playbackRate = active.playbackRate;
      active.pause();
      active.hidden = true;
      active = next;
      next.hidden = false;
      choices.forEach((item) => item.setAttribute("aria-pressed", String(item === choice)));
      pendingSeek = null;
      const play = () => next.play().catch(() => {});
      if (position || next.currentTime) seekMedia(next, position, resume ? play : null);
      else if (resume) play();
    });
  });
}
enableSwap(document.querySelector("#video-swap"));

// The three views share a single frame clock, including when visitors scrub.
function enableLive(stage) {
  const film = stage.querySelector("video");
  const controls = stage.querySelector(".take-controls");
  /** @type {HTMLButtonElement} */
  const play = controls.querySelector("button");
  const seek = controls.querySelector(".take-seek");
  const rate = controls.querySelector("select");
  const clock = controls.querySelector(".timecode");
  const views = stage.querySelector(".compare-mode");
  const buttons = views.querySelectorAll("button");
  const compare = stage.querySelector("#reveal");
  const canvas = compare.querySelector("canvas");
  const context = canvas.getContext("2d");
  const split = compare.querySelector("input");
  if (!context) return;
  const compact = matchMedia("(max-width: 700px)");
  const poster = new Image();
  const fps = Number(rate.options[0].value);
  const seconds = new Intl.NumberFormat(document.documentElement.lang, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const duration = seconds.format((Number(seek.max) + 1) / fps);
  let frameRequest;
  let displayedFrame;

  // Copy the same columns from the poster or the current decoded frame.
  function drawComparison() {
    if (compare.hidden) return;
    const source = film.readyState >= 2 ? film : poster;
    if (source === poster && !poster.naturalWidth) return;
    const size = canvas.width;
    const x = Math.round((split.valueAsNumber * size) / 100);
    context.drawImage(source, size * 2, 0, size, size, 0, 0, size, size);
    if (x) context.drawImage(source, size, 0, x, size, 0, 0, x, size);
  }

  function show(view) {
    stage.dataset.view = view;
    for (const button of buttons) {
      button.setAttribute("aria-pressed", String(button.dataset.view === view));
    }
    compare.hidden = view !== "wipe";
    if (!compare.hidden && !poster.src) poster.src = film.poster;
    drawComparison();
  }
  poster.addEventListener("load", drawComparison);
  split.addEventListener("input", () => {
    compare.style.setProperty("--split", split.value + "%");
    split.setAttribute("aria-valuetext", split.value + "%");
    drawComparison();
  });
  buttons.forEach((button) => button.addEventListener("click", () => show(button.dataset.view)));
  function chooseLayout() {
    if (compare.hidden) show(compact.matches ? "portrait" : "all");
  }
  compact.addEventListener("change", chooseLayout);
  chooseLayout();

  function refresh() {
    const frame = Math.min(Number(seek.max), Math.floor(film.currentTime * fps));
    if (frame !== displayedFrame) {
      displayedFrame = frame;
      seek.value = frame;
      seek.style.setProperty("--progress", (frame / Number(seek.max)) * 100 + "%");
      clock.textContent = seconds.format(frame / fps) + " / " + duration + " s";
    }
    drawComparison();
  }
  function tick() {
    refresh();
    if (!film.paused) frameRequest = requestAnimationFrame(tick);
  }
  function updatePlayback() {
    for (const tag of ["svg", "span"]) {
      const [start, pause] = play.querySelectorAll(tag);
      start.toggleAttribute("hidden", !film.paused);
      pause.toggleAttribute("hidden", film.paused);
    }
    cancelAnimationFrame(frameRequest);
    tick();
  }
  function toggle() {
    if (film.controls) return;
    if (!film.paused) return film.pause();
    film.play().catch((error) => {
      if (error.name === "AbortError") return;
      show("all");
      delete stage.dataset.view;
      views.hidden = controls.hidden = true;
      film.controls = true;
    });
  }
  play.addEventListener("click", toggle);
  film.addEventListener("click", toggle);
  film.addEventListener("play", updatePlayback);
  film.addEventListener("pause", updatePlayback);
  film.addEventListener("seeked", refresh);
  seek.addEventListener("input", () => {
    const frame = seek.valueAsNumber;
    film.pause();
    // Seek to the middle of the selected frame.
    seekMedia(film, (frame + 0.5) / fps);
  });
  rate.addEventListener("change", () => {
    film.defaultPlaybackRate = film.playbackRate = Number(rate.value) / fps;
  });
  film.controls = false;
  views.hidden = controls.hidden = false;
  refresh();
}
enableLive(document.querySelector("#live"));

// Both narrations have their own timing. The printed transcript remains available offline.
/** @type {HTMLElement} */
const subtitle = document.querySelector(".spoken-line");
const episode = document.querySelector("#episode");
episode.querySelector(".cue-hint").removeAttribute("hidden");
episode.querySelectorAll(".track").forEach((track) => {
  const audio = track.querySelector("audio");
  const link = document.querySelector(`.comparison-play[data-listen="${audio.dataset.language}"]`);
  const control = document.createElement("button");
  control.type = "button";
  control.className = link.className;
  control.append(...link.cloneNode(true).childNodes);
  link.replaceWith(control);
  /** @type {HTMLElement} */
  const line = document.querySelector(".heard-line");
  /** @type {HTMLButtonElement} */
  const toggle = track.querySelector(".voice-toggle");
  function refreshPlayer() {
    control.setAttribute("aria-pressed", String(!audio.paused));
    control.querySelector(".solid").toggleAttribute("hidden", !audio.paused);
    control.querySelector("svg + svg").toggleAttribute("hidden", audio.paused);
    if (audio.paused && line.lang === audio.dataset.language) line.hidden = true;
  }
  refreshPlayer();
  control.addEventListener("click", () => toggle.click());
  audio.addEventListener("play", refreshPlayer);
  audio.addEventListener("pause", refreshPlayer);
  audio.addEventListener("error", () => control.replaceWith(link));
  const text = episode.querySelector(`.transcript[lang="${audio.dataset.language}"]`);
  const cues = Array.from(text.querySelectorAll("[data-start]"), (span) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = span.textContent;
    const start = Number(span.getAttribute("data-start"));
    button.addEventListener("click", () => {
      seekMedia(audio, start, () => {
        if (audio.paused) toggle.click();
      });
    });
    span.replaceWith(button);
    return { button, start };
  });
  function syncText() {
    if (audio.paused) return;
    const cue = cues.findLast((line) => line.start <= audio.currentTime);
    if (!cue || cue.button.hasAttribute("aria-current")) return;
    episode.querySelector(".transcript [aria-current]")?.removeAttribute("aria-current");
    cue.button.setAttribute("aria-current", "true");
    subtitle.lang = audio.dataset.language;
    subtitle.textContent = cue.button.textContent;
    subtitle.hidden = false;
    line.lang = subtitle.lang;
    line.textContent = subtitle.textContent;
    line.hidden = false;
  }
  audio.addEventListener("timeupdate", syncText);
  audio.addEventListener("play", syncText);
  audio.addEventListener("pause", () => {
    text.querySelector("[aria-current]")?.removeAttribute("aria-current");
    if (subtitle.lang === audio.dataset.language) subtitle.hidden = true;
  });
});

// Let visitors inspect the recorded steps even if the script never loads.
function enableReplay(replay) {
  const controls = replay.querySelector(".playback");
  /** @type {HTMLButtonElement} */
  const play = controls.querySelector("button");
  const caption = controls.querySelector("p");
  const devices = replay.querySelectorAll("[data-phase]");
  const steps = [...replay.querySelectorAll("[data-step]")];
  const buttons = steps.map((step, index) => {
    const button = document.createElement("button");
    const label = step.querySelector("span");
    button.append(...label.childNodes);
    label.replaceWith(button);
    button.addEventListener("click", () => {
      pause();
      select(index);
      if (index === steps.length - 1) setMode("replay");
    });
    return button;
  });
  let current;
  let mode = "replay";
  let timer;

  function select(index) {
    current = index;
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    const step = steps[index];
    devices.forEach((device) => {
      device.hidden = device.dataset.phase !== step.dataset.step;
    });
    caption.textContent = step.querySelector("p").textContent;
    replay.dataset.active = step.dataset.step;
  }

  function setMode(next) {
    mode = next;
    const playing = mode === "playing";
    replay.classList.toggle("playing", playing);
    play
      .querySelectorAll("svg")
      .forEach((icon, i) => icon.toggleAttribute("hidden", i !== Number(playing)));
    play.querySelectorAll("span").forEach((label, i) => {
      label.hidden = i !== ["replay", "playing", "paused"].indexOf(mode);
    });
  }

  function pause() {
    clearInterval(timer);
    setMode("paused");
  }

  play.addEventListener("click", () => {
    if (mode === "playing") {
      pause();
      return;
    }
    if (mode === "replay") select(0);
    setMode("playing");
    timer = setInterval(() => {
      if (current + 1 < steps.length) select(current + 1);
      else {
        clearInterval(timer);
        setMode("replay");
      }
    }, 4000);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && mode === "playing") pause();
  });
  replay.closest("details").addEventListener("toggle", (event) => {
    if (!event.target.open && mode === "playing") pause();
  });
  controls.hidden = false;
  select(steps.findIndex((step) => step.dataset.step === "allocate"));
}
enableReplay(document.querySelector(".replay"));

// A single audio element participates in the same exclusive playback as the films.
function enableAlbum(album) {
  const songs = [...album.querySelectorAll(".album-list a")];
  const audio = album.querySelector("audio");
  const controls = album.querySelector(".album-controls");
  const toggle = album.querySelector(".album-toggle");
  const title = album.querySelector("#album-current");
  const download = album.querySelector(".album-download");
  const slider = album.querySelector(".album-wave input");
  const fill = album.querySelector("#album-elapsed rect");
  const [elapsed, length] = album.querySelectorAll(".album-times span");
  const error = album.querySelector(".album-error");
  const mini = album.querySelector(".album-mini");
  let offscreen = false;
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(([entry]) => {
      offscreen = !entry.isIntersecting;
      update();
    }).observe(toggle);
  }
  mini.querySelector("button").addEventListener("click", () => audio.pause());
  let index = 0;
  let dragging = false;
  const format = (seconds) =>
    Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");

  function position(seconds) {
    slider.value = seconds;
    elapsed.textContent = format(seconds);
    slider.setAttribute("aria-valuetext", elapsed.textContent + " / " + length.textContent);
    fill.setAttribute("width", String(384 * Math.min(seconds / slider.max, 1)));
  }
  function update() {
    const playing = !audio.paused && !audio.ended;
    album.classList.toggle("playing", playing);
    mini.hidden = !offscreen || !playing;
    const action = playing ? toggle.dataset.pause : toggle.dataset.play;
    toggle.setAttribute("aria-label", action + " · " + title.textContent);
  }
  function failed() {
    error.textContent = error.dataset.error;
    audio.controls = true;
    update();
  }
  function play() {
    error.textContent = "";
    if (audio.error) audio.load();
    audio.play().catch((reason) => {
      if (reason.name !== "AbortError") failed();
    });
  }
  function select(next) {
    pendingSeek = null;
    seekCopies.delete(audio);
    if (audio.src.startsWith("blob:")) URL.revokeObjectURL(audio.src);
    songs[index].removeAttribute("aria-current");
    index = (next + songs.length) % songs.length;
    const song = songs[index];
    song.setAttribute("aria-current", "true");
    title.textContent = song.querySelector("[lang]").textContent;
    mini.querySelector("strong").textContent = title.textContent;
    download.href = song.href;
    download.download = String(index + 1).padStart(2, "0") + " - " + title.textContent + ".mp3";
    audio.controls = false;
    audio.preload = "none";
    audio.src = song.href;
    slider.max = song.dataset.seconds;
    const bars = Array.from(song.dataset.wave, (level, i) => {
      const half = 1 + parseInt(level, 16);
      return "M" + (4 * i + 2) + " " + (20 - half) + "v" + (2 * half);
    });
    album.querySelector("#album-bars").setAttribute("d", bars.join(""));
    length.textContent = format(slider.max);
    position(0);
    update();
  }
  function start(next) {
    select(next);
    play();
  }
  function pauseOrPlay() {
    if (audio.paused) play();
    else audio.pause();
  }
  songs.forEach((song, i) => {
    song.addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (i === index) pauseOrPlay();
      else start(i);
    });
  });
  album.querySelector(".album-prev").addEventListener("click", () => start(index - 1));
  album.querySelector(".album-next").addEventListener("click", () => start(index + 1));
  toggle.addEventListener("click", pauseOrPlay);
  audio.addEventListener("error", failed);
  audio.addEventListener("play", update);
  audio.addEventListener("pause", update);
  audio.addEventListener("ended", () => {
    if (index + 1 < songs.length) start(index + 1);
    else update();
  });
  audio.addEventListener("timeupdate", () => {
    if (!dragging) position(audio.currentTime);
  });
  slider.addEventListener("input", () => {
    dragging = true;
    position(slider.valueAsNumber);
  });
  slider.addEventListener("change", () => {
    dragging = false;
    seekMedia(audio, slider.valueAsNumber, audio.paused ? null : play);
  });
  select(0);
  controls.hidden = download.hidden = false;
}
enableAlbum(document.querySelector("#album"));
