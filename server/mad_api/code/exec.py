"""Secure command execution (docs/plan-maestro.md §13). Never a shell:

    run_command(executable, args, cwd, env, timeout, limits)

- argv only (`shell=False`), the executable is resolved by the caller from an allowlist;
- a minimal environment: only the variables given, plus a private HOME/TMP inside `cwd`;
- its own process group (session on Unix, CREATE_NEW_PROCESS_GROUP on Windows) so the whole
  tree is killed on timeout or cancellation;
- on Unix, resource limits (CPU seconds, address space, file size, processes);
- output captured up to a limit (the rest is dropped and reported as truncated).

In Docker this runs inside `mad-runner`, a container with no network access.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "PATHEXT", "COMSPEC", "WINDIR")


@dataclass(frozen=True)
class Limits:
    timeout_s: float = 600
    cpu_s: int = 900
    memory_mb: int = 4_096
    file_mb: int = 512
    processes: int = 256
    output_chars: int = 200_000


@dataclass
class CommandResult:
    exit_code: int | None  # None: killed (timeout or cancelled)
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    truncated: bool = False
    argv: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def minimal_env(extra: dict[str, str] | None, home: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in DEFAULT_ENV_KEYS if k in os.environ}
    home.mkdir(parents=True, exist_ok=True)
    env |= {"HOME": str(home), "TMPDIR": str(home), "TEMP": str(home), "TMP": str(home), "PYTHONUNBUFFERED": "1"}
    env |= extra or {}
    return env


def _preexec(limits: Limits):  # pragma: no cover - Unix only
    def apply() -> None:
        import resource

        os.setsid()
        for res, value in (
            (resource.RLIMIT_CPU, limits.cpu_s),
            (resource.RLIMIT_AS, limits.memory_mb * 1024 * 1024),
            (resource.RLIMIT_FSIZE, limits.file_mb * 1024 * 1024),
            (resource.RLIMIT_NPROC, limits.processes),
        ):
            with contextlib.suppress(ValueError, OSError):
                resource.setrlimit(res, (value, value))

    return apply


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:  # pragma: no cover - Unix only
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        proc.kill()


def run_command_sync(
    executable: str,
    args: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    limits: Limits | None = None,
    home: Path | None = None,
) -> CommandResult:
    """`home`: private HOME/TMP for the process (default `cwd/.mad-home`); keep it outside a
    git worktree so it never ends up in a diff."""
    limits = limits or Limits()
    argv = [executable, *args]
    started = time.monotonic()
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:  # pragma: no cover
        kwargs["preexec_fn"] = _preexec(limits)
    proc = subprocess.Popen(  # noqa: S603 - argv from the operator's allowlist, never a shell
        argv,
        cwd=str(cwd),
        env=minimal_env(env, home or cwd / ".mad-home"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        **kwargs,
    )
    timed_out = False
    try:
        out, err = proc.communicate(timeout=limits.timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, err = proc.communicate()
    finally:
        _kill_tree(proc)
    stdout = out.decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace")
    truncated = len(stdout) + len(stderr) > limits.output_chars
    half = limits.output_chars // 2
    if truncated:
        # Keep the end: test summaries and errors are there.
        stdout, stderr = stdout[-half:], stderr[-half:]
    return CommandResult(
        exit_code=None if timed_out else proc.returncode,
        stdout=stdout,
        stderr=stderr,
        duration_s=time.monotonic() - started,
        timed_out=timed_out,
        truncated=truncated,
        argv=argv,
    )


async def run_command(
    executable: str,
    args: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    limits: Limits | None = None,
    home: Path | None = None,
) -> CommandResult:
    return await asyncio.to_thread(run_command_sync, executable, args, cwd, env, limits, home)
