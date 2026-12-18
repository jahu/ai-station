"""Small, anonymous HTTPS reader for explicitly enabled interactive discovery."""

import asyncio
import base64
import io
import re
from dataclasses import dataclass
from functools import cache
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from PIL import Image, ImageOps

from app.http_fetch import REDIRECTS, pinned_request, public_addresses, public_url

BOT = "LocaluneBot"
HEADERS = {"User-Agent": f"{BOT}/1.0 (+https://localune.dev)", "Accept-Encoding": "identity"}
HTML = {"text/html", "application/xhtml+xml"}
IMAGES = {"image/jpeg", "image/png", "image/webp"}


def clean_url(value, *, origin=None):
    """No query tokens, credentials, nonstandard ports or cross-site subresources."""
    if not public_url(value):
        return None
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or parts.port not in (443, None)
        or parts.query
        or "@" in parts.netloc
        or not re.fullmatch(r"[a-z0-9.-]+", parts.hostname or "")
        or len(parts.path) > 512
    ):
        return None
    if origin and parts.hostname != urlsplit(origin).hostname:
        return None
    return parts._replace(fragment="").geturl()


def same_site_redirect(url, location):
    target = clean_url(urljoin(url, location))
    if target and urlsplit(target).hostname.removeprefix("www.") == urlsplit(url).hostname.removeprefix(
        "www."
    ):
        return target
    return None


@cache
def tls_context():
    # Share trust roots, never HTTP pools, cookies or authenticated sessions.
    return httpx.create_ssl_context(trust_env=False)


async def _get(url, types, cap):
    """Resolve and pin anew for every request. Never follow a redirect in httpx."""
    host = urlsplit(url).hostname
    addresses = await public_addresses(host)
    for address in sorted(addresses, key=lambda a: ":" in a)[:2]:
        target, headers, extensions = pinned_request(url, address)
        try:
            async with httpx.AsyncClient(
                timeout=2.5, headers=HEADERS, verify=tls_context(), trust_env=False, follow_redirects=False
            ) as client:
                async with client.stream("GET", target, headers=headers, extensions=extensions) as response:
                    status = response.status_code
                    if status in REDIRECTS:
                        return status, response.headers.get("location", ""), b""
                    if status != 200:
                        return status, "", b""
                    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if (
                        mime not in types
                        or response.headers.get("content-encoding", "identity").lower() != "identity"
                    ):
                        raise ValueError("Unsupported crawl response")
                    if types == HTML and any(
                        flag in response.headers.get("x-robots-tag", "").lower()
                        for flag in ("noindex", "nosnippet", "none", "noimageindex")
                    ):
                        return 403, "", b""
                    body = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=32768):
                        body.extend(chunk)
                        if len(body) > cap:
                            if types == HTML:
                                return status, "", bytes(body[:cap])
                            raise ValueError("Crawl response too large")
                    return status, "", bytes(body)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            continue
    raise ValueError("Could not reach site")


@dataclass
class Page:
    url: str
    title: str
    text: str
    image: str = ""
    links: tuple = ()


