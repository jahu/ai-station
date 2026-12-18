"""Public search tests use only synthetic pages and fake providers."""

import asyncio
import base64
import io
import json

import pytest
from app import web_crawler, web_discovery
from app.api import app
from app.assistant_intents import conversation_check, lookup_query
from app.db import session_factory
from app.local_provider import LocalChatProvider
from app.models import Run
from app.providers import ProviderError
from app.web_crawler import Crawl, Page, clean_url, thumbnail
from app.web_discovery import discover, keywords, rank, start_urls
from app.web_search import SearchOptions
from fastapi.testclient import TestClient
from PIL import Image
from test_assistant_controller import drain, root_state, submit
from test_chat_reasoning import model as managed_model  # noqa:F401

QUERY = "Elena Cloudsmith"
URL = "https://cloudsmith.com/"
IMAGE = URL + "social.png"
HTML = b"""<html><title>Elena Cloudsmith | Glass studio</title>
<meta property="og:image" content="/social.png">
<meta name="description" content="Elena Cloudsmith makes hand-blown glass in a small coastal studio.">
<style>secret style</style><script>this is not evidence</script>
<p>A second paragraph.</p><a href="/press">Studio press releases</a></html>"""


def picture():
    image = io.BytesIO()
    Image.new("RGB", (640, 360), "orange").save(image, "PNG")
    return image.getvalue()


@pytest.fixture
def site(monkeypatch):
    visits = []

    async def get(url, types, cap):
        visits.append(url)
        if url == URL:
            return 200, "", HTML
        if url == IMAGE:
            return 200, "", picture()
        if url == URL + "press":
            return (
                200,
                "",
                b"<title>Press releases</title><p>Our latest press releases are available here. The studio opened in April.</p>",
            )
        return 404, "", b""

    monkeypatch.setattr(web_crawler, "_get", get)
    return visits


async def test_local_lookup_without_a_search_service_reads_and_ranks_public_pages(site):
    async def forbidden(query):
        raise AssertionError("A strong match does not require the provider")

    result, images = await discover("Kim jest " + QUERY + "?", supplement=forbidden)
    assert result["provider"] == "localune" and not result["supplemented"]
    assert [s["url"] for s in result["sources"]] == [URL]
    assert "hand-blown glass" in result["sources"][0]["snippet"]
    assert "not evidence" not in str(result) and "secret style" not in str(result)
    assert site.index(URL + "robots.txt") < site.index(URL) < site.index(IMAGE)
    with Image.open(io.BytesIO(base64.b64decode(images[URL]))) as img:
        assert img.format == "JPEG" and img.width <= 352 and img.height <= 224


async def test_site_filter_discovers_a_relevant_same_site_link(site):
    result, _ = await discover("site:cloudsmith.com press releases")
    assert result["sources"][0]["url"] == URL + "press"
    assert all(url.startswith(URL) for url in site)


def test_same_first_name_and_country_cannot_replace_the_actual_subject():
    other = Page("https://sports.example.com/", "Elena Smith", "A professional athlete from Poland")
    right = Page(URL, QUERY, "She is a glassblower. " * 90 + "Privacy " + QUERY)
    assert rank(keywords(QUERY + " Poland"), [other]) == []
    assert rank(keywords(QUERY), [other, right])[0][1]["snippet"].startswith("She is a glassblower")
    assert keywords("Łukasz Żółty") == ["lukasz", "zolty"]
    assert not start_urls("site:127.0.0.1 test", ["test"])


@pytest.mark.parametrize(
    "target",
    [
        "http://example.org/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://host.internal/",
        "https://a.com:999/",
        "https://a.com/redirect?secret=1",
        "https://user@a.com/",
    ],
)
def test_discovery_only_allows_anonymous_public_https(target):
    assert not clean_url(target)


async def test_robots_rejection_and_cross_site_redirect_are_not_followed(monkeypatch):
    called = []

    async def get(url, *args):
        called.append(url)
        if url == URL + "robots.txt":
            return 200, "", b"User-agent: *\nDisallow: /hidden"
        return 301, "https://other.example.org/", b""

    monkeypatch.setattr(web_crawler, "_get", get)
    crawl = Crawl()
    assert await crawl.read(URL + "hidden") is None
    assert await crawl.read(URL) is None
    assert called == [URL + "robots.txt", URL]


async def test_supplement_is_optional_and_a_failure_is_reported_once(site):
    calls = []

    async def outage(query):
        calls.append(query)
        raise ProviderError("unavailable")

    result, _ = await discover("Orion Fielding", supplement=outage)
    assert result["partial"] and result["supplemented"] and result["sources"] == []
    assert calls == ["Orion Fielding"]


