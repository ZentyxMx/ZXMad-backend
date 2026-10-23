"""`mad-runner`: executes the code agent's named commands in task worktrees (phase 11.3).

It runs in its own container on the internal network only (no internet), as a non-root user
with CPU and memory limits, and shares the code workdir with `mad-api`. It never receives an
argv: only (repo, command name, worktree path), resolved against its own copy of the
operator's `MAD_CODE_REPOS`. Each command runs without a shell, in its own process group,
with resource limits and a minimal environment.

    uvicorn --factory mad_api.runner:app --host 0.0.0.0 --port 8090
"""

from __future__ import annotations

import hmac
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .code.claude import run_claude
from .code.exec import Limits
from .code.projects import merged
from .code.repos import load as load_repos
from .code.runner_client import RunnerError, execute
from .config import get_settings

log = logging.getLogger("mad.runner")


class RunIn(BaseModel):
    repo: str = Field(max_length=40)
    command: str = Field(max_length=40)
    path: str = Field(max_length=200)
    # Release variables only (runner_client.RELEASE_ENV), checked again before the command runs.
    env: dict[str, str] = Field(default_factory=dict, max_length=4)


def create_app() -> FastAPI:
    settings = get_settings()
    repos = load_repos(settings.code_repos)
    workdir = Path(settings.code_workdir)
    limits = Limits(
        timeout_s=settings.code_command_timeout_s,
        cpu_s=settings.code_cpu_s,
        memory_mb=settings.code_memory_mb,
    )
    token = settings.runner_token.get_secret_value() if settings.runner_token else ""
    if not token:
        raise RuntimeError("set MAD_RUNNER_TOKEN: mad-runner does not run without authentication")
    app = FastAPI(title="mad-runner", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/run")
    async def run(body: RunIn, authorization: str = Header(default="")) -> dict[str, Any]:
        if not hmac.compare_digest(authorization.removeprefix("Bearer ").strip(), token):
            raise HTTPException(401, "invalid token")
        try:
            # The projects MAD created (only their template commands; see code/projects.py).
            out = await execute(
                merged(repos, workdir / "projects.json"),
                workdir,
                body.repo,
                body.command,
                body.path,
                limits,
                body.env,
            )
        except RunnerError as e:
            raise HTTPException(400, str(e)) from e
        r = out.result
        log.info("ran %s.%s in %s: exit=%s %.1fs", body.repo, body.command, body.path, r.exit_code, r.duration_s)
        return {
            "exitCode": r.exit_code,
            "stdout": r.stdout,
            "stderr": r.stderr,
            "durationS": r.duration_s,
            "timedOut": r.timed_out,
            "truncated": r.truncated,
            "argv": r.argv,
            "junit": out.junit,
            "sarif": out.sarif,
            "coverage": out.coverage,
            "artifact": out.artifact,
        }

    return app


class ClaudeIn(BaseModel):
    path: str = Field(max_length=200)
    prompt: str = Field(max_length=100_000)


def create_claude_app() -> FastAPI:
    """`mad-claude`: runs Claude Code (file tools only) in a task worktree. The only service with
    ANTHROPIC_API_KEY; it accepts requests from mad-api with MAD_CLAUDE_TOKEN."""
    settings = get_settings()
    workdir = Path(settings.code_workdir)
    token = settings.claude_token.get_secret_value() if settings.claude_token else ""
    if not token:
        raise RuntimeError("set MAD_CLAUDE_TOKEN: mad-claude does not run without authentication")
    executable = settings.claude_executable or "claude"
    app = FastAPI(title="mad-claude", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/claude")
    async def claude(body: ClaudeIn, authorization: str = Header(default="")) -> dict[str, Any]:
        if not hmac.compare_digest(authorization.removeprefix("Bearer ").strip(), token):
            raise HTTPException(401, "invalid token")
        try:
            out = await run_claude(
                executable,
                workdir,
                body.path,
                body.prompt,
                settings.claude_model,
                settings.claude_max_turns,
                settings.claude_timeout_s,
            )
        except RunnerError as e:
            raise HTTPException(400, str(e)) from e
        log.info("claude code in %s: %d turns, $%.4f, error=%s", body.path, out.turns, out.cost_usd, out.is_error)
        return out.__dict__

    return app


def app() -> FastAPI:
    return create_app()


def claude_app() -> FastAPI:
    return create_claude_app()
