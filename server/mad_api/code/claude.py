"""Delegation of code edits to Claude Code (exception to rule 3, user's decision 2026-10-06).

Only when the operator enables it for a repository (`"claudeCode": true`) and the employee
approves it for that task: the code leaves the organization. Claude Code runs headless in the
task's worktree with file tools only, and never runs commands or reaches the web: MAD still
runs the tests in `mad-runner` (no network) and the diff still waits for the `apply` approval.

    claude -p <prompt> --bare --output-format json --max-turns N --model <m>
           --allowedTools Read,Edit,Write,Glob,Grep --disallowedTools Bash,WebFetch,…
           --permission-mode dontAsk

In Docker it runs in `mad-claude`, the only service that holds `ANTHROPIC_API_KEY`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from .exec import Limits, run_command
from .runner_client import RunnerError, resolve_task_path

ALLOWED_TOOLS = "Read,Edit,Write,Glob,Grep"
DENIED_TOOLS = "Bash,PowerShell,WebFetch,WebSearch,Task,Agent,NotebookEdit"
QUIET_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
}


@dataclass
class ClaudeRun:
    text: str
    is_error: bool
    turns: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cached_tokens: int


def argv(prompt: str, model: str, max_turns: int) -> list[str]:
    return [
        "-p",
        prompt,
        "--bare",
        "--output-format",
        "json",
        "--max-turns",
        str(max_turns),
        "--model",
        model,
        "--allowedTools",
        ALLOWED_TOOLS,
        "--disallowedTools",
        DENIED_TOOLS,
        "--permission-mode",
        "dontAsk",
    ]


def parse(stdout: str, exit_code: int | None) -> ClaudeRun:
    try:
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
    except (ValueError, IndexError):
        data = {}
    usage = data.get("usage") or {}
    text = str(data.get("result") or "")
    return ClaudeRun(
        text=text or (f"Claude Code ended without a result (exit {exit_code})"),
        is_error=bool(data.get("is_error")) or exit_code != 0 or not data,
        turns=int(data.get("num_turns") or 0),
        cost_usd=float(data.get("total_cost_usd") or 0.0),
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cached_tokens=int(usage.get("cache_read_input_tokens") or 0),
    )


async def run_claude(
    executable: str,
    workdir: Path,
    relative: str,
    prompt: str,
    model: str,
    max_turns: int,
    timeout_s: float,
    prefix: list[str] | None = None,
) -> ClaudeRun:
    cwd = resolve_task_path(workdir, relative)
    env = dict(QUIET_ENV)
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        raise RunnerError("ANTHROPIC_API_KEY is not set for Claude Code")
    env["ANTHROPIC_API_KEY"] = key
    home = workdir / "homes" / ("claude_" + relative.replace("/", "_"))
    result = await run_command(
        executable,
        [*(prefix or []), *argv(prompt, model, max_turns)],
        cwd,
        env,
        Limits(timeout_s=timeout_s, output_chars=400_000),
        home=home,
    )
    if result.timed_out:
        raise RunnerError(f"Claude Code exceeded {timeout_s:.0f}s")
    return parse(result.stdout, result.exit_code)


class Delegate(Protocol):
    async def run(self, relative: str, prompt: str) -> ClaudeRun: ...


class LocalClaude:
    def __init__(
        self,
        executable: str,
        workdir: Path,
        model: str,
        max_turns: int,
        timeout_s: float,
        prefix: list[str] | None = None,
    ):
        self.executable = executable
        self.prefix = prefix
        self.workdir = workdir
        self.model = model
        self.max_turns = max_turns
        self.timeout_s = timeout_s

    async def run(self, relative: str, prompt: str) -> ClaudeRun:
        return await run_claude(
            self.executable, self.workdir, relative, prompt, self.model, self.max_turns, self.timeout_s, self.prefix
        )


class HttpClaude:
    def __init__(self, url: str, token: str, http: httpx.AsyncClient | None = None):
        self.url = url.rstrip("/")
        self.token = token
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=3_700.0))

    async def run(self, relative: str, prompt: str) -> ClaudeRun:
        try:
            r = await self.http.post(
                f"{self.url}/v1/claude",
                json={"path": relative, "prompt": prompt},
                headers={"Authorization": f"Bearer {self.token}"},
            )
        except httpx.HTTPError as e:
            raise RunnerError(f"mad-claude unavailable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise RunnerError(f"mad-claude refused the task ({r.status_code}): {r.text[:200]}")
        return ClaudeRun(**r.json())
