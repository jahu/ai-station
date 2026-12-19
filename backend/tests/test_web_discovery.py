"""Public search tests use only synthetic pages and fake providers."""

import asyncio
import base64
import io
import json

import pytest
from app import web_crawler, web_search
from app.api import app
from app.assistant_intents import conversation_check, lookup_query
from app.db import session_factory
from app.local_provider import LocalChatProvider
from app.models import Run
from app.providers import ProviderError
from app.web_crawler import Crawl, clean_url, thumbnail
from app.web_discovery import discover, keywords, passage, rank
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


def hit(title=QUERY, snippet="Hand-blown glass in a small coastal studio.", url=URL):
    return {"title": title, "url": url, "snippet": snippet, "engines": ["alpha", "beta"]}


@pytest.fixture
def provider(monkeypatch):
    queries = []

    async def search(query, *, interactive=False):
        assert interactive
        queries.append(query)
        return {"sources": [hit()], "partial": False}

    monkeypatch.setattr(web_search, "search", search)
    return queries


async def test_reads_only_matching_engine_results_and_never_guesses_domains(site, provider):
    result, images = await discover(QUERY, mode="engines")
    assert result["provider"] == "searxng" and provider == [QUERY]
    assert [s["url"] for s in result["sources"]] == [URL]
    assert result["sources"][0]["origin"] == "page"
    assert "hand-blown glass" in result["sources"][0]["snippet"]
    assert "not evidence" not in str(result) and "secret style" not in str(result)
    assert site == [URL + "robots.txt", URL, IMAGE]
    with Image.open(io.BytesIO(base64.b64decode(images[URL]))) as img:
        assert img.format == "JPEG" and img.width <= 352 and img.height <= 224


def test_generic_coverage_deduplication_and_site_filter():
    other = hit("Elena Smith", "A professional athlete from Poland")
    assert not rank(QUERY + " Poland", [other])
    assert not rank("Elena Xi", [other])
    assert not rank(QUERY, [other])
    assert keywords("Łukasz Żółty") == ["lukasz", "zolty"]
    rows = [hit(url="https://outside.example.com/"), hit(), hit(url=URL + "press")]
    assert len(rank(QUERY, rows)) == 1
    assert rank("site:cloudsmith.com " + QUERY, rows)[0]["url"] == URL
    assert not rank(QUERY, [hit(url="https://localhost/")])
    assert not rank("river gauge", [hit("river bank", "Local wildlife")])
    assert rank("river gauge", [hit("River gauge", "Local measurements")])


async def test_old_local_permission_never_forwards_to_a_search_service(site, provider):
    result, images = await discover(QUERY, mode="local")
    assert result["unavailable"] == "refresh" and not provider and not site and not images


async def test_snippets_do_not_contact_result_sites(site, provider):
    result, images = await discover(QUERY, mode="snippets")
    assert result["sources"][0]["origin"] == "snippet" and provider == [QUERY]
    assert not site and not images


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


async def test_cancel_closes_in_flight_fetches(monkeypatch, provider):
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
    task = asyncio.create_task(discover(QUERY, mode="engines"))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not inflight


def test_new_network_scope_requires_explicit_selection_and_public_words():
    with pytest.raises(ValueError):
        SearchOptions(discovery="local")
    assert "discovery" not in SearchOptions(enabled=True).model_dump()
    controller = {"web_search": {"enabled": True, "discovery": "engines"}}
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