class Extract(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.paragraphs = []
        self.paragraph = None
        self.text = []
        self.meta = {}
        self.links = []
        self.image = ""
        self.skip = ""
        self.in_title = False
        self.href = ""

    def handle_starttag(self, tag, attrs):
        if self.skip and not (self.skip == "nav" and tag == "a"):
            return
        a = dict(attrs)
        if tag in {"script", "style", "noscript", "svg", "template", "nav", "footer", "form"}:
            self.skip = tag
        elif tag == "p":
            self.paragraph = []
        elif tag == "title":
            self.in_title = True
        elif tag == "meta" and a.get("content"):
            key = (a.get("property") or a.get("name") or "").lower()
            self.meta[key] = a["content"][:1000]
        elif tag == "a" and "nofollow" not in (a.get("rel") or "").lower():
            self.href = a.get("href") or ""
        elif tag == "img" and a.get("alt") and not self.image:
            self.image = a.get("src") or ""

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        if tag == "p" and self.paragraph is not None:
            value = " ".join(self.paragraph)
            if len(value) >= 75:
                self.paragraphs.append(value)
            self.paragraph = None
        if tag == "title":
            self.in_title = False
        if tag == "a":
            self.href = ""

    def handle_data(self, data):
        if self.skip == "nav" and self.href and data.strip() and len(self.links) < 120:
            self.links.append((self.href, " ".join(data.split())[:140]))
        if not self.skip and data.strip():
            value = " ".join(data.split())
            (self.title if self.in_title else self.text).append(value)
            if self.paragraph is not None:
                self.paragraph.append(value)
            if self.href and len(self.links) < 120:
                self.links.append((self.href, value[:140]))

    def page(self, url):
        flags = self.meta.get("robots", "").lower()
        if "noindex" in flags or "nosnippet" in flags or "none" in flags:
            return None
        title = " ".join(self.title) or self.meta.get("og:title", "")
        description = self.meta.get("description") or self.meta.get("og:description", "")
        content = " ".join(dict.fromkeys([description, *self.paragraphs[:4], " ".join(self.text)])).strip()
        if not title or len(content) < 45:
            return None
        image = self.meta.get("og:image") or self.meta.get("twitter:image") or self.image
        if "noimageindex" in flags:
            image = ""
        return Page(
            url, title[:200], content[:50000], image, tuple(self.links) if "nofollow" not in flags else ()
        )


class Crawl:
    """One search owns its own robots policies, visited set and connection budget."""

    def __init__(self):
        self.policies = {}
        self.locks = {}
        self.visited = set()
        self.requests = 0
        self.slots = asyncio.Semaphore(5)

    async def get(self, url, types, cap):
        if self.requests >= 30:
            raise ValueError("Search request budget reached")
        self.requests += 1
        return await _get(url, types, cap)

    async def allowed(self, url):
        host = urlsplit(url).hostname
        async with self.locks.setdefault(host, asyncio.Lock()):
            if host not in self.policies:
                result = RobotFileParser()
                self.policies[host] = result
                policy_url = f"https://{host}/robots.txt"
                types = {"text/plain", "text/html"}
                status, location, body = await self.get(policy_url, types, 128 * 1024)
                if status in REDIRECTS and location:
                    target = same_site_redirect(policy_url, location)
                    if not target or urlsplit(target).path != "/robots.txt":
                        return False
                    status, _, body = await self.get(target, types, 128 * 1024)
                if status in (404, 410):
                    result.allow_all = True
                elif status == 200:
                    result.parse(body.decode("utf8", "replace").splitlines())
            policy = self.policies[host]
            return policy.can_fetch(BOT, url) and not policy.crawl_delay(BOT) and not policy.request_rate(BOT)

    async def sitemap(self, page, words):
        """Read at most one advertised map on a relevant site. Never follow nested maps."""
        try:
            async with asyncio.timeout(1.5):
                policy = self.policies[urlsplit(page.url).hostname]
                for location in (policy.site_maps() or [])[:3]:
                    url = clean_url(location, origin=page.url)
                    if not url or not await self.allowed(url):
                        continue
                    status, _, data = await self.get(url, {"text/xml", "application/xml"}, 256 * 1024)
                    if status != 200:
                        return []
                    # Only use literal loc elements. No XML entities, DTD processing or external resources.
                    links = []
                    for text in re.findall(
                        r"<loc>\s*([^<>]{1,512})</loc>", data.decode("utf8", "replace"), re.I
                    )[:1500]:
                        target = clean_url(unescape(text.strip()), origin=page.url)
                        if target and target != page.url and not target.endswith((".xml", ".gz")):
                            tokens = set(re.findall(r"[^\W_]+", urlsplit(target).path.casefold()))
                            score = len(tokens.intersection(words))
                            if score:
                                links.append((score, target))
                    return sorted(links, reverse=True)[:3]
        except (TimeoutError, ValueError, OSError, httpx.InvalidURL, httpx.HTTPError):
            return []
        return []

    async def read(self, url):
        async with self.slots:
            try:
                async with asyncio.timeout(6):
                    for _ in range(3):
                        url = clean_url(url)
                        if not url or url in self.visited:
                            return None
                        self.visited.add(url)
                        if not await self.allowed(url):
                            return None
                        status, location, body = await self.get(url, HTML, 512 * 1024)
                        if status in REDIRECTS and location:
                            target = same_site_redirect(url, location)
                            if not target:
                                return None
                            url = target
                            continue
                        if status == 200:
                            parsed = Extract()
                            try:
                                parsed.feed(body.decode("utf8", "replace"))
                                parsed.close()
                            except (AssertionError, ValueError):
                                return None
                            return parsed.page(url)
                        break
            except (TimeoutError, ValueError, OSError, httpx.InvalidURL, httpx.HTTPError, OverflowError):
                return None

    async def preview(self, page):
        if not page.image:
            return None
        try:
            async with asyncio.timeout(2):
                image = clean_url(urljoin(page.url, page.image), origin=page.url)
                if not image or not await self.allowed(image):
                    return None
                status, _, body = await self.get(image, IMAGES, 2 * 1024 * 1024)
                if status == 200:
                    return await asyncio.to_thread(thumbnail, body)
        except (TimeoutError, ValueError, OSError, httpx.InvalidURL, httpx.HTTPError, OverflowError):
            return None


def thumbnail(body):
    """Only locally reencoded JPEG pixels go to the UI, never remote markup or metadata."""
    try:
        with Image.open(io.BytesIO(body), formats=["JPEG", "WEBP", "PNG"]) as im:
            if im.width * im.height > 8000000 or min(im.size) < 72 or getattr(im, "n_frames", 1) != 1:
                return None
            im.thumbnail((352, 224))
            small = ImageOps.exif_transpose(im).convert("RGB")
            out = io.BytesIO()
            small.save(out, "JPEG", quality=78, optimize=True)
            if out.tell() <= 24000:
                return base64.b64encode(out.getvalue()).decode("ascii")
    except (ValueError, OSError, Image.DecompressionBombError):
        return None
