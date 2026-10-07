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

from .code.exec import Limits
from .code.repos import load as load_repos
from .code.runner_client import RunnerError, execute
from .config import get_settings

log = logging.getLogger("mad.runner")


class RunIn(BaseModel):
    repo: str = Field(max_length=40)
    command: str = Field(max_length=40)
    path: str = Field(max_length=200)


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
            out = await execute(repos, workdir, body.repo, body.command, body.path, limits)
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
        }

    return app


def app() -> FastAPI:
    return create_app()
