"""Integration runtime of MAD 3.0 (Bloque E): the Credential Vault, the registry of connectors, connect /
disconnect / health per employee, and the first concrete connector, Jira Cloud.

- Credentials are encrypted with AES-GCM under `MAD_SECRETS_KEY` (32 bytes, base64) and bound to their
  integration id (associated data), so a row copied to another integration does not decrypt. Without
  the key nothing can be connected (fail-closed). Secrets never reach logs, events or errors.
- A connection is stored only after the service accepted the credentials (`/myself` for Jira).
- Every request goes only to the connected site, which must be HTTPS on an allowed host
  (`*.atlassian.net`, plus `MAD_INTEGRATION_HOSTS`): the model can never point a connector elsewhere.
- Rate limits (429 / Retry-After) and transient 5xx are retried a bounded number of times; a request
  that creates something is never retried after it may have reached the service. Creating an issue is
  reconciled first (a label derived from the action finds an issue a previous attempt already made).

Jira Cloud's issue search is `GET /rest/api/3/search/jql` (the old `/search` was removed in 2025),
paginated with `nextPageToken`; a repeated token stops the loop.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from .models import now_ms
from .store import IntegrationCredentialRow, IntegrationRow, Store

CATALOG: dict[str, dict[str, Any]] = {
    "jira": {
        "name": "Jira Cloud",
        "auth": "apiToken",
        "available": True,
        "tools": ["jira_search", "jira_create_issue"],
    },
    # Listed so clients can show what is coming; connect returns 501 until each connector exists.
    "outlook": {
        "name": "Microsoft Outlook (Graph)",
        "auth": "oauth",
        "available": False,
        "tools": ["email_create_draft", "email_send"],
    },
    "gmail": {"name": "Gmail", "auth": "oauth", "available": False, "tools": ["email_create_draft", "email_send"]},
    "calendar": {
        "name": "Google / Microsoft Calendar",
        "auth": "oauth",
        "available": False,
        "tools": ["calendar_list"],
    },
    "github": {"name": "GitHub", "auth": "oauth", "available": False, "tools": []},
    "slack": {"name": "Slack", "auth": "oauth", "available": False, "tools": []},
}
MAX_PAGES = 5
MAX_RETRIES = 3
MAX_RETRY_AFTER_S = 30.0


class IntegrationError(Exception):
    """`code`: unavailable | not_connected | bad_site | auth | rate_limited | upstream | invalid."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class CredentialVault:
    def __init__(self, key_b64: str | None):
        self.key = None
        if key_b64:
            key = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
            if len(key) != 32:
                raise ValueError("MAD_SECRETS_KEY must be 32 bytes in base64")
            self.key = key
        self.key_id = hashlib.sha256(self.key).hexdigest()[:12] if self.key else None

    @property
    def ready(self) -> bool:
        return self.key is not None

    def seal(self, secret: dict[str, str], bound_to: str) -> tuple[str, str, str]:
        if self.key is None or self.key_id is None:
            raise IntegrationError("unavailable", "credentials cannot be stored: MAD_SECRETS_KEY is not set")
        nonce = os.urandom(12)
        ct = AESGCM(self.key).encrypt(nonce, json.dumps(secret).encode(), bound_to.encode())
        return base64.b64encode(nonce).decode(), base64.b64encode(ct).decode(), self.key_id

    def open(self, nonce: str, ciphertext: str, key_id: str, bound_to: str) -> dict[str, str]:
        if self.key is None or key_id != self.key_id:
            raise IntegrationError("unavailable", "stored credentials were sealed with another key; reconnect")
        try:
            raw = AESGCM(self.key).decrypt(base64.b64decode(nonce), base64.b64decode(ciphertext), bound_to.encode())
        except Exception as e:
            raise IntegrationError("unavailable", "stored credentials do not decrypt; reconnect") from e
        return json.loads(raw)