async def test_cancel_closes_in_flight_fetches(monkeypatch):
    started = asyncio.Event()
    inflight = set()

    async def wait(url, *args):
        inflight.add(url)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            inflight.remove(url)

    monkeypatch.setattr(web_crawler, "_get", wait)
    task = asyncio.create_task(discover(QUERY))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not inflight


def test_new_network_scope_requires_explicit_selection_and_public_words():
    with pytest.raises(ValueError):
        SearchOptions(discovery="local")
    assert "discovery" not in SearchOptions(enabled=True).model_dump()
    controller = {"web_search": {"enabled": True, "discovery": "local"}}
    provider = {"location": "local", "endpoint": "llamacpp:test"}
    context = {
        "instruction": "Please check that",
        "recent_context": [
            {"role": "user", "content": QUERY},
            {"role": "assistant", "content": "Private Name"},
        ],
        "tools": {"chat.reply": {}, "web.search": {}},
    }
    assert "lookup" in conversation_check(context, provider, controller)[0]["content"]
    route = json.dumps({"lookup": QUERY})
    assert lookup_query(route, context, controller) == QUERY
    for bad in [
        '{"lookup":"Private Name"}',
        '{"lookup":"https://localhost"}',
        '{"lookup":"Elena","lookup":"Elena"}',
        '{"lookup":"Elena","tool":"system.inspect"}',
    ]:
        assert lookup_query(bad, context, controller) is None
    assert lookup_query(route, context, {}) is None
    assert lookup_query(route, context, {**controller, "mcp_capabilities": []}) is None
    assert thumbnail(b"<svg></svg>") is None


def test_managed_lookup_binds_one_search_and_streams_without_preview_bytes(monkeypatch, managed_model, site):  # noqa: F811
    calls = []

    async def stream(self, **params):
        messages = params["messages"]
        if messages[0]["content"].startswith("Classify the last user"):
            calls.append("lookup")
            yield json.dumps({"lookup": QUERY})
        else:
            assert "hand-blown glass" in str(messages) and "base64" not in str(messages)
            calls.append("answer")
            yield "The artist makes glass."

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Who is " + QUERY + "?",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True, "discovery": "local"},
        )
        drain()
        state = root_state(queued)
        assert [step["tool"] for step in state["controller_steps"]] == ["web.search", "chat.reply"]
        assert calls == ["lookup", "answer"]
        with session_factory()() as db:
            run = db.get(Run, state["controller_steps"][0]["run_id"])
            preview = run.metadata_json["web_previews"][URL]
            assert preview not in str(state) and run.metadata_json["web_search"]["artifact_id"]
        response = client.get("/api/chat/conversations/" + queued["conversation_id"]).json()
        assert preview in str(response)


async def test_sitemap_finds_deep_article_without_following_external_links(monkeypatch):
    visits = []

    async def get(url, *args):
        visits.append(url)
        if url == URL + "robots.txt":
            return 200, "", f"User-agent: *\nAllow: /\nSitemap: {URL}index.xml".encode()
        if url == URL:
            return 200, "", HTML
        if url == URL + "index.xml":
            return (
                200,
                "",
                b"<urlset><url><loc>https://cloudsmith.com/materials/ceramics</loc></url><url><loc>https://external.example.com/ceramics</loc></url></urlset>",
            )
        if url == URL + "materials/ceramics":
            return (
                200,
                "",
                b"<title>Ceramics workshop</title><p>Our ceramics classes teach the basics of throwing on a wheel.</p>",
            )
        return 404, "", b""

    monkeypatch.setattr(web_crawler, "_get", get)
    result, _ = await discover("site:cloudsmith.com ceramics")
    assert result["sources"][0]["url"] == URL + "materials/ceramics"
    assert all(url.startswith(URL) for url in visits)


async def test_failed_page_never_gets_credit_for_supplemental_snippet(site):
    async def supplement(query):
        return {
            "sources": [{"title": "Orbit Formula", "url": "https://orbit.com/", "snippet": "Orbit Formula"}],
            "partial": False,
        }

    result, _ = await discover("Orbit Formula", supplement=supplement)
    assert result["sources"][0]["origin"] == "snippet" and result["pages_read"] == 0


