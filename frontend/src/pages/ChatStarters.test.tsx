import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ChatStarters from "./ChatStarters";

afterEach(cleanup);

function mount(busy = false) {
  const onDraft = vi.fn();
  render(
    <MemoryRouter>
      <ChatStarters onDraft={onDraft} busy={busy} />
    </MemoryRouter>,
  );
  return onDraft;
}

it("offers an editable draft with attachment guidance and never submits the form", () => {
  const draft = mount();
  const retell = screen.getByRole("button", { name: /Retell a podcast/ });
  expect(retell.getAttribute("type")).toBe("button");
  fireEvent.click(retell);
  expect(draft).toHaveBeenCalledWith(
    expect.stringMatching(/entire podcast/),
    expect.stringMatching(/Add podcast.*Add recording/),
  );
  fireEvent.click(
    screen.getByRole("button", { name: /Remake a YouTube Short/ }),
  );
  expect(draft).toHaveBeenLastCalledWith(
    expect.stringMatching(/first 30 seconds/),
    expect.stringMatching(/Web search/),
  );
});

it("supports roving focus, wraparound and real workspace links", () => {
  const draft = mount();
  const active = () => screen.getByRole("tab", { selected: true });
  for (const [key, name] of [
    ["ArrowLeft", "Agents"],
    ["Home", "Featured"],
    ["End", "Agents"],
    ["ArrowRight", "Featured"],
  ]) {
    fireEvent.keyDown(active(), { key });
    expect(document.activeElement).toBe(active());
    expect(screen.getByRole("tabpanel", { name }).id).toBe(
      active().getAttribute("aria-controls"),
    );
  }
  fireEvent.click(screen.getByRole("tab", { name: "Voice & avatars" }));
  expect(
    screen.getByRole("link", { name: /Live face swap/ }).getAttribute("href"),
  ).toBe("/live");
  expect(
    screen
      .getByRole("link", { name: /Animate a portrait/ })
      .getAttribute("href"),
  ).toBe("/avatars");
  expect(draft).not.toHaveBeenCalled();
});

it("does not change a draft during an upload", () => {
  const draft = mount(true);
  fireEvent.click(screen.getByRole("button", { name: /Retell a podcast/ }));
  expect(draft).not.toHaveBeenCalled();
});