@pytest.mark.parametrize("repair", [False, True])
def test_lookup_streams_without_preview_bytes(monkeypatch, managed_model, site, provider, repair):  # noqa: F811
    calls = []

    async def stream(self, **params):
        messages = params["messages"]
        if messages[0]["content"].startswith("Classify the last user"):
            calls.append("lookup")
            yield json.dumps({"lookup": QUERY + " invented" if repair else QUERY})
        elif messages[0]["content"].startswith("Extract the public subject"):
            assert "invented" not in str(messages)
            calls.append("repair")
            yield json.dumps({"lookup": QUERY})
        elif "exact passage" in messages[0]["content"]:
            calls.append("support")
            yield json.dumps(
                {"answer": "makes hand-blown glass", "quote": "Elena Cloudsmith makes hand-blown glass"}
            )
        else:
            assert "selected_passage" in str(messages)
            assert "hand-blown glass" in str(messages) and "base64" not in str(messages)
            calls.append("answer")
            yield "The artist makes glass."

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Who is " + QUERY + "?",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True, "discovery": "engines"},
        )
        drain()
        state = root_state(queued)
        assert [step["tool"] for step in state["controller_steps"]] == ["web.search", "chat.reply"]
        assert calls == (
            ["lookup", "repair", "support", "answer"] if repair else ["lookup", "support", "answer"]
        )
        assert provider == [QUERY]
        with session_factory()() as db:
            run = db.get(Run, state["controller_steps"][0]["run_id"])
            preview = run.metadata_json["web_previews"][URL]
            assert preview not in str(state) and run.metadata_json["web_search"]["artifact_id"]
        response = client.get("/api/chat/conversations/" + queued["conversation_id"]).json()
        assert preview in str(response)
        assert '"passage": "Elena Cloudsmith makes hand-blown glass"' in json.dumps(response)


async def test_malformed_markup_and_remote_images_do_not_break_results(monkeypatch, provider):
    async def get(url, *args):
        if url.endswith("/robots.txt"):
            return 404, "", b""
        if url == URL:
            return 200, "", HTML.replace(b"/social.png", b"https://example.net/social.png")
        return 200, "", b"<![invalid markup]>"

    monkeypatch.setattr(web_crawler, "_get", get)
    result, images = await discover(QUERY, mode="engines")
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


@pytest.mark.parametrize("outage", [True, False])
def test_unverified_lookup_cannot_fall_back_to_model_recall(monkeypatch, managed_model, outage):  # noqa: F811
    calls = []

    async def search(query, *, interactive=False):
        assert interactive
        calls.append(query)
        if outage:
            raise ProviderError("unavailable")
        return {"sources": [hit("River platform", "Irrelevant document")], "partial": False}

    async def stream(self, **params):
        system = params["messages"][0]["content"]
        if not system.startswith("Classify the last user"):
            assert not outage and "short corrected query" in system
        # The model cannot improve the query. A duplicate must never be dispatched.
        yield '{"lookup":"river gauge"}'

    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Find the river gauge",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True},
        )
        drain()
        state = root_state(queued)
        assert [step["tool"] for step in state["controller_steps"]] == ["web.search"]
        assert calls == ["river gauge"]
        assert state["controller_outcome"] == "clarify"
        result = client.get("/api/chat/conversations/" + queued["conversation_id"]).json()
        assert "couldn't verify" in str(result)


def test_lookup_policy_does_not_depend_on_discovery_flag_or_mention_the_subject():
    controller = {"web_search": {"enabled": True}}
    context = {"instruction": "Which projects use platinum?", "tools": {"chat.reply": {}, "web.search": {}}}
    provider = {"location": "local", "endpoint": "llamacpp:test"}
    assert lookup_query('{"lookup":"platinum"}', context, controller) == "platinum"
    assert "lookup" in conversation_check(context, provider, controller)[0]["content"]
    assert not lookup_query('{"lookup":"platinum"}', context, {"web_search": {"enabled": False}})


async def test_engine_failure_is_visible(site, monkeypatch):
    async def failed(*args, **kwargs):
        raise ProviderError("unavailable")

    monkeypatch.setattr(web_search, "search", failed)
    result, images = await discover(QUERY, mode="engines")
    assert result["partial"] and result["unavailable"] == "provider" and not images and not site


async def test_thumbnail_failure_preserves_snippet(monkeypatch, provider):
    async def broken(*args):
        return 200, "", b"<![invalid markup]>"

    monkeypatch.setattr(web_crawler, "_get", broken)
    result, images = await discover(QUERY, mode="engines")
    assert not images and result["sources"][0]["origin"] == "snippet"


