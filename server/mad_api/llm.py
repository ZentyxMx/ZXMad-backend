"""OpenAI-compatible client for the vLLM pool (planner, synthesis, verifier, guard, embeddings).
MAD's own roles and the specialists' tool loop (agents.py) use it, so every model call is
sealed, streamed when useful and accounted precisely."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import Endpoint
from .model_gate import ModelGate, OpenGate
from .models import Usage

_KEYLIKE = re.compile(r"\b(sk-[\w-]{8,}|nvapi-[\w-]{8,}|AIza[\w-]{8,}|hf_[\w]{8,})")


def redact(text: str) -> str:
    return _KEYLIKE.sub("[redacted]", text)


class LlmError(Exception):
    def __init__(self, kind: str, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind = kind


@dataclass
class Completion:
    text: str
    model: str
    usage: Usage = field(default_factory=Usage)
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None


class ThinkFilter:
    """Hides `<think>…</think>` written inline, also when tags are split across chunks."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.inside = False
        self.pending = ""

    def push(self, chunk: str) -> str:
        self.pending += chunk
        out = []
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            pos = self.pending.find(tag)
            if pos >= 0:
                if not self.inside:
                    out.append(self.pending[:pos])
                self.pending = self.pending[pos + len(tag) :]
                self.inside = not self.inside
                continue
            keep = next((n for n in range(len(tag) - 1, 0, -1) if self.pending.endswith(tag[:n])), 0)
            cut = len(self.pending) - keep
            if not self.inside:
                out.append(self.pending[:cut])
            self.pending = self.pending[cut:]
            return "".join(out)

    def finish(self) -> str:
        rest, self.pending = self.pending, ""
        return "" if self.inside else rest


def _map_status(status: int, body: str) -> LlmError:
    msg = redact(body[:300])
    if status in (401, 403):
        return LlmError("auth", msg)
    if status in (404, 410):
        return LlmError("model_unavailable", msg)
    if status == 429:
        return LlmError("rate_limited", msg)
    if status in (502, 503, 504, 529):
        return LlmError("unavailable", msg)
    if 400 <= status < 500:
        return LlmError("bad_request", msg)
    return LlmError("server", msg)


