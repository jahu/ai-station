#!/usr/bin/env python3
"""Build a portable static website using only the Python standard library."""

from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent


def collection(document: str) -> str:
    """Render the project sheets from the same prompts used to audit the exports."""
    gallery = json.loads((ROOT / "asset-provenance.json").read_text())["showcase"]
    signals = gallery["assets"]["showcase/little-signals.mp3"]
    document = document.replace("{{SIGNALS_PROMPT}}", html.escape(signals["caption"]))
    document = document.replace("{{SIGNALS_LYRICS}}", html.escape(signals["lyrics"]))
    cards = []
    for project in gallery["projects"]:
        key = project["id"]
        title = "{{" + project["title"] + "}}"
        kinds = project["kinds"]
        category = " · ".join("{{" + kind + "}}" for kind in kinds)
        path = "{{BASE}}assets/"
        cover = path + project["cover"]
        description = "{{" + project["alt"] + "}}"
        image = f'<img src="{cover}" alt="{description}" loading="lazy" />'
        if "movie" in project:
            tracks = ""
            if "captions" in project:
                for code, label in [("en", "English"), ("pl", "Polski")]:
                    src = path + project["captions"][code]
                    kind = "captions" if code == "en" else "subtitles"
                    tracks += (
                        f'<track src="{src}" kind="{kind}" srclang="{code}" label="{label}" '
                        "{{DEFAULT_" + code.upper() + "}} />"
                    )
            media = (
                f'<video controls playsinline preload="none" poster="{cover}" '
                f'aria-label="{description}" src="{path}{project["movie"]}">{tracks}</video>'
            )
        else:
            media = f'<a href="{cover}">{image}</a>'
        if "audio" in project:
            media += (
                f'<audio controls preload="none" aria-label="{title}" src="{path}{project["audio"]}"></audio>'
            )
        prompts = []
        for prompt in project["prompts"]:
            label = "{{" + prompt["label"] + "}}"
            prompts.append(
                '<div class="prompt-block">'
                f"<h3>{label}</h3><span>{html.escape(prompt['settings'])}</span>"
                f'<p lang="en" dir="ltr">{html.escape(prompt["text"])}</p>'
                '<button type="button" hidden>{{copy_prompt}}</button></div>'
            )
        cards.append(
            f'<details id="{key}" class="project" data-kinds="{" ".join(kinds)}">'
            f'<summary>{image}<span class="project-type">{category}</span>'
            f'<span class="project-name">{title}</span>'
            '<span class="project-open">{{show_prompts}} <span aria-hidden="true">↗</span></span></summary>'
            f'<div class="sheet"><div class="project-media">{media}</div>'
            f'<div class="project-info"><h2>{title}</h2><p>'
            "{{" + project["note"] + "}}</p>"
            f"{''.join(prompts)}</div></div></details>"
        )
    return document.replace("{{PROJECTS}}", "\n".join(cards))