async def test_malformed_markup_and_remote_images_do_not_break_results(monkeypatch):
    async def get(url, *args):
        if url.endswith("/robots.txt"):
            return 404, "", b""
        if url == URL:
            return 200, "", HTML.replace(b"/social.png", b"https://example.net/social.png")
        return 200, "", b"<![invalid markup]>"

    monkeypatch.setattr(web_crawler, "_get", get)
    result, images = await discover(QUERY)
    assert [s["url"] for s in result["sources"]] == [URL] and images == {}


@pytest.mark.parametrize(
    "target,found",
    [
        ("https://www.cloudsmith.com/robots.txt", True),
        ("https://external.example.com/robots.txt", False),
        ("https://www.cloudsmith.com/private", False),
    ],
)
async def test_robots_www_redirect_keeps_the_same_site_and_resource(monkeypatch, target, found):
    visits = []

    async def get(url, *args):
        visits.append(url)
        if url == URL + "robots.txt":
            return 301, target, b""
        if url == "https://www.cloudsmith.com/robots.txt":
            return 200, "", b"User-agent: *\nDisallow: /skip"
        return 200, "", HTML

    monkeypatch.setattr(web_crawler, "_get", get)
    crawl = Crawl()
    assert bool(await crawl.read(URL)) is found
    assert (target in visits) is found
    assert await crawl.read(URL + "skip") is None


def test_navigation_is_discovery_only_and_prefers_short_paths():
    document = web_crawler.Extract()
    document.feed(
        '<title>Software</title><nav><a href="/downloads/release/archive">Archive</a>'
        '<a href="/downloads/">Downloads</a></nav><p>Package information and release notes for this application.</p>'
    )
    page = document.page(URL)
    assert "Archive" not in page.text
    words = keywords("site:cloudsmith.com downloads")
    assert web_discovery.neighbors([page], words)[0] == URL + "downloads/"
    assert rank(words, [Page(URL + "downloads/", "Download software", "Download the current release.")])
    assert rank(keywords("fundamentem projektu"), [Page(URL, "Fundament projektu", "Project notes.")])


async def test_slow_page_can_finish_without_retrying_or_blocking_other_results():
    class Reader:
        def __init__(self):
            self.calls = []

        async def read(self, url):
            self.calls.append(url)
            if url == URL:
                await asyncio.sleep(0.01)
            return Page(url, QUERY, "Studio")

    reader = Reader()
    pages = await web_discovery.collect(reader, [URL], 0, grace=1)
    assert [page.url for page in pages] == [URL]
    assert reader.calls == [URL]


def test_short_surname_and_lowercase_title_are_preserved():
    query = "who is elena xi"
    assert keywords(query) == ["elena", "xi"]
    assert "https://en.wikipedia.org/wiki/Elena_Xi" in start_urls(query, keywords(query))
    assert not rank(keywords(query), [Page(URL, "Elena", "Glass studio")])


async def test_scoped_search_checks_one_html_directory_under_a_versioned_root(monkeypatch):
    visits = []

    async def get(url, *args):
        visits.append(url)
        if url == URL:
            return 302, "/v1/", b""
        pages = {
            "v1/": '<title>Reference</title><a href="all.html">Module index</a>',
            "v1/all.html": '<title>Directory</title><a href="components/mixer.html#setup">Mixer</a>',
            "v1/components/mixer.html": "<title>Mixer</title>",
        }
        if html := pages.get(url.removeprefix(URL)):
            return (
                200,
                "",
                (html + "<p>This publisher offers a complete reference for the audio product.</p>").encode(),
            )
        return 404, "", b""

    monkeypatch.setattr(web_crawler, "_get", get)
    result, _ = await discover("site:cloudsmith.com mixer")
    assert result["sources"][0]["url"] == URL + "v1/components/mixer.html"
    assert all(url.startswith(URL) for url in visits)
    assert len(visits) == 5


def test_navigation_handles_word_endings_and_single_terms_cover_technology_domains():
    page = Page(URL, "Studio", "Glass studio", links=(("/news/", "New exhibitions"),))
    assert web_discovery.neighbors([page], ["exhibition"]) == [URL + "news/"]
    assert "https://cloudsmith.dev/" in start_urls("cloudsmith", ["cloudsmith"])


async def test_unrelated_sitemap_cannot_crowd_out_a_complementary_navigation_link(monkeypatch, site):
    async def map_links(self, page, words):
        return [(1, URL + f"studio-{i}") for i in range(6)]

    monkeypatch.setattr(Crawl, "sitemap", map_links)
    result, _ = await discover("site:cloudsmith.com press releases")
    assert result["sources"][0]["url"] == URL + "press"
    assert len([url for url in site if "studio-" in url]) <= 2
