"""Query-scoped web index. Only the approved public query enters discovery."""

import asyncio
import math
import re
import sqlite3
import unicodedata
from contextlib import closing
from urllib.parse import quote, urljoin, urlsplit

from app.db import utcnow
from app.providers import ProviderError
from app.web_crawler import Crawl, Page, clean_url
from app.web_search import _STOP, terms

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


def start_urls(query, words):
    """Short terms suggest public roots, never proof that a page matches."""
    if site := SITE.search(query):
        url = clean_url("https://" + site[1] + "/")
        return [url] if url else []
    if not words:
        return []
    urls = []
    for token in query.split():
        if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", token.lower()):
            urls.append(f"https://{token.lower()}/")
    tokens = [w for w in re.findall(r"[^\W_]+", query) if normalize(w) in words]
    if tokens and len(tokens) <= 5:
        title = "_".join([tokens[0][:1].upper() + tokens[0][1:], *tokens[1:]])
        urls.extend(f"https://{lang}.wikipedia.org/wiki/{quote(title)}" for lang in ("pl", "en"))
        # Article titles are case-sensitive, even for an all-lowercase query.
        if len(tokens) == 2 and all(word.islower() for word in tokens):
            name = "_".join(word.capitalize() for word in tokens)
            urls.extend(f"https://{lang}.wikipedia.org/wiki/{quote(name)}" for lang in ("pl", "en"))
        alternative = "_".join(alternate(word) for word in tokens)
        if alternative != "_".join(tokens):
            urls.append("https://pl.wikipedia.org/wiki/" + quote(alternative[:1].upper() + alternative[1:]))
    labels = [w for w in words[:3] if re.fullmatch("[a-z][a-z0-9]{1,40}", w)]
    if labels:
        # Agencies and open projects often use a short acronym as their host.
        for term in tokens[:2]:
            if term.isupper() and term.lower() in labels and len(term) >= 3:
                urls.extend(f"https://{term.lower()}.{suffix}/" for suffix in ("gov", "org"))
        for word in labels:
            if word != alternate(word):
                urls.append(f"https://{alternate(word)}.pl/")
        urls.append(f"https://{labels[0]}.org/")
        for label in dict.fromkeys([*reversed(labels), "".join(labels)]):
            if len(label) <= 63:
                urls.extend(f"https://{label}.{suffix}/" for suffix in ("com", "pl"))
    return list(dict.fromkeys(urls))[:11]