def landing_page(document: str) -> str:
    sample = (ROOT / "src/sample.html").read_text()
    portraits = {
        "morgan": "Morgan Freeman",
        "trump": "Donald Trump",
        "oprah": "Oprah Winfrey",
        "elon": "Elon Musk",
        "michelle": "Michelle Obama",
    }
    voices = []
    for key, name in portraits.items():
        portrait = (
            '<img src="{{BASE}}assets/showcase/' + key + '-portrait.webp" alt="" '
            'width="256" height="320" loading="lazy">'
            '<span class="voice-label">{{imitation}}</span>'
        )
        voices.append(
            sample.replace("{{KIND}}", "impression")
            .replace("{{AUDIO_LANG}}", "en")
            .replace("{{PORTRAIT}}", portrait)
            .replace("{{FILE}}", key + "-synthetic-en")
            .replace("{{TITLE}}", name)
            .replace("{{LABEL}}", "{{imitation}} · " + name)
        )

    def audio_player(kind: str, language: str, file: str, title: str, label: str) -> str:
        return (
            sample.replace("{{KIND}}", kind)
            .replace("{{AUDIO_LANG}}", language)
            .replace("{{PORTRAIT}}", "")
            .replace("{{FILE}}", file)
            .replace("{{TITLE}}", title)
            .replace("{{LABEL}}", label)
        )

    document = document.replace("{{VOICES}}", "".join(voices))
    for slot, kind, lang, title in (
        ("{{EPISODE}}", "track", "en", "{{english}}"),
        ("{{POLISH_EPISODE}}", "dub", "pl", "{{polish_track}}"),
    ):
        player = audio_player(kind, lang, "ferry-" + lang, title, "The Last Ferry · " + title)
        document = document.replace(slot, player)
    song = audio_player("single", "en", "little-signals", "Little Signals", "Little Signals")
    document = document.replace("{{SONG_PLAYER}}", song)
    manifest = json.loads((ROOT / "asset-provenance.json").read_text())
    demos = manifest["homepage_demos"]
    album = demos["album"]
    tracks = album["tracks"]
    rows = []
    for index, track in enumerate(tracks, 1):
        title = html.escape(track["title"])
        seconds = track["seconds"]
        path = "{{BASE}}assets/borrowed-morning/" + html.escape(track["file"])
        rows.append(
            f'<li><a href="{path}" data-seconds="{seconds}" data-wave="{track["waveform"]}">'
            f'<span class="album-number">{index:02}</span>'
            f'<span lang="en">{title}</span>'
            f'<time datetime="PT{seconds}S">{seconds // 60}:{seconds % 60:02}</time></a></li>'
        )
    duration = sum(track["seconds"] for track in tracks)
    document = (
        document.replace("{{ALBUM_TITLE}}", html.escape(album["title"]))
        .replace("{{ALBUM_ARTIST}}", html.escape(album["artist"]))
        .replace("{{ALBUM_COUNT}}", str(len(tracks)))
        .replace("{{ALBUM_DURATION}}", f"{duration // 60}:{duration % 60:02}")
        .replace("{{ALBUM_ROWS}}", "".join(rows))
    )
    milestones = []
    for item in demos["podcast"]["replay"]["milestones"]:
        stage = item["stage"]
        seconds = item["elapsed_seconds"]
        label = f"{seconds // 60:02}:{seconds % 60:02}"
        title = "{{flow_" + stage + "}}"
        note = "{{flow_" + stage + "_note}}"
        milestones.append(
            f'<li data-step="{html.escape(stage)}">'
            f'<span><time datetime="PT{seconds}S">{label}</time>{title}</span>'
            f"<p>{note}</p></li>"
        )
    return document.replace("{{MILESTONES}}", "".join(milestones))


def localized_page(document: str, page: str, language: str) -> str:
    for code in ("en", "pl"):
        document = document.replace("{{DEFAULT_" + code.upper() + "}}", "default" if code == language else "")
    translations = json.loads((ROOT / "src" / f"{page}.json").read_text())
    document = document.replace(f'hreflang="{language}"', f'hreflang="{language}" aria-current="page"')
    return re.sub(
        r"\{\{([a-z_]+)\}\}",
        lambda match: html.escape(translations[match[1]][language], quote=True),
        document,
    )


def compile_demo() -> Path:
    """The Pages build runs from the full repository. Never bundle station data."""
    frontend = ROOT.parent / "frontend"
    npm = shutil.which("npm") or "npm"
    if os.environ.get("CF_PAGES") or not (frontend / "node_modules/.bin/vite").exists():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=frontend, check=True)
    subprocess.run([npm, "run", "build:demo"], cwd=frontend, check=True)
    return frontend / "dist/demo"