async def test_engine_request_is_bounded_and_keeps_source_attribution(monkeypatch):
    import httpx
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "web_search_url", "http://search:8080")
    original = httpx.AsyncClient

    def handle(request):
        assert request.content == b"q=river+gauge&format=json&categories=general&language=auto"
        return httpx.Response(
            200,
            json={
                "unresponsive_engines": [["a", "timeout"]],
                "results": [
                    {"url": "https://localhost/", "title": "river gauge"},
                    {
                        "url": URL,
                        "title": "river gauge",
                        "content": "Updated daily",
                        "engines": ["alpha", "<script>"],
                    },
                ],
            },
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(handle))
    )
    result, _ = await discover("river gauge", mode="snippets")
    assert result["partial"] and len(result["sources"]) == 1
    assert result["sources"][0]["engines"] == ["alpha"]


def test_excerpt_does_not_cut_off_the_fact_after_a_match():
    text = (
        "Introduction " * 52 + "Elena Cloudsmith is a glass artist in a coastal studio. " + "More news " * 80
    )
    excerpt = passage(text, keywords(QUERY))
    assert "Elena Cloudsmith is a glass artist" in excerpt and len(excerpt) <= 700
    assert passage("Unrelated boilerplate " * 100, keywords(QUERY)) is None


@pytest.mark.parametrize(
    "selection", ['{"quote":"A fabricated finding"}', "{}", "not JSON", '{"quote":"Elena Cloudsmith"}']
)
def test_unsubstantiated_selection_cannot_start_a_reply(monkeypatch, managed_model, provider, selection):  # noqa: F811
    async def stream(self, **params):
        prompt = params["messages"][0]["content"]
        if prompt.startswith("Classify the last user"):
            yield json.dumps({"lookup": QUERY})
        elif "short corrected query" in prompt:
            assert selection == "{}"
            assert json.loads(params["messages"][-1]["content"]) == {"query": QUERY}
            yield "{}"
        else:
            assert "exact passage" in prompt
            yield selection

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Tell me about " + QUERY,
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True, "discovery": "snippets"},
        )
        drain()
        state = root_state(queued)
        assert provider == [QUERY] and state["controller_outcome"] == "clarify"
        assert [step["tool"] for step in state["controller_steps"]] == ["web.search"]


def test_repeated_guess_never_reaches_a_search_engine(monkeypatch, managed_model, provider):  # noqa: F811
    prompts = []

    async def stream(self, **params):
        prompts.append(params["messages"])
        yield '{"lookup":"invented keyword"}'

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Where was the railway first built?",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True},
        )
        drain()
        assert root_state(queued)["controller_outcome"] == "clarify"
        assert not provider and len(prompts) == 2 and "invented keyword" not in str(prompts[1])


def test_without_memory_lookup_grant_only_user_words_can_supply_search_terms():
    context = {
        "instruction": "The one I told you about",
        "pending_lookup": "Opening hours",
        "recent_context": [{"role": "assistant", "content": "Do you mean Harbor Museum?"}],
        "saved_user_context": {"sources": [{"id": "private-id", "content": "My favorite is Harbor Museum."}]},
        "tools": {"chat.reply": {}, "web.search": {}},
    }
    provider = {"location": "local", "endpoint": "llamacpp:test"}
    enabled = {"web_search": {"enabled": True}}
    data = json.loads(conversation_check(context, provider, enabled)[1]["content"])
    assert "Harbor Museum" in data["saved_user_context"] and "private-id" not in str(data)
    assert data["pending_lookup"] == "Opening hours"
    assert conversation_check(context, {**provider, "location": "remote"}, enabled) is None
    route = '{"lookup":"Opening hours Harbor Museum"}'
    assert lookup_query(route, context, enabled) is None
    context["instruction"] = "Harbor Museum"
    assert lookup_query(route, context, enabled) == "Opening hours Harbor Museum"
    assert lookup_query(route, context, {"web_search": {"enabled": False}}) is None
    assert lookup_query(route, context, {"web_search": {"enabled": True, "query": "other"}}) is None


