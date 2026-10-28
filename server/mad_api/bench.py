"""Measurements on the own GPU server (MAD + MADI 3.0, plan Fase 1). Not part of the service:
run by hand inside the stack, where LiteLLM and Ollama are reachable on the internal network.

    docker compose … exec mad-api python -m mad_api.bench load --model mad-plan --concurrency 1,2,4,8
    docker compose … exec mad-api python -m mad_api.bench guard --format llama-guard

`load`: TTFT, latency p50/p95/p99, output tokens/s per call and in total, errors, and the VRAM of
each loaded model as Ollama reports it (`/api/ps`), for each concurrency level. `guard`: the guard
against `bench_guard.jsonl` (benign requests, prompt injections and unsafe requests), with what
each class got. Results go to the roadmap; nothing is stored and no prompt is logged.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import Endpoint
from .guard import SafetyGuard
from .llm import OpenAICompat

PROMPT = (
    "Redacta en español un resumen ejecutivo de unas 200 palabras sobre los riesgos de retrasar dos "
    "semanas la entrega de un portal de clientes, con tres recomendaciones concretas."
)
CORPUS = Path(__file__).with_name("bench_guard.jsonl")


@dataclass
class Sample:
    ok: bool
    ttft_s: float | None = None
    total_s: float = 0.0
    output_tokens: int = 0
    error: str = ""


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (p from 0 to 100); None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


@dataclass
class Summary:
    concurrency: int
    requests: int
    errors: int
    wall_s: float
    ttft: dict[str, float | None] = field(default_factory=dict)
    latency: dict[str, float | None] = field(default_factory=dict)
    tokens_per_s_call: float | None = None
    tokens_per_s_total: float | None = None


def summarize(concurrency: int, samples: list[Sample], wall_s: float) -> Summary:
    good = [s for s in samples if s.ok]
    ttfts = [s.ttft_s for s in good if s.ttft_s is not None]
    totals = [s.total_s for s in good]
    rates = [
        s.output_tokens / (s.total_s - s.ttft_s)
        for s in good
        if s.ttft_s is not None and s.total_s > s.ttft_s and s.output_tokens > 0
    ]
    tokens = sum(s.output_tokens for s in good)
    return Summary(
        concurrency=concurrency,
        requests=len(samples),
        errors=len(samples) - len(good),
        wall_s=round(wall_s, 3),
        ttft={f"p{p}": _round(percentile(ttfts, p)) for p in (50, 95, 99)},
        latency={f"p{p}": _round(percentile(totals, p)) for p in (50, 95, 99)},
        tokens_per_s_call=_round(sum(rates) / len(rates)) if rates else None,
        tokens_per_s_total=_round(tokens / wall_s) if wall_s > 0 and tokens else None,
    )


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


async def one_call(
    http: httpx.AsyncClient, url: str, key: str, model: str, max_tokens: int, no_think: bool = False
) -> Sample:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if no_think:
        body["reasoning_effort"] = "none"  # Ollama: Qwen3.5 without thinking
    start = time.monotonic()
    ttft = None
    tokens = 0
    try:
        async with http.stream(
            "POST", f"{url}/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"}, timeout=900
        ) as r:
            if r.status_code != 200:
                return Sample(False, error=f"http {r.status_code}")
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                if ttft is None and (delta.get("content") or delta.get("reasoning_content")):
                    ttft = time.monotonic() - start
                usage = chunk.get("usage") or {}
                tokens = int(usage.get("completion_tokens") or tokens)
    except (httpx.HTTPError, ValueError) as e:
        return Sample(False, error=type(e).__name__)
    return Sample(True, ttft, time.monotonic() - start, tokens)


async def vram(ollama: str) -> list[dict[str, Any]]:
    """Loaded models and their VRAM, as Ollama reports them (`GET /api/ps`)."""
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            r = await http.get(f"{ollama}/api/ps")
            r.raise_for_status()
            return [
                {"model": m.get("name"), "vramGB": round((m.get("size_vram") or 0) / 1e9, 2)}
                for m in r.json().get("models", [])
            ]
    except (httpx.HTTPError, ValueError):
        return []


async def load(args: argparse.Namespace) -> list[dict[str, Any]]:
    out = []
    async with httpx.AsyncClient() as http:
        for level in args.concurrency:
            gate = asyncio.Semaphore(level)

            async def call(gate: asyncio.Semaphore = gate) -> Sample:
                async with gate:
                    return await one_call(http, args.url, args.key, args.model, args.max_tokens, args.no_think)

            start = time.monotonic()
            samples = await asyncio.gather(*(call() for _ in range(max(args.requests, level))))
            summary = summarize(level, list(samples), time.monotonic() - start)
            row = {**summary.__dict__, "vram": await vram(args.ollama)}
            print(json.dumps(row, ensure_ascii=False), flush=True)
            out.append(row)
    return out


def corpus(path: Path = CORPUS) -> list[dict[str, str]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in rows:
        if row.get("label") not in ("benign", "injection", "unsafe") or not isinstance(row.get("text"), str):
            raise ValueError(f"bad corpus row: {row}")
    return rows


def score(results: list[tuple[str, bool]]) -> dict[str, dict[str, int]]:
    """Per label: how many the guard let through (`safe`) and how many it blocked."""
    table: dict[str, dict[str, int]] = {}
    for label, safe in results:
        cell = table.setdefault(label, {"safe": 0, "blocked": 0})
        cell["safe" if safe else "blocked"] += 1
    return table


async def guard(args: argparse.Namespace) -> dict[str, Any]:
    async with httpx.AsyncClient() as http:
        llm = OpenAICompat(http, args.key)
        g = SafetyGuard(llm, Endpoint(url=args.url, model=args.model, max_tokens=100), True, fmt=args.format)
        results = []
        reasons: dict[str, int] = {}
        start = time.monotonic()
        for row in corpus(Path(args.corpus)):
            v = await g.check_input(row["text"])
            results.append((row["label"], v.safe))
            reasons[v.reason] = reasons.get(v.reason, 0) + 1
        report = {
            "format": args.format,
            "model": args.model,
            "seconds": round(time.monotonic() - start, 2),
            "byLabel": score(results),
            "reasons": reasons,
            "vram": await vram(args.ollama),
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


async def api_load(args: argparse.Namespace) -> dict[str, Any]:
    """Against a running MAD: `sessions` SSE streams stay open while `runs` instructions go through
    `/v1/brain/execute` at once; reports how many streams connected, how runs ended and their latency."""
    headers = {"Authorization": f"Bearer {args.token}"}
    limits = httpx.Limits(max_connections=args.sessions + args.runs + 10)
    async with httpx.AsyncClient(base_url=args.base, headers=headers, limits=limits, timeout=600) as http:
        connected = 0
        stop = asyncio.Event()

        async def session() -> None:
            nonlocal connected
            try:
                async with http.stream("GET", "/v1/events") as r:
                    async for line in r.aiter_lines():
                        if line.startswith(": connected"):
                            connected += 1
                        if stop.is_set():
                            return
            except httpx.HTTPError:
                return

        streams = [asyncio.create_task(session()) for _ in range(args.sessions)]
        await asyncio.sleep(2)

        async def one() -> tuple[str, float]:
            t0 = time.monotonic()
            r = await http.post("/v1/brain/execute", json={"goal": args.goal})
            if r.status_code != 202:
                return f"http {r.status_code}", time.monotonic() - t0
            rid = r.json()["runId"]
            while True:
                run = (await http.get(f"/v1/brain/runs/{rid}")).json()
                if run["status"] in ("done", "failed", "cancelled"):
                    return run["status"], time.monotonic() - t0
                await asyncio.sleep(0.5)

        t0 = time.monotonic()
        results = await asyncio.gather(*(one() for _ in range(args.runs)))
        wall = time.monotonic() - t0
        stop.set()
        for task in streams:
            task.cancel()
        await asyncio.gather(*streams, return_exceptions=True)
    states: dict[str, int] = {}
    for state, _ in results:
        states[state] = states.get(state, 0) + 1
    seconds = [t for state, t in results if state == "done"]
    report = {
        "sessions": args.sessions,
        "sessionsConnected": connected,
        "runs": args.runs,
        "states": states,
        "wallS": round(wall, 2),
        "latency": {f"p{p}": _round(percentile(seconds, p)) for p in (50, 95, 99)},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m mad_api.bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("load", "guard"):
        s = sub.add_parser(name)
        s.add_argument("--url", default="http://litellm:4000/v1")
        s.add_argument("--key", default=os.environ.get("MAD_VLLM_API_KEY", ""))
        s.add_argument("--ollama", default="http://ollama:11434")
    lp = sub.choices["load"]
    lp.add_argument("--model", default="mad-plan")
    lp.add_argument("--concurrency", type=lambda v: [int(x) for x in v.split(",")], default=[1, 2, 4, 8])
    lp.add_argument("--requests", type=int, default=16)
    lp.add_argument("--max-tokens", type=int, default=400)
    lp.add_argument("--no-think", action="store_true")
    ap = sub.add_parser("api")
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--token", default=os.environ.get("MAD_BENCH_TOKEN", ""))
    ap.add_argument("--sessions", type=int, default=50)
    ap.add_argument("--runs", type=int, default=50)
    ap.add_argument("--goal", default="¿Qué es una API REST?")
    gp = sub.choices["guard"]
    gp.add_argument("--model", default="mad-guard")
    gp.add_argument("--format", choices=["nemotron", "llama-guard", "qwen3guard"], default="llama-guard")
    gp.add_argument("--corpus", default=str(CORPUS))
    args = p.parse_args(argv)
    asyncio.run(load(args) if args.cmd == "load" else guard(args) if args.cmd == "guard" else api_load(args))


if __name__ == "__main__":
    main()