def check_site(site: str, extra_hosts: frozenset[str]) -> str:
    parts = urlsplit(site.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.port not in (None, 443):
        raise IntegrationError("bad_site", "the site must be an https URL without credentials or ports")
    if not (host.endswith(".atlassian.net") or host in extra_hosts):
        raise IntegrationError("bad_site", "only *.atlassian.net or hosts allowed by the operator")
    return f"https://{host}"


@dataclass
class JiraClient:
    http: httpx.AsyncClient
    site: str
    email: str
    token: str

    def _auth(self) -> dict[str, str]:
        raw = base64.b64encode(f"{self.email}:{self.token}".encode()).decode()
        return {"Authorization": f"Basic {raw}", "Accept": "application/json"}

    async def _request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Any:
        url = f"{self.site}{path}"
        if urlsplit(url).hostname != urlsplit(self.site).hostname:
            raise IntegrationError("bad_site", "request outside the connected site")
        for attempt in range(MAX_RETRIES):
            try:
                r = await self.http.request(method, url, params=params, json=body, headers=self._auth(), timeout=20.0)
            except httpx.HTTPError as e:
                # A create may have reached Jira: never repeat it blind (the caller reconciles).
                if method != "GET" or attempt == MAX_RETRIES - 1:
                    raise IntegrationError("upstream", f"Jira did not answer ({type(e).__name__})") from e
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code == 429 or (r.status_code in (502, 503, 504) and method == "GET"):
                if attempt == MAX_RETRIES - 1:
                    raise IntegrationError("rate_limited", f"Jira answered {r.status_code} too many times")
                try:
                    wait = float(r.headers.get("Retry-After", "1"))
                except ValueError:
                    wait = 1.0
                await asyncio.sleep(min(max(wait, 0.0), MAX_RETRY_AFTER_S))
                continue
            if r.status_code in (401, 403):
                raise IntegrationError("auth", "Jira rejected the credentials or the permission")
            if r.status_code == 404:
                raise IntegrationError("invalid", "Jira did not find it (or the account cannot see it)")
            if r.status_code >= 400:
                detail = ""
                try:
                    errors = r.json()
                    detail = "; ".join(
                        [*errors.get("errorMessages", []), *map(str, errors.get("errors", {}).values())]
                    )[:300]
                except ValueError:
                    pass
                raise IntegrationError("invalid", f"Jira answered {r.status_code}: {detail}".strip())
            return r.json() if r.content else {}
        raise IntegrationError("upstream", "Jira did not answer")

    async def myself(self) -> dict[str, Any]:
        me = await self._request("GET", "/rest/api/3/myself")
        return {"accountId": me.get("accountId"), "displayName": me.get("displayName")}

    async def search(self, jql: str, max_results: int = 20) -> dict[str, Any]:
        fields = "summary,status,assignee,priority,issuetype,updated,labels"
        issues: list[dict[str, Any]] = []
        token: str | None = None
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"jql": jql, "maxResults": min(50, max_results - len(issues)), "fields": fields}
            if token:
                params["nextPageToken"] = token
            page = await self._request("GET", "/rest/api/3/search/jql", params=params)
            for raw in page.get("issues", []):
                f = raw.get("fields") or {}
                issues.append(
                    {
                        "key": raw.get("key"),
                        "summary": f.get("summary"),
                        "status": (f.get("status") or {}).get("name"),
                        "assignee": (f.get("assignee") or {}).get("displayName"),
                        "priority": (f.get("priority") or {}).get("name"),
                        "type": (f.get("issuetype") or {}).get("name"),
                        "updated": f.get("updated"),
                        "url": f"{self.site}/browse/{raw.get('key')}",
                    }
                )
            token = page.get("nextPageToken")
            if page.get("isLast", not token) or not token or token in seen or len(issues) >= max_results:
                break
            seen.add(token)
        return {
            "issues": issues[:max_results],
            "count": len(issues[:max_results]),
            "complete": not token or len(issues) < max_results,
        }

    async def create_issue(
        self, project: str, summary: str, description: str, issue_type: str, labels: list[str], effect_key: str
    ) -> dict[str, Any]:
        """Reconciles first: an issue already carrying this action's label is the same effect."""
        mark = f"mad-{effect_key[:16]}"
        existing = await self.search(f'project = "{project}" AND labels = "{mark}"', 1)
        if existing["issues"]:
            return {"issue": existing["issues"][0], "created": False, "reconciled": True}
        body = {
            "fields": {
                "project": {"key": project},
                "summary": summary,
                "issuetype": {"name": issue_type},
                "labels": [*labels, mark],
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {"type": "paragraph", "content": [{"type": "text", "text": para}]}
                        for para in (description or summary).split("\n\n")
                        if para.strip()
                    ],
                },
            }
        }
        made = await self._request("POST", "/rest/api/3/issue", body=body)
        key = made.get("key")
        return {
            "issue": {"key": key, "summary": summary, "url": f"{self.site}/browse/{key}"},
            "created": True,
            "reconciled": False,
        }


