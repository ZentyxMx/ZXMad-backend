"""How MAD runs a repository's named command in a task's worktree.

- `HttpRunner`: the `mad-runner` service (Docker), a container with no network access; MAD
  sends only (repo, command name, worktree path) and the runner resolves the argv from its own
  copy of the operator's configuration.
- `LocalRunner`: the same execution in this process (tests, and a PC without Docker).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

import httpx

from ..mcp_config import resolve
from .exec import CommandResult, Limits, run_command
from .repos import ReposConfig


class RunnerError(Exception):
    pass


@dataclass
class RunOutput:
    result: CommandResult
    junit: str | None = None
    sarif: str | None = None
    coverage: str | None = None
    artifact: str | None = None


MAX_REPORT_BYTES = 5_000_000


def _report(cwd: Path, relative: str | None) -> Path | None:
    """A report file the command writes, inside its worktree (removed before the command runs)."""
    if relative is None:
        return None
    path = (cwd / relative).resolve()
    if not path.is_relative_to(cwd):
        raise RunnerError("report outside the worktree")
    path.unlink(missing_ok=True)
    return path


def _read(path: Path | None) -> str | None:
    if path is None or not path.is_file() or path.stat().st_size >= MAX_REPORT_BYTES:
        return None
    return path.read_text(encoding="utf-8", errors="replace")


# What a release tells its commands (releases.py); nothing else can be passed from MAD to a command.
RELEASE_ENV = ("MAD_RELEASE_ID", "MAD_RELEASE_COMMIT", "MAD_RELEASE_ENVIRONMENT", "MAD_RELEASE_ARTIFACT")


def release_env(env: dict[str, str] | None) -> dict[str, str]:
    env = env or {}
    if any(k not in RELEASE_ENV or not isinstance(v, str) or len(v) > 300 or "\0" in v for k, v in env.items()):
        raise RunnerError("invalid release variables")
    return dict(env)


def resolve_task_path(workdir: Path, relative: str) -> Path:
    """`tasks/<goal>/<task>` inside the workdir, or RunnerError."""
    parts = relative.replace("\\", "/").split("/")
    if len(parts) != 3 or parts[0] != "tasks" or any(p in ("", ".", "..") for p in parts):
        raise RunnerError("invalid worktree path")
    path = (workdir / Path(*parts)).resolve()
    if not path.is_relative_to(workdir.resolve()) or not path.is_dir():
        raise RunnerError("worktree not found")
    return path


async def execute(
    config: ReposConfig,
    workdir: Path,
    repo: str,
    command: str,
    relative: str,
    limits: Limits,
    env: dict[str, str] | None = None,
) -> RunOutput:
    """Shared by both runners: resolves and runs one named command of one repository."""
    cfg = config.repos.get(repo)
    if cfg is None or command not in cfg.commands:
        raise RunnerError(f"unknown command {repo}.{command}")
    cmd = cfg.commands[command]
    cwd = resolve_task_path(workdir, relative)
    home = workdir / "homes" / relative.replace("/", "_")
    lim = Limits(
        timeout_s=min(cmd.timeout_s, limits.timeout_s),
        cpu_s=limits.cpu_s,
        memory_mb=cmd.memory_mb or limits.memory_mb,
        file_mb=limits.file_mb,
        processes=limits.processes,
        output_chars=limits.output_chars,
    )
    junit_file = _report(cwd, cmd.junit)
    sarif_file = _report(cwd, cmd.sarif)
    coverage_file = _report(cwd, cmd.coverage)
    artifact_file = _report(cwd, cmd.artifact)
    extra = release_env(env)
    # The command's own variables (credentials) come from the runner's environment, here.
    secrets = {name: resolve(ref) for name, ref in cmd.env.items()}
    result = await run_command(cmd.argv[0], cmd.argv[1:], cwd, {**extra, **secrets} or None, lim, home=home)
    if values := [v for v in secrets.values() if len(v) >= 4]:
        result = replace(result, stdout=mask(result.stdout, values), stderr=mask(result.stderr, values))
    return RunOutput(result, _read(junit_file), _read(sarif_file), _read(coverage_file), _read(artifact_file))


def mask(text: str, values: list[str]) -> str:
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, "[secret]")
    return text


class Runner(Protocol):
    async def run(self, repo: str, command: str, relative: str, env: dict[str, str] | None = None) -> RunOutput: ...


class LocalRunner:
    """`config_fn`: read on every run (the projects MAD creates are registered while it runs)."""

    def __init__(
        self, config: ReposConfig, workdir: Path, limits: Limits, config_fn: Callable[[], ReposConfig] | None = None
    ):
        self.config = config
        self.workdir = workdir
        self.limits = limits
        self.config_fn = config_fn

    async def run(self, repo: str, command: str, relative: str, env: dict[str, str] | None = None) -> RunOutput:
        config = self.config_fn() if self.config_fn else self.config
        return await execute(config, self.workdir, repo, command, relative, self.limits, env)


class HttpRunner:
    def __init__(self, url: str, token: str, http: httpx.AsyncClient | None = None):
        self.url = url.rstrip("/")
        self.token = token
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=3_700.0))

    async def run(self, repo: str, command: str, relative: str, env: dict[str, str] | None = None) -> RunOutput:
        try:
            r = await self.http.post(
                f"{self.url}/v1/run",
                json={"repo": repo, "command": command, "path": relative, **({"env": release_env(env)} if env else {})},
                headers={"Authorization": f"Bearer {self.token}"},
            )
        except httpx.HTTPError as e:
            raise RunnerError(f"mad-runner unavailable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise RunnerError(f"mad-runner refused the command ({r.status_code}): {r.text[:200]}")
        data = r.json()
        return RunOutput(
            CommandResult(
                exit_code=data["exitCode"],
                stdout=data["stdout"],
                stderr=data["stderr"],
                duration_s=data["durationS"],
                timed_out=data["timedOut"],
                truncated=data["truncated"],
                argv=data["argv"],
            ),
            data.get("junit"),
            data.get("sarif"),
            data.get("coverage"),
            data.get("artifact"),
        )