def test_pending_question_survives_side_turns_and_stops_after_search(
    monkeypatch,
    managed_model,  # noqa: F811
    site,
    provider,
):
    original = "What does this artist make in the studio?"
    checks = []

    async def stream(self, **params):
        messages = params["messages"]
        system = messages[0]["content"]
        if system.startswith("Classify the last user"):
            data = json.loads(messages[-1]["content"])
            checks.append(data)
            if data["instruction"] == original:
                yield '{"clarify":"Which artist?"}'
            elif data["instruction"] == "My favorite":
                yield '{"lookup":"studio invented"}'
            elif data["instruction"] == QUERY:
                yield json.dumps({"lookup": "studio " + QUERY})
            else:
                yield '{"chat":true}'
        elif system.startswith("Extract the public subject"):
            yield '{"clarify":"Please type the artist name?"}'
        elif "exact passage" in system:
            assert original in json.loads(messages[-1]["content"])["previous"]
            yield json.dumps(
                {"answer": "hand-blown glass", "quote": "Elena Cloudsmith makes hand-blown glass"}
            )
        else:
            yield "The artist makes glass." if "selected_passage" in str(messages) else "Hello."

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        web = {"enabled": True, "discovery": "engines"}
        queued = submit(
            client,
            original,
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search=web,
        )
        drain()
        assert root_state(queued)["lookup_needs_detail"]
        path = "/api/chat/conversations/" + queued["conversation_id"]

        def reply(content):
            response = client.post(path + "/messages", json={"content": content, "web_search": web})
            assert response.status_code == 202
            drain()
            return root_state({"run": response.json()})

        assert reply("My favorite")["lookup_needs_detail"]
        for n in range(3):
            assert reply(f"Hello again {n}")["controller_outcome"] == "replied"
        assert not provider
        assert reply(QUERY)["controller_outcome"] == "replied"
        assert checks[-1]["pending_lookup"] == original
        assert original not in str(checks[-1]["recent_context"])
        assert provider == ["studio " + QUERY]
        assert URL in str(client.get(path).json()["messages"][-1])
        with session_factory()() as db:
            following = client.post(path + "/messages", json={"content": "Thanks", "web_search": web})
            assert following.status_code == 202
            assert "pending_lookup" not in db.get(Run, following.json()["id"]).parameters


@pytest.mark.parametrize(
    "date_label", ["01.01.2027", "09/02/2027", "07 March", "1.1.2027", "20.12.2026", "31-12-2026"]
)
def test_page_heading_can_supply_subject_for_dated_table_below_introduction(date_label):
    title = "Harbor ferry schedule"
    text = (
        "Harbor ferry schedule and destination guide. "
        + "Service updates. " * 85
        + f"Harbor ferry {date_label} departure 13:15 platform 6. "
        + "Travel information. " * 50
    )
    excerpt = passage(text, keywords(title), title)
    assert f"{date_label} departure 13:15" in excerpt and len(excerpt) <= 700
    assert excerpt in text
    assert passage("Unrelated information. " * 80, keywords(title), title) is None


@pytest.mark.parametrize("bad", ["Next departure at Port Bay?", "Next departure?", "Name the port."])
@pytest.mark.parametrize("repair", ["Which port?", "Next departure from Acme?", "invalid"])
def test_failed_clarification_never_becomes_a_query(monkeypatch, managed_model, provider, bad, repair):  # noqa: F811
    attempts = []

    async def stream(self, **params):
        attempts.append(params["messages"])
        yield json.dumps({"clarify": bad if len(attempts) == 1 else repair})

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with TestClient(app) as client:
        queued = submit(
            client,
            "Next departure?",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search={"enabled": True},
        )
        drain()
        path = "/api/chat/conversations/" + queued["conversation_id"]
        answer = client.get(path).json()["messages"][-1]["content"]
        assert root_state(queued)["lookup_needs_detail"]
        assert len(attempts) == 2 and not provider
        assert answer not in {bad, "Next departure from Acme?", "invalid"}
        if repair == "Which port?":
            assert answer == repair
        assert "Port Bay" not in str(attempts[1])


