"""Web pages for the research agent (P5-01..03), behind MAD_RESEARCH_WEB_ENABLED.

Only HTTPS pages on the operator's allowlist (`MAD_RESEARCH_DOMAINS`: exact hosts or `*.example.com`),
through a sealed client of their own that also checks every redirect. MAD reads the page's text: no
JavaScript, no cookies kept, no downloads, bounded size and time. What a page says is third-party
data: it reaches the agent framed as untrusted, after the Safety Guard, and it is cited like any
other excerpt (`[S#]`, with its URL and retrieval time) so the verifier checks claims against it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from .models import now_ms
from .seal import SealViolation

MAX_BYTES = 1_000_000
MAX_TEXT = 60_000
CHUNK = 1_100
TIMEOUT_S = 15
SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "object", "head"}
BLOCK_TAGS = {"p", "div", "li", "br", "tr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "td"}


class WebError(Exception):
    pass


@dataclass
class Page:
    url: str
    host: str
    title: str
    text: str
    retrieved_at: int


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_text(html: str) -> tuple[str, str]:
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    text = "\n".join(line for line in lines if line)
    return " ".join(parser.title.split())[:200], text[:MAX_TEXT]


def host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for rule in allowed:
        rule = rule.strip().lower()
        if rule.startswith("*.") and host.endswith(rule[1:]) and host != rule[2:]:
            return True
        if host == rule:
            return True
    return False


class _AllowlistTransport(httpx.AsyncBaseTransport):
    """Every request, redirects included, must stay on the allowlist and on HTTPS."""

    def __init__(self, inner: httpx.AsyncBaseTransport, allowed: list[str]):
        self.inner = inner
        self.allowed = allowed

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https" or not host_allowed(request.url.host or "", self.allowed):
            raise SealViolation(f"blocked by the research allowlist: {request.url.host or '?'}", request=request)
        return await self.inner.handle_async_request(request)


class WebResearch:
    def __init__(self, allowed: list[str], transport: httpx.AsyncBaseTransport | None = None):
        self.allowed = [a for a in allowed if a.strip()]
        self.http = httpx.AsyncClient(
            transport=_AllowlistTransport(transport or httpx.AsyncHTTPTransport(), self.allowed),
            follow_redirects=True,
            max_redirects=3,
            timeout=httpx.Timeout(TIMEOUT_S),
            headers={"User-Agent": "MAD-research/1.0", "Accept": "text/html, text/plain;q=0.9"},
        )

    def check(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise WebError("only https:// addresses can be read")
        if parts.username or parts.password:
            raise WebError("addresses with credentials are not read")
        if not host_allowed(parts.hostname, self.allowed):
            raise WebError(f"{parts.hostname} is not on the research allowlist")
        return parts.hostname.lower()

    async def fetch(self, url: str) -> Page:
        self.check(url)
        try:
            async with self.http.stream("GET", url) as r:
                if r.status_code != 200:
                    raise WebError(f"the page answered {r.status_code}")
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind not in ("text/html", "text/plain", "application/xhtml+xml"):
                    raise WebError(f"not a web page ({kind or 'unknown type'})")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise WebError("the page is too large")
                final = str(r.url)
                encoding = r.encoding or "utf-8"
        except SealViolation as e:
            raise WebError(str(e)) from e
        except httpx.HTTPError as e:
            raise WebError(f"the page could not be read ({type(e).__name__})") from e
        raw = body.decode(encoding, errors="replace")
        title, text = html_text(raw) if kind != "text/plain" else ("", raw[:MAX_TEXT])
        return Page(final, urlsplit(final).hostname or "", title, text, now_ms())


def best_chunks(text: str, query: str, k: int = 3) -> list[tuple[int, str, float]]:
    """The page's passages that share most words with the query, in reading order."""
    paragraphs = [p for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for p in paragraphs:
        if current and len(current) + len(p) > CHUNK:
            chunks.append(current)
            current = ""
        current = f"{current}\n{p}".strip()
    if current:
        chunks.append(current)
    words = {w for w in re.findall(r"\w{3,}", query.lower())}
    scored = [
        (i, c, float(sum(1 for w in re.findall(r"\w{3,}", c.lower()) if w in words))) for i, c in enumerate(chunks)
    ]
    top = sorted(scored, key=lambda item: -item[2])[:k] if words else scored[:k]
    return sorted(top, key=lambda item: item[0])