def build(output: Path, *, pages_branch: str = "", demo: Path | None = None) -> None:
    config = json.loads((ROOT / "site.config.json").read_text())
    name = config["name"].strip()
    repository = config["repository"].rstrip("/")
    branch = config["release_branch"]
    canonical = config.get("canonical_url", "").strip().rstrip("/")
    if not name or not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", repository):
        raise ValueError("Set a nonempty name and an HTTPS GitHub repository URL.")
    if not re.fullmatch(r"[\w./-]+", branch):
        raise ValueError("Invalid release branch.")
    email = config["business_email"]
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", email):
        raise ValueError("Set business_email to a single email address.")
    if canonical:
        url = urlsplit(canonical)
        if (
            url.scheme != "https"
            or not url.netloc
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError(
                "canonical_url must be an HTTPS website URL without credentials, query or fragment."
            )
    # Keep production downloads available while the next packages are being built.
    # Offline packaging checks always exercise the candidate version.
    published = config.get("published_version")
    if published and not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", published):
        raise ValueError("Invalid published version.")
    production = pages_branch == branch
    preview = bool(pages_branch and (not production or not published))
    version = published if production and published else config["version"]
    ref = pages_branch if re.fullmatch(r"[\w./-]+", pages_branch) else branch
    docs = f"{repository}/blob/{ref}/docs"
    values = {
        "NAME": name,
        "BUSINESS_EMAIL": email,
        "VERSION": version,
        "REPO": repository,
        "REPO_DIR": repository.rsplit("/", 1)[1],
        "BRANCH": branch,
        "RELEASE_NOTES_URL": f"{docs}/releases/{version}.md",
        "LINUX_DOWNLOAD_URL": f"{repository}/releases/download/v{version}/AI-Station-{version}-linux-amd64.deb",
        "WINDOWS_DOWNLOAD_URL": f"{repository}/releases/download/v{version}/AI-Station-{version}-windows-x64-Setup.exe",
        "QA_DOWNLOAD_URL": f"{repository}/releases/download/v{version}/AI-Station-{version}-QA.zip",
        "RELEASE_URL": f"{repository}/releases/tag/v{version}",
        "MCP_SETUP_URL": f"{docs}/mcp.md",
        "TALK_URL": f"{docs}/avatar-conversations.md",
        "MODELS_URL": f"{docs}/models.md",
        "HERMES_URL": f"{docs}/managed-inference.md#hermes-agent",
        "TECHNICAL_SETUP_URL": f"{docs}/getting-started.md",
        "BENCHMARKS_URL": f"{docs}/benchmarks.md",
        "LICENSE_URL": f"{repository}/blob/{ref}/LICENSE",
        "COMMERCIAL_URL": f"{repository}/blob/{ref}/COMMERCIAL.md",
        "ISSUES_URL": f"{repository}/issues/new/choose",
        "QUESTIONS_URL": f"{repository}/discussions/categories/q-a",
        "FIRST_RUN_URL": f"{repository}/issues/new?template=first-run.yml",
        "SUGGEST_URL": f"{repository}/discussions/categories/ideas",
    }
    if preview:
        for key in ("WINDOWS_DOWNLOAD_URL", "LINUX_DOWNLOAD_URL", "QA_DOWNLOAD_URL", "RELEASE_URL"):
            values[key] = f"{repository}/releases/latest"
    output.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "assets", output / "assets", dirs_exist_ok=True)
    for name in [
        "style.css",
        "install.css",
        "home.css",
        "about.css",
        "business.css",
        "business.js",
        "gallery.css",
        "about.js",
        "app.js",
        "examples.js",
        "gallery.js",
    ]:
        shutil.copyfile(ROOT / "src" / name, output / "assets" / name)
    for name in ["LICENSE", "NOTICE", "asset-provenance.json"]:
        shutil.copyfile(ROOT / name, output / name)
    if demo:
        shutil.copytree(demo, output / "try", dirs_exist_ok=True)
        shutil.copyfile(demo / "station.svg", output / "station.svg")
        polish = output / "pl/try"
        polish.mkdir(parents=True, exist_ok=True)
        polish.joinpath("index.html").write_text(
            (demo / "index.html").read_text()
            .replace('<html lang="en"', '<html lang="pl"')
            .replace("Try Localune · Interactive demo", "Wypróbuj Localune · Demo interaktywne")
        )
        (output / "_headers").write_text("".join(
            f"{path}\n  Permissions-Policy: camera=(), microphone=(), geolocation=()\n"
            "  Referrer-Policy: no-referrer\n  X-Frame-Options: DENY\n"
            for path in ("/try/*", "/pl/try/*")
        ))
    with (output / "_headers").open("a" if demo else "w") as headers:
        headers.write(
            "/assets/android/*.apk\n"
            "  Content-Type: application/vnd.android.package-archive\n"
            "  Content-Disposition: attachment\n"
            "  X-Content-Type-Options: nosniff\n"
        )
    routes = {}
    for language, prefix in (("en", ""), ("pl", "pl/")):
        for section, source in (
            ("", "index"),
            ("install/", "install"),
            ("examples/", "examples"),
            ("about/", "about"),
            ("business/", "business"),
        ):
            routes[prefix + section] = (language, section, source)
    for route, (language, section, source) in routes.items():
        document = (ROOT / "src" / f"{source}.html").read_text()
        document = re.sub(
            r"<!-- (preview|release) -->(.*?)<!-- end -->",
            lambda m: m[2] if preview == (m[1] == "preview") else "",
            document,
            flags=re.DOTALL,
        )
        if source == "index":
            document = landing_page(document)
            document = re.sub(
                r"<!-- demo -->(.*?)<!-- end demo -->",
                lambda match: match[1] if demo else "",
                document,
                flags=re.DOTALL,
            )
        elif source == "examples":
            document = collection(document)
        document = localized_page(document, "home" if source == "index" else source, language)
        document = document.replace("{{LANG}}", language)
        document = document.replace("{{BASE}}", "../" * route.count("/"))
        document = document.replace("{{HOME}}", "./").replace("{{SETUP_URL}}", "install/")
        for code, path in (("EN", section), ("PL", "pl/" + section)):
            relative = posixpath.relpath(path or ".", route or ".")
            document = document.replace("{{" + code + "_PAGE}}", relative + "/")
        for key, value in values.items():
            document = document.replace("{{" + key + "}}", html.escape(str(value), quote=True))
        canonical_meta = ""
        if canonical:
            address = html.escape(canonical + "/" + route, quote=True)
            image = html.escape(canonical + f"/assets/launch/share-{language}.jpg", quote=True)
            canonical_meta = f'<link rel="canonical" href="{address}">\n  <meta property="og:url" content="{address}">\n  <meta property="og:image" content="{image}">'
            canonical_meta += (
                '\n  <meta property="og:image:width" content="1200">'
                '\n  <meta property="og:image:height" content="630">'
                '\n  <meta property="og:image:type" content="image/jpeg">'
                '\n  <meta name="twitter:card" content="summary_large_image">'
                f'\n  <meta name="twitter:image" content="{image}">'
            )
            for locale, path in (("en", section), ("pl", "pl/" + section), ("x-default", section)):
                href = html.escape(canonical + "/" + path, quote=True)
                canonical_meta += f'\n  <link rel="alternate" hreflang="{locale}" href="{href}">'
        document = document.replace("{{CANONICAL_META}}", canonical_meta)
        if re.search(r"\{\{[a-zA-Z_]+\}\}", document):
            raise ValueError("Unresolved template variable.")
        destination = output / route / "index.html"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(document)
    (output / "robots.txt").write_text(
        "User-agent: *\nAllow: /\n" + (f"Sitemap: {canonical}/sitemap.xml\n" if canonical else "")
    )
    sitemap = output / "sitemap.xml"
    if canonical:
        urls = "".join(f"<url><loc>{html.escape(canonical + '/' + route)}</loc></url>" for route in routes)
        sitemap.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + urls
            + "</urlset>\n"
        )
    elif sitemap.exists():
        sitemap.unlink()
    print(f"Built static website: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--static-only", action="store_true", help="Skip the optional React demo")
    arguments = parser.parse_args()
    include_demo = not arguments.static_only and (ROOT.parent / "frontend/demo/index.html").is_file()
    build(
        arguments.output.resolve(),
        pages_branch=os.environ.get("CF_PAGES_BRANCH", ""),
        demo=compile_demo() if include_demo else None,
    )
