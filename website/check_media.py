"""Opt-in Chromium regression check for static hosts that return whole media files."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from build import build
from playwright.sync_api import sync_playwright


def verify(site: Path, channel: str | None):
    def respond(route):
        url = urlsplit(route.request.url)
        path = (site / url.path.lstrip("/")).resolve()
        if url.hostname != "preview.invalid" or not path.is_relative_to(site):
            route.abort()
            return
        if path.is_dir():
            path /= "index.html"
        # Deliberately ignore Range, as on the public Pages deployment.
        route.fulfill(status=200, path=path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel, args=["--mute-audio"])
        for lang, prefix in [("en", ""), ("pl", "pl/")]:
            page = browser.new_page(reduced_motion="reduce")
            page.route("**/*", respond)
            page.goto("https://preview.invalid/" + prefix)
            page.locator(".watch").click()
            page.wait_for_function(
                """lang => {
                    const v = document.querySelector('#sample-trailer video');
                    const pl = Array.from(v.textTracks).find(t => t.language === 'pl');
                    return v.currentSrc.endsWith('/assets/launch/guess.mp4') &&
                        !v.paused && v.currentTime > 0 && Math.abs(v.duration - 50.8125) < 0.05 &&
                        (lang === 'pl' ? pl.mode === 'showing' && pl.cues?.length > 20 :
                            pl.mode === 'disabled');
                }""",
                arg=lang,
                timeout=15000,
            )
            page.locator(".open-host").click()
            page.locator("#sample-avatar-film .play").click()
            page.wait_for_function(
                """() => document.querySelector('#sample-trailer video').paused &&
                    document.querySelector('#sample-avatar-film video').currentTime > 0""",
                timeout=10000,
            )
            page.locator("#avatar-talk").click()
            for i, seconds in enumerate([44, 28]):
                page.locator(f'[data-jump="{seconds}"]').click()
                page.wait_for_function(
                    """([i,t]) => {
                        const v = document.querySelectorAll('#soundtracks video')[i];
                        return !v.paused && v.currentTime >= t && v.currentTime < t + 3;
                    }""",
                    arg=[i, seconds],
                    timeout=10000,
                )
            page.locator(".transcripts summary").click()
            page.locator(f'.transcript[lang="{lang}"] button').last.click()
            page.wait_for_function(
                """lang => {
                    const a = document.querySelector('#episode audio[data-language="' + lang + '"]');
                    return !a.paused && a.currentTime > 16;
                }""",
                arg=lang,
                timeout=10000,
            )
            page.close()
            print(f"PASS {lang} trailer, host, cold chorus and transcript jumps with HTTP 200")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", help="Use an installed browser such as chrome")
    with TemporaryDirectory() as folder:
        site = Path(folder).resolve()
        build(site)
        verify(site, parser.parse_args().channel)