class IntegrationManager:
    def __init__(
        self, store: Store, vault: CredentialVault, http: httpx.AsyncClient, extra_hosts: frozenset[str] = frozenset()
    ):
        self.store = store
        self.vault = vault
        self.http = http
        self.extra_hosts = extra_hosts

    def _row(self, s: Any, employee_id: str, department_id: str, provider: str) -> IntegrationRow | None:
        return s.scalars(
            select(IntegrationRow).where(
                IntegrationRow.owner_id == employee_id,
                IntegrationRow.department_id == department_id,
                IntegrationRow.provider == provider,
            )
        ).first()

    def list(self, employee_id: str, department_id: str) -> list[dict[str, Any]]:
        with self.store.session() as s:
            rows = {
                r.provider: r
                for r in s.scalars(
                    select(IntegrationRow).where(
                        IntegrationRow.owner_id == employee_id, IntegrationRow.department_id == department_id
                    )
                )
            }
        out = []
        for provider, info in CATALOG.items():
            row = rows.get(provider)
            out.append(
                {
                    "provider": provider,
                    **info,
                    "available": info["available"] and self.vault.ready,
                    "connected": bool(row and row.status == "connected"),
                    "account": row.account if row else None,
                    "site": row.site if row else None,
                    "lastCheckAt": row.last_check_at if row else None,
                    "lastError": row.last_error if row else None,
                }
            )
        return out

    def connected(self, employee_id: str, department_id: str) -> frozenset[str]:
        with self.store.session() as s:
            return frozenset(
                s.scalars(
                    select(IntegrationRow.provider).where(
                        IntegrationRow.owner_id == employee_id,
                        IntegrationRow.department_id == department_id,
                        IntegrationRow.status == "connected",
                    )
                )
            )

    async def connect_jira(
        self, employee_id: str, department_id: str, site: str, email: str, token: str
    ) -> dict[str, Any]:
        if not self.vault.ready:
            raise IntegrationError("unavailable", "credentials cannot be stored: MAD_SECRETS_KEY is not set")
        base = check_site(site, self.extra_hosts)
        me = await JiraClient(self.http, base, email, token).myself()  # only verified credentials are kept
        now = now_ms()
        with self.store.session.begin() as s:
            row = self._row(s, employee_id, department_id, "jira")
            if row is None:
                row = IntegrationRow(
                    id=f"in-{uuid.uuid4().hex[:16]}",
                    owner_id=employee_id,
                    department_id=department_id,
                    provider="jira",
                    created_at=now,
                )
                s.add(row)
            row.site, row.account, row.status, row.updated_at, row.last_check_at, row.last_error = (
                base,
                me.get("displayName") or email,
                "connected",
                now,
                now,
                None,
            )
            nonce, ct, key_id = self.vault.seal({"email": email, "token": token}, row.id)
            cred = s.get(IntegrationCredentialRow, row.id)
            if cred is None:
                cred = IntegrationCredentialRow(integration_id=row.id, created_at=now)
                s.add(cred)
            cred.nonce, cred.ciphertext, cred.key_id = nonce, ct, key_id
        return next(i for i in self.list(employee_id, department_id) if i["provider"] == "jira")

    def disconnect(self, employee_id: str, department_id: str, provider: str) -> bool:
        with self.store.session.begin() as s:
            row = self._row(s, employee_id, department_id, provider)
            if row is None:
                return False
            cred = s.get(IntegrationCredentialRow, row.id)
            if cred is not None:
                s.delete(cred)
            s.delete(row)
            return True

    async def jira(self, employee_id: str, department_id: str) -> JiraClient:
        with self.store.session() as s:
            row = self._row(s, employee_id, department_id, "jira")
            cred = s.get(IntegrationCredentialRow, row.id) if row is not None else None
        if row is None or cred is None or row.status != "connected":
            raise IntegrationError("not_connected", "Jira is not connected for this employee")
        secret = self.vault.open(cred.nonce, cred.ciphertext, cred.key_id, row.id)
        return JiraClient(self.http, check_site(row.site or "", self.extra_hosts), secret["email"], secret["token"])

    async def health(self, employee_id: str, department_id: str, provider: str) -> dict[str, Any]:
        if provider != "jira":
            raise IntegrationError("unavailable", f"{provider} has no connector yet")
        status, error = "connected", None
        try:
            client = await self.jira(employee_id, department_id)
            await client.myself()
        except IntegrationError as e:
            status, error = ("error" if e.code != "not_connected" else "not_connected"), e.message
        if status != "not_connected":
            with self.store.session.begin() as s:
                row = self._row(s, employee_id, department_id, provider)
                if row is not None:
                    row.status = "connected" if status == "connected" else "error"
                    row.last_check_at, row.last_error = now_ms(), error
        return {"provider": provider, "status": status, "error": error}


JQL_FORBIDDEN = re.compile(r"[\x00-\x1f]")