def test_only_scoped_recall_can_extend_a_compact_query():
    context = {
        "instruction": "Opening hours?",
        "saved_user_context": {"sources": [{"id": "internal-id", "content": "Favorite museum is Salt Bay."}]},
        "tools": {"chat.reply": {}, "web.search": {}},
    }
    policy = {"web_search": {"enabled": True}, "memory_lookup": "auto"}
    route = '{"lookup":"Opening hours Salt Bay"}'
    assert lookup_query(route, context, policy) == "Opening hours Salt Bay"
    for other in ("Salt Bay", "Opening hours Atlantis", "Opening internal-id"):
        assert not lookup_query(json.dumps({"lookup": other}), context, policy)
    for web in ({"enabled": False}, {"enabled": True, "query": "custom"}):
        assert not lookup_query(route, context, {**policy, "web_search": web})
    assert not lookup_query(route, context, {**policy, "mcp_capabilities": ["research"]})
    assert not lookup_query(route, {**context, "saved_user_context": None}, policy)


@pytest.mark.parametrize("confirm", [False, True])
def test_search_uses_recalled_words_and_waits_for_exact_consent(
    monkeypatch,
    managed_model,  # noqa: F811
    provider,
    site,
    confirm,  # noqa: F811
):  # noqa: F811
    from app.memory import upsert_memory

    async def stream(self, **params):
        system = params["messages"][0]["content"]
        if system.startswith("Classify the last user"):
            assert QUERY in params["messages"][-1]["content"]
            yield json.dumps({"lookup": "studio " + QUERY})
        elif "exact passage" in system:
            yield json.dumps({"answer": "glass", "quote": "Elena Cloudsmith makes hand-blown glass"})
        else:
            yield "The artist makes glass."

    monkeypatch.setattr(LocalChatProvider, "stream", stream)
    with session_factory()() as db:
        upsert_memory(
            db, scope="global", content=f"My favorite artist is {QUERY}. My other interest is chess."
        )
        db.commit()
    with TestClient(app) as client:
        url = "/api/memory/personal/settings"
        prefs = client.get(url).json()
        assert prefs["confirm_web_search"] is False
        if confirm:
            payload = dict(use=True, learn=False, expected_revision=prefs["revision"])
            saved = client.put(url, json={**payload, "confirm_web_search": True}).json()
            assert saved["confirm_web_search"] is True
            assert client.put(url, json=payload).status_code == 409
            assert client.put(url, json={**payload, "expected_revision": saved["revision"]}).json()[
                "confirm_web_search"
            ]
        web = {"enabled": True, "discovery": "engines"}
        queued = submit(
            client,
            "What does my favorite artist make in the studio?",
            selection={"execution_mode": "assistant", "model": managed_model["model"]},
            web_search=web,
        )
        drain()
        path = "/api/chat/conversations/" + queued["conversation_id"]
        if confirm:
            last = client.get(path).json()["messages"][-1]
            assert not provider and not root_state(queued)["controller_steps"]
            assert last["metadata"]["proposed_web_query"] == "studio " + QUERY
            approved = last["metadata"]["proposed_web_query"]
            response = client.post(
                path + "/messages", json={"content": approved, "web_search": {**web, "query": approved}}
            )
            assert response.status_code == 202, response.text[:300]
            queued = {"run": response.json()}
            drain()
        assert root_state(queued)["controller_outcome"] == "replied"
        assert provider == ["studio " + QUERY]
        assert URL in str(client.get(path).json()["messages"][-1])


def test_dated_excerpt_includes_values_beyond_a_window_boundary():
    title = "Harbor ferry schedule"
    text = (
        title
        + " "
        + "Notice. " * 76
        + "Harbor ferry 07 March. "
        + "Schedule details. " * 4
        + "Departure at 09:30."
        + " More information." * 30
    )
    excerpt = passage(text, keywords(title), title)
    assert excerpt in text and len(excerpt) <= 700
    assert "07 March" in excerpt and "Departure at 09:30" in excerpt