def rank(words, pages):
    """Index overlapping passages, reward phrases and require topic coverage."""
    if not words or not pages:
        return []
    vocabulary = set(words)
    variants = {word: {word, alternate(word)} for word in vocabulary}
    required = math.ceil(len(words) * 0.7)
    candidates = {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE passages USING fts5(title, body, page UNINDEXED, start UNINDEXED)")
        for i, page in enumerate(pages):
            title = normalize(page.title)
            for start in range(0, len(page.text), 500):
                db.execute(
                    "INSERT INTO passages VALUES(?,?,?,?)",
                    (title, normalize(page.text[start : start + 700]), i, start),
                )
        match = " OR ".join('"' + w.replace('"', '""') + '"' for w in sorted(set.union(*variants.values())))
        for title, body, i, start, bm25 in db.execute(
            "SELECT title,body,page,start,bm25(passages,5,1) FROM passages WHERE passages MATCH ?", (match,)
        ):
            passage = set((title + " " + body).split())
            hits = {word for word, forms in variants.items() if forms & passage}
            exact_count = len(vocabulary & passage)
            # An extra qualifier can be absent, but a generic first name
            # plus the qualifier cannot stand in for the subject.
            subject = len(words) == 3 and (" " + " ".join(words[:2]) + " ") in (" " + title + " ")
            if len(hits) < required and not subject:
                continue
            phrase = " " + " ".join(words) + " "
            exact = phrase in f" {title} " or phrase in f" {body} "
            title_terms = set(title.split())
            lead = start == 0 and (
                subject or all(title_terms.intersection(forms) for forms in variants.values())
            )
            score = (
                len(hits),
                exact_count,
                lead,
                exact,
                len(vocabulary.intersection(title.split())),
                len(vocabulary.intersection(body.split())),
                -len(title.split()) if exact else 0,
                -bm25,
                -start,
            )
            if i not in candidates or score > candidates[i][0]:
                candidates[i] = (score, start)
    ranked = []
    seen = set()
    for i, (score, start) in sorted(candidates.items(), key=lambda item: item[1][0], reverse=True):
        page = pages[i]
        host = urlsplit(page.url).hostname.removeprefix("www.")
        if host in seen:
            continue
        seen.add(host)
        snippet = page.text[start : start + 700]
        if start:
            snippet = "… " + snippet.partition(" ")[2][:698]
        ranked.append(
            (
                page,
                {"title": page.title, "url": page.url, "snippet": snippet, "matched": len(words) == score[0]},
            )
        )
        if len(ranked) == 5:
            break
    return ranked


def neighbors(pages, words):
    links = []
    for page in pages:
        if urlsplit(page.url).path != "/":
            continue
        for href, title in page.links:
            try:
                url = clean_url(urljoin(page.url, href), origin=page.url)
            except ValueError:
                continue
            if not url or url == page.url:
                continue
            coverage = len(set(words).intersection(normalize(title + " " + href).split()))
            if coverage:
                links.append((coverage, -len(url), url))
    return list(dict.fromkeys(url for _, _, url in sorted(links, reverse=True)))[:3]


async def collect(crawl, urls, seconds, *, grace=0):
    tasks = [asyncio.create_task(crawl.read(url)) for url in urls]
    if not tasks:
        return []
    try:
        done, pending = await asyncio.wait(tasks, timeout=seconds)
        pages = [page for task in tasks if task in done and (page := task.result())]
        # Give slow publishers a short extra window only if we still have
        # nothing. Never repeat a request or delay an existing result for this.
        if grace and pending and not pages:
            finished, _ = await asyncio.wait(pending, timeout=grace)
            pages = [page for task in tasks if task in finished and (page := task.result())]
        return pages
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def discover(query, *, supplement=None):
    words = keywords(query)
    crawl = Crawl()
    pages = await collect(crawl, start_urls(query, words), 4.5, grace=1.5)
    more = neighbors(pages, words)
    # Explore relevant publishers beyond their home page. Never expand a sitemap index recursively.
    publishers = [
        p
        for p in pages
        if urlsplit(p.url).path == "/"
        and (SITE.search(query) or set(words).intersection(normalize(p.title).split()))
        and not set(words).issubset(normalize(p.title).split())
    ]
    if publishers:
        maps = await asyncio.gather(*(crawl.sitemap(p, words) for p in publishers[:2]))
        suggestions = sorted((pair for group in maps for pair in group), reverse=True)
        more = list(dict.fromkeys([*(url for _, url in suggestions), *more]))[:3]
    if more and (len(words) > 1 or SITE.search(query)):
        pages.extend(await collect(crawl, more, 2))
    hits = await asyncio.to_thread(rank, words, pages)
    direct_urls = {page.url for page in pages}
    partial = False
    supplemented = False
    if supplement and not SITE.search(query) and (not hits or not hits[0][1]["matched"]):
        supplemented = True
        try:
            async with asyncio.timeout(7):
                response = await supplement(query)
            partial = response["partial"]
            # Treat snippets as leads. Do not fetch arbitrary URLs from the provider.
            for row in response["sources"]:
                if row["url"] not in direct_urls:
                    pages.append(Page(row["url"], row["title"], row["snippet"]))
            hits = await asyncio.to_thread(rank, words, pages)
        except (TimeoutError, ProviderError):
            partial = True
    previews = {}
    if hits:
        images = await asyncio.gather(*(crawl.preview(page) for page, _ in hits[:3]))
        previews = {page.url: image for (page, _), image in zip(hits, images) if image}
    sources = []
    for i, (page, item) in enumerate(hits, 1):
        item.pop("matched")
        sources.append({**item, "id": i, "origin": "page" if page.url in direct_urls else "snippet"})
    return {
        "query": query,
        "provider": "localune",
        "searched_at": utcnow().isoformat(),
        "sources": sources,
        "partial": partial,
        "supplemented": supplemented,
        "pages_read": len(direct_urls),
    }, previews
