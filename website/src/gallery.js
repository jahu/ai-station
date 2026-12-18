// The project sheets are ordinary expandable details without JavaScript.
(() => {
  /** @type {HTMLDialogElement} */
  const view = document.querySelector(".project-view");
  /** @type {HTMLElement} */
  const filters = document.querySelector(".project-filters");
  /** @type {HTMLDetailsElement} */
  const archive = document.querySelector(".archive");
  /** @type {NodeListOf<HTMLElement>} */
  const cards = document.querySelectorAll(".project");
  const polish = document.documentElement.lang === "pl";
  const pausePlayers = (node) =>
    node.querySelectorAll("audio, video").forEach((el) => el.pause());
  archive.addEventListener("toggle", () => {
    if (!archive.open) pausePlayers(archive);
  });

  function filter(kind) {
    filters.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.kind === kind));
    });
    cards.forEach((card) => {
      card.hidden =
        kind !== "all" && !card.dataset.kinds.split(" ").includes(kind);
    });
  }
  filters.hidden = false;
  filters
    .querySelectorAll("button")
    .forEach((button) =>
      button.addEventListener("click", () => filter(button.dataset.kind)),
    );

  document.querySelectorAll(".prompt-block button").forEach((button) => {
    const label = button.textContent;
    const prompt = button.previousElementSibling;
    button.removeAttribute("hidden");
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(prompt.textContent);
        button.textContent = polish ? "Skopiowano ✓" : "Copied ✓";
      } catch {
        const range = document.createRange();
        range.selectNodeContents(prompt);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = polish ? "Zaznaczono tekst" : "Text selected";
      }
      setTimeout(() => (button.textContent = label), 1800);
    });
  });

  let active;
  function setFragment(id) {
    const url = new URL(location.href);
    url.hash = id;
    history.replaceState(null, "", url);
    document
      .querySelector(".guide-langs")
      .querySelectorAll("a")
      .forEach((link) => (link.hash = id));
  }

  function show(card) {
    if (card.hidden) filter("all");
    if (!view.showModal) {
      card.open = true;
      return;
    }
    active = card;
    view.append(card.querySelector(".sheet"));
    view.setAttribute("aria-label", view.querySelector("h2").textContent);
    view.showModal();
    view.scrollTop = 0;
  }
  view.addEventListener("close", () => {
    pausePlayers(view);
    active.append(view.querySelector(".sheet"));
    active.querySelector("summary").focus({ preventScroll: true });
    active = null;
    setFragment("");
  });
  view.addEventListener("click", (event) => {
    if (event.target === view) view.close();
  });
  if (view.showModal) {
    cards.forEach((card) => {
      card.querySelector("summary").addEventListener("click", (event) => {
        event.preventDefault();
        setFragment(card.id);
        show(card);
      });
    });
  }

  function followLink() {
    const key = location.hash.slice(1);
    const target = document.getElementById(
      key === "text-to-video" ? "text-video-title" : key,
    );
    if (!target) return;
    if (archive.contains(target)) {
      archive.open = true;
      if (target instanceof HTMLDetailsElement) target.open = true;
    } else if (target.matches(".project")) {
      show(target);
    } else return;
    target.scrollIntoView({ block: "center", behavior: "instant" });
  }
  window.addEventListener("hashchange", followLink);
  followLink();
})();