def _usage(raw: dict[str, Any] | None) -> Usage:
    raw = raw or {}
    cached = (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return Usage(
        input_tokens=int(raw.get("prompt_tokens") or 0),
        output_tokens=int(raw.get("completion_tokens") or 0),
        cache_read_tokens=int(cached),
    )


class OpenAICompat:
    def __init__(self, http: httpx.AsyncClient, api_key: str, gate: ModelGate | OpenGate | None = None):
        self.http = http
        self.api_key = api_key
        # Model Router queues (model_gate.py): one slot per model alias, by priority. Health
        # checks never wait for one.
        self.gate: ModelGate | OpenGate = gate or OpenGate()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    async def health(self, ep: Endpoint) -> bool:
        try:
            async with (
                asyncio.timeout(4),
                self.http.stream("GET", f"{ep.url}/models", headers=self._headers(), timeout=4.0) as r,
            ):
                if r.status_code != 200:
                    return False
                content = bytearray()
                async for chunk in r.aiter_bytes(chunk_size=65_536):
                    content.extend(chunk)
                    if len(content) > 1_048_576:
                        return False
                body = json.loads(content)
        except (httpx.HTTPError, ValueError, TimeoutError, RecursionError):
            return False
        if not isinstance(body, dict) or not isinstance(body.get("data"), list) or len(body["data"]) > 10_000:
            return False
        if any(not isinstance(model, dict) or not isinstance(model.get("id"), str) for model in body["data"]):
            return False
        return any(model["id"] == ep.model for model in body["data"])

    async def chat(
        self,
        ep: Endpoint,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        on_text: Callable[[str], None] | None = None,
        timeout: float = 600.0,
    ) -> Completion:
        async with self.gate.slot(ep.model):
            return await self._chat(ep, messages, max_tokens, temperature, enable_thinking, tools, on_text, timeout)

    async def _chat(
        self,
        ep: Endpoint,
        messages: list[dict[str, Any]],
        max_tokens: int | None,
        temperature: float | None,
        enable_thinking: bool | None,
        tools: list[dict[str, Any]] | None,
        on_text: Callable[[str], None] | None,
        timeout: float,
    ) -> Completion:
        body: dict[str, Any] = {
            "model": ep.model,
            "messages": messages,
            # `max_tokens`: accepted by vLLM and by NVIDIA's API (which ignores the newer name).
            "max_tokens": max_tokens or ep.max_tokens,
            "stream": on_text is not None,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if ep.thinking_switch and enable_thinking is not None:
            if ep.thinking_param == "reasoning_effort":
                # Ollama's OpenAI API ignores chat_template_kwargs; "none" turns Qwen3.5's thinking off
                # (measured 2026-10-28: 203 → 2 output tokens for "ok"). Thinking on keeps the default.
                if not enable_thinking:
                    body["reasoning_effort"] = "none"
            else:
                body["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        if on_text is not None:
            body["stream_options"] = {"include_usage": True}
            return await self._stream(ep, body, on_text, timeout)
        try:
            r = await self.http.post(f"{ep.url}/chat/completions", json=body, headers=self._headers(), timeout=timeout)
        except httpx.TimeoutException as e:
            raise LlmError("timeout") from e
        except httpx.HTTPError as e:
            raise LlmError("unavailable", type(e).__name__) from e
        if r.status_code != 200:
            raise _map_status(r.status_code, r.text)
        try:
            data = r.json()
            choice = data["choices"][0]
            msg = choice.get("message") or {}
        except (ValueError, KeyError, IndexError) as e:
            raise LlmError("bad_response", "unexpected body") from e
        f = ThinkFilter()
        text = f.push(msg.get("content") or "") + f.finish()
        return Completion(
            text=text.strip(),
            model=str(data.get("model") or ep.model),
            usage=_usage(data.get("usage")),
            reasoning=str(msg.get("reasoning_content") or msg.get("reasoning") or ""),
            tool_calls=list(msg.get("tool_calls") or []),
            finish_reason=choice.get("finish_reason"),
        )

    async def _stream(
        self, ep: Endpoint, body: dict[str, Any], on_text: Callable[[str], None], timeout: float
    ) -> Completion:
        f = ThinkFilter()
        text: list[str] = []
        reasoning: list[str] = []
        usage = Usage()
        finish = None
        model = ep.model
        # Tool calls arrive in pieces (OpenAI format): by index, name and arguments in fragments.
        calls: dict[int, dict[str, Any]] = {}
        try:
            async with self.http.stream(
                "POST", f"{ep.url}/chat/completions", json=body, headers=self._headers(), timeout=timeout
            ) as r:
                if r.status_code != 200:
                    raise _map_status(r.status_code, (await r.aread()).decode(errors="replace"))
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError as e:
                        raise LlmError("bad_response", "invalid JSON in stream") from e
                    if chunk.get("usage"):
                        usage = _usage(chunk["usage"])
                    model = chunk.get("model") or model
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        r_text = delta.get("reasoning_content") or delta.get("reasoning")
                        if r_text:
                            reasoning.append(r_text)
                        if delta.get("content"):
                            visible = f.push(delta["content"])
                            if visible:
                                text.append(visible)
                                on_text(visible)
                        for part in delta.get("tool_calls") or []:
                            slot = calls.setdefault(
                                int(part.get("index") or 0),
                                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                            )
                            slot["id"] = part.get("id") or slot["id"]
                            fn = part.get("function") or {}
                            slot["function"]["name"] += fn.get("name") or ""
                            slot["function"]["arguments"] += fn.get("arguments") or ""
                        finish = choice.get("finish_reason") or finish
        except httpx.TimeoutException as e:
            raise LlmError("timeout") from e
        except httpx.HTTPError as e:
            raise LlmError("unavailable", type(e).__name__) from e
        rest = f.finish()
        if rest:
            text.append(rest)
            on_text(rest)
        tool_calls = [calls[i] for i in sorted(calls) if calls[i]["function"]["name"]]
        return Completion("".join(text).strip(), model, usage, "".join(reasoning), tool_calls, finish)

    async def embed(self, ep: Endpoint, texts: list[str], kind: str = "passage") -> list[list[float]]:
        """`kind`: "passage" for indexed text, "query" for searches (asymmetric models)."""
        async with self.gate.slot(ep.model):
            return await self._embed(ep, texts, kind)

    async def _embed(self, ep: Endpoint, texts: list[str], kind: str) -> list[list[float]]:
        body: dict[str, Any] = {"model": ep.model, "input": texts}
        if ep.api == "nvidia":
            body |= {"input_type": kind, "truncate": "END"}
        try:
            r = await self.http.post(f"{ep.url}/embeddings", json=body, headers=self._headers(), timeout=120.0)
        except httpx.HTTPError as e:
            raise LlmError("unavailable", type(e).__name__) from e
        if r.status_code != 200:
            raise _map_status(r.status_code, r.text)
        rows = sorted(r.json().get("data", []), key=lambda d: d.get("index", 0))
        if len(rows) != len(texts):
            raise LlmError("bad_response", "wrong number of vectors")
        return [list(map(float, row["embedding"])) for row in rows]
