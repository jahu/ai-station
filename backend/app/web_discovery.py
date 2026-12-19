"""Filter federated search results. Never infer domains or build a local index."""

import asyncio
import math
import re
import unicodedata
from urllib.parse import urlsplit

from app.db import utcnow
from app.providers import ProviderError
from app.web_crawler import Crawl
from app.web_search import _STOP, public_link, terms

SITE = re.compile(r"(?i)(?:^|\s)site:([a-z0-9.-]+)(?=\s|$)")
NOISE = set(
    "kim kto kogo czym jakie jaki jest wyszukaj znajdz informacje sprawdz sieci temat internet internecie search find look about information web online aktualny obecny obecnie aktualnie aktualnym obecnym current currently".split()
)


def normalize(value):
    text = unicodedata.normalize("NFKD", value.casefold().replace("ł", "l"))
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


def keywords(query):
    topic = SITE.sub(" ", query)
    useful = terms(topic) - NOISE
    selected = [
        t
        for t in normalize(topic).split()
        if t in useful or (len(t) == 2 and t not in _STOP and t not in NOISE)
    ]
    return list(dict.fromkeys(selected))[:16]


def alternate(word):
    # Preserve the original spelling. Also try a conservative Polish case
    # ending or English plural for long nouns when the exact form is absent.
    for ending in ("ami", "ach", "owi", "em", "s"):
        base = word.removesuffix(ending)
        if base != word and len(base) >= 5 and not base.endswith("s"):
            return base
    return word


def score(words, title, text):
    """Require coverage within a result, never across unrelated pages."""
    heading = normalize(title)
    content = normalize(text)
    tokens = set((heading + " " + content).split())
    hits = {word for word in words if word in tokens or alternate(word) in tokens}
    if not words or len(hits) < math.ceil(len(words) * 0.7):
        return None
    phrase = " " + " ".join(words) + " "
    return (
        len(hits),
        len(set(words) & tokens),
        phrase in f" {heading} ",
        phrase in f" {content} ",
        len(set(words) & set(heading.split())),
    )


def rank(query, rows):
    words = keywords(query)
    site = SITE.search(query)
    ranked = []
    for position, row in enumerate(rows):
        url = public_link(row.get("url"))
        if not url or not row.get("title"):
            continue
        host = urlsplit(url).hostname.lower().removeprefix("www.")
        if site and host != site[1].lower().removeprefix("www."):
            continue
        weight = score(words, row["title"], row["snippet"])
        if weight:
            # A matching publisher and multiple independent search rankings
            # matter more than a verbatim phrase on a low-ranked result.
            coverage, exact, in_title, in_text, title_terms = weight
            authority = bool(set(host.split(".")).intersection(words))
            consensus = len(set(row.get("engines", [])))
            priority = 1 / (1 + position) + 0.8 * authority + 0.2 * in_title + 0.1 * in_text
            ranked.append(((coverage, exact, consensus, priority), title_terms, host, row))
    # Keep upstream order for ties. Duplicated syndication does not add evidence.
    seen_hosts, seen_text = set(), set()
    sources = []
    for _, _, host, row in sorted(ranked, key=lambda item: item[:2], reverse=True):
        snippet = normalize(row["snippet"])[:135]
        if host in seen_hosts or (snippet and snippet in seen_text):
            continue
        seen_hosts.add(host)
        seen_text.add(snippet)
        sources.append({**row, "origin": "snippet"})
        if len(sources) == 5:
            break
    return sources


def passage(text, words, title=""):
    """Prefer a tight match near actual data over a page-wide list of topics."""
    best = None
    # Tables frequently repeat the subject only in the page heading. Require
    # overlap in the body too, and never assemble a quote from disjoint spans.
    for start in range(0, len(text), 280):
        window = text[start : start + 700]
        weight = score(words, title, window)
        if not weight:
            continue
        tokens = set(normalize(window).split())
        hits = {word for word in words if word in tokens or alternate(word) in tokens}
        if len(hits) < min(2, len(words)):
            continue
        # A nearby date and a separate value are useful evidence for a
        # specific period. The reader still has to verify which date it is.
        date_offset = None
        for match in re.finditer(r"(?<![\d:])(?:0?[1-9]|[12]\d|3[01])(?:[./-]\d{1,2}| [^\W\d_]{3,})", window):
            pos = match.start()
            near = set(normalize(window[max(0, pos - 80) : pos]).split())
            end = start + match.end()
            if len(hits & near) >= 2 and any(c.isdigit() for c in text[end : end + 100]):
                date_offset = pos
                break
        priority = (weight[:2], date_offset is not None, len(hits), weight[3])
        if not best or priority > best[0]:
            best = priority, start, weight, date_offset
    if not best:
        return None
    _, start, weight, date_offset = best
    if date_offset is not None:
        # Keep the label and the values after it together, even across a window boundary.
        left = start + max(0, date_offset - 220)
        if left > start:
            left = max(start, text.rfind(" ", start, left) + 1)
        return text[left : left + 700]
    excerpt = text[start : start + 700]
    # Anchor on the first distinctive term and keep whole words. Offsets
    # refer to the original text, including accents and punctuation.
    for token in re.finditer(r"[^\W_]+", excerpt):
        if normalize(token[0]) in words:
            left = max(0, start + token.start() - 150)
            if left:
                left = text.rfind(" ", 0, left) + 1
            focused = text[left : left + 695]
            if left + len(focused) < len(text):
                focused = focused.rpartition(" ")[0] + " …"
            if (value := score(words, title, focused)) and value >= weight:
                return ("… " if left else "") + focused
            break
    return excerpt


async def enrich(reader, item, words):
    """One bounded read of an actual search result, with a snippet fallback."""
    try:
        async with asyncio.timeout(2.5):
            page = await reader.read(item["url"])
            if not page:
                return None
            excerpt = passage(page.text, words, page.title)
            if excerpt:
                item.update(title=page.title, snippet=excerpt, origin="page")
            if excerpt or score(words, page.title, ""):
                return await reader.preview(page)
    except TimeoutError:
        pass
    return None


async def discover(query, *, mode):
    from app.web_search import search

    result = {
        "query": query,
        "provider": "searxng",
        "searched_at": utcnow().isoformat(),
        "sources": [],
        "partial": False,
        "pages_read": 0,
    }
    # The retired local-only grant never authorized forwarding a query.
    if mode == "local":
        return {**result, "unavailable": "refresh"}, {}
    try:
        response = await search(query, interactive=True)
    except ProviderError:
        return {**result, "partial": True, "unavailable": "provider"}, {}
    sources = rank(query, response["sources"])
    previews = {}
    if mode in {"engines", "hybrid"} and sources:
        reader = Crawl()
        words = keywords(query)
        images = await asyncio.gather(*(enrich(reader, row, words) for row in sources[:3]))
        previews = {row["url"]: image for row, image in zip(sources, images) if image}
    # Titles alone and bare navigational hits cannot ground an answer.
    sources = [row for row in sources if row["snippet"].strip()]
    result["sources"] = [dict(row, id=i) for i, row in enumerate(sources, 1)]
    result["partial"] = response["partial"]
    result["pages_read"] = sum(row["origin"] == "page" for row in sources)
    return result, previews
