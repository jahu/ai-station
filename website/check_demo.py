"""Opt-in browser checks against a full local build or a Pages preview."""

import argparse
from urllib.parse import urlsplit

from playwright.sync_api import Browser, expect, sync_playwright


def exercise(browser: Browser, base: str, prefix: str, width: int) -> None:
    page = browser.new_page(viewport={"width": width, "height": 860})
    page.set_default_timeout(12000)
    page.goto(base + prefix, wait_until="domcontentloaded")
    problems = []
    page.on("pageerror", lambda exc: problems.append(str(exc)))

    def check_request(request):
        url = urlsplit(request.url)
        if b"demo-test-input" in (request.post_data_buffer or b"") or "demo-test-input" in request.url:
            problems.append(f"Unexpected draft in request to {url.path}")
        # Production Pages may send performance metrics as the landing page unloads.
        if (
            url.netloc == "localune.dev"
            and request.method == "POST"
            and url.path == "/cdn-cgi/rum"
            and not url.query
        ):
            return
        if url.path.startswith("/api/"):
            problems.append(f"Unexpected request to {url.path}")
        if request.method != "GET" and url.netloc == urlsplit(base).netloc:
            problems.append(f"{request.method} {url.path}")

    page.on("request", check_request)
    page.locator(".try-now").click()
    form = page.locator(".account-form")
    expect(form.locator("input").first).to_have_value("demo")
    expect(form.locator("input[type=password]")).to_have_value("localune-demo")
    form.locator("button[type=submit]").click()
    page.locator(".controller-deliverables img").evaluate("img => img.decode()")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    nav = page.locator(".tour-bar nav")

    def navigate(path):
        nav.locator(f'a[href="#/{path}"]').click()
        page.wait_for_url(f"**/#/{path}")

    def play(selector):
        player = page.locator(selector).last
        player.evaluate("""async media => {
            media.muted = true
            await new Promise((resolve, reject) => {
                const timer = setTimeout(() => reject(Error("Playback stalled")), 12000)
                media.ontimeupdate = () => {
                    if (media.currentTime <= 0.1) return
                    clearTimeout(timer)
                    media.ontimeupdate = null
                    media.pause()
                    resolve()
                }
                media.play().catch(reject)
            })
        }""")

    for path, kind in (("music", "audio"), ("film", "video"), ("ferry", "audio")):
        navigate("chat/" + path)
        play(".controller-deliverables " + kind)
    navigate("library")
    cards = page.locator(".artifact-card-inspect")
    expect(cards).to_have_count(12)
    page.locator(".library-type-tabs").get_by_text("Audio", exact=True).click()
    expect(cards).to_have_count(4)
    page.locator(".library-search-row input").fill("brass")
    expect(cards).to_have_count(1)
    cards.first.click()
    play(".artifact-preview audio")
    assert page.locator(".artifact-preview audio").evaluate(
        "audio => audio.getBoundingClientRect().right <= audio.parentElement.getBoundingClientRect().right"
    )
    navigate("chat/tokyo")
    dialog = page.locator(".tour-dialog")
    if width > 900:
        page.locator('a[href="#/studio"]').first.click()
        page.locator(".tour-dialog[open] img").evaluate("img => img.decode()")
        page.keyboard.press("Escape")
        page.get_by_text("New conversation", exact=True).first.click()
        page.get_by_role("button", name="Send message", exact=True).wait_for()
    for key in ("Enter", "click"):
        draft = page.locator(".shared-chat-composer textarea").last
        draft.fill("demo-test-input " + key)
        expect(draft).to_have_value("demo-test-input " + key)
        if key == "Enter":
            draft.press(key)
        else:
            page.locator(".shared-chat-composer .button-primary").last.click()
        expect(dialog).to_be_visible()
        expect(dialog.locator("a")).to_have_attribute("href", prefix + "install/")
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
    page.get_by_text("Sign out", exact=True).click()
    expect(form).to_be_visible()
    assert not problems, problems
    page.close()
    print(f"PASS {prefix} at {width}px")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    args = parser.parse_args()
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome")
        try:
            for language, viewport in (("/", 1440), ("/pl/", 360), ("/pl/", 320)):
                exercise(chrome, args.url.rstrip("/"), language, viewport)
        finally:
            chrome.close()
