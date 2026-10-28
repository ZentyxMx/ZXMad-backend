"""Network seal: MAD's HTTP client only reaches the hosts of its configured model endpoints
(plus `MAD_SEAL_EXTRA_HOSTS`). Any other destination fails before a byte leaves the process,
so a prompt-injected URL cannot become an exfiltration channel. Docker adds a second layer:
the data services live on an `internal` network without internet access.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from .config import Settings


class SealViolation(httpx.ConnectError):
    """Raised for destinations outside the seal."""


def allowed_hosts(settings: Settings) -> frozenset[str]:
    hosts = {(urlsplit(e.url).hostname or "").lower() for e in settings.endpoints()}
    if settings.media_enabled:
        hosts |= {(urlsplit(u).hostname or "").lower() for u in (settings.media_url, settings.media_status_url)}
    if settings.comfyui_enabled:
        hosts.add((urlsplit(settings.comfyui_url).hostname or "").lower())
    if settings.ollama_url:
        hosts.add((urlsplit(settings.ollama_url).hostname or "").lower())
    hosts |= {h.strip().lower() for h in settings.seal_extra_hosts if h.strip()}
    hosts.discard("")
    return frozenset(hosts)


class SealedTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, hosts: frozenset[str]):
        self.inner = inner
        self.hosts = hosts

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host not in self.hosts:
            raise SealViolation(f"blocked by the network seal: {host or '?'}", request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def sealed_client(settings: Settings, inner: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    transport = inner or httpx.AsyncHTTPTransport()
    if settings.seal_enabled:
        transport = SealedTransport(transport, allowed_hosts(settings))
    return httpx.AsyncClient(transport=transport)
