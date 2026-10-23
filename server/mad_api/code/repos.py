"""Repositories the code agent may work on (`MAD_CODE_REPOS`, JSON chosen by the operator) and
the git operations MAD does on them. Git always runs without a shell, without hooks, without
prompts, and with credentials passed through the environment (never in argv or URLs).

    {
      "repos": {
        "billing": {
          "url": "https://git.internal/team/billing.git",
          "branch": "main",
          "auth": "env:BILLING_GIT_TOKEN",          // optional: sent as an HTTP Authorization header
          "authScheme": "Bearer",                   // or "Basic"
          "departments": ["*"],
          "push": false,                            // true: an approved branch may be pushed (never `branch`)
          "commands": {
            "test": {"argv": ["python", "-m", "pytest", "-q"], "timeoutS": 600},
            "lint": {"argv": ["ruff", "check", "."]},
            "scan": {"argv": ["semgrep", "scan", "--sarif", "-o", "scan.sarif", "--error"], "sarif": "scan.sarif"},
            "deploy-dev": {"argv": ["python", "deploy.py", "dev"], "env": {"DEPLOY_TOKEN": "env:BILLING_DEV_TOKEN"}},
            "health-dev": {"argv": ["python", "health.py", "dev"]}
          },
          "testCommand": "test",                    // run after every attempt of the fix loop
          "verify": ["lint", "test"],               // regression before the diff is offered
          "environments": {                         // releases (releases.py, MAD_DEPLOY_ENABLED)
            "development": {"enabled": true, "deploy": "deploy-dev", "healthCheck": "health-dev"},
            "staging": {"enabled": true},           // without `deploy` a tier can be planned, not run
            "production": {"enabled": true, "approvalRequired": true}
          }
        }
      }
    }

Layout under `MAD_CODE_WORKDIR` (shared with `mad-runner`): `mirrors/<repo>.git` (bare clone,
`origin/*` refreshed before each task) and `tasks/<goal>/<task>` (one git worktree per task on
branch `mad/<goal>/<task>`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ..mcp_config import resolve
from .exec import CommandResult, Limits, run_command

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_DIFF_CHARS = 400_000

EnvironmentTier = Literal["development", "staging", "production"]


class RepoConfigError(Exception):
    pass


class GitError(Exception):
    pass


class Command(BaseModel):
    argv: list[str] = Field(min_length=1)
    timeout_s: int = Field(default=600, ge=5, le=3_600, alias="timeoutS")
    # Address space limit (RLIMIT_AS) for this command instead of the runner's. Node needs far
    # more than it uses (WebAssembly reserves ~10 GB per instance); mad-runner's `mem_limit`
    # still caps the memory actually used.
    memory_mb: int | None = Field(default=None, ge=256, le=131_072, alias="memoryMb")
    # Optional JUnit XML report written by the command, relative to the worktree.
    junit: str | None = None
    # Optional SARIF report a security scanner writes (Semgrep, Trivy…), relative to the worktree.
    sarif: str | None = None
    # Optional coverage report the command writes (Cobertura XML or LCOV), relative to the worktree.
    coverage: str | None = None
    # The build command of releases writes here, relative to the worktree, the immutable artifact it
    # published: {"reference": "<registry>/<name>@sha256:<64 hex>", "sbom": "<optional reference>"}.
    artifact: str | None = None
    # Variables only this command receives, as `env:NAME` of the runner's own environment
    # (deployment credentials). The runner resolves them; MAD never sees the values and they are
    # masked in the output it returns.
    env: dict[str, str] = Field(default_factory=dict, max_length=20)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("env")
    @classmethod
    def _env_refs(cls, env: dict[str, str]) -> dict[str, str]:
        for name, ref in env.items():
            reserved = name in ("HOME", "PATH", "TMPDIR", "TEMP", "TMP") or name.startswith("MAD_RELEASE_")
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", name) or reserved:
                raise ValueError(f"invalid variable name {name!r}")
            if not re.fullmatch(r"env:[A-Za-z_][A-Za-z0-9_]{0,127}", ref):
                raise ValueError(f'{name}: only "env:VARIABLE" references (no inline secrets)')
        return env

    @field_validator("argv")
    @classmethod
    def _no_shell(cls, argv: list[str]) -> list[str]:
        shells = {"sh", "bash", "zsh", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh"}
        if Path(argv[0]).name.lower() in shells:
            raise ValueError("commands run without a shell: give the program and its arguments")
        return argv


class DeploymentEnvironmentConfig(BaseModel):
    enabled: bool = False
    approval_required: bool = Field(default=True, alias="approvalRequired")
    # Named commands of the repository that deploy the checked-out commit, prove it is healthy and
    # undo a failed deployment. Without `deploy` the tier can be planned but not released.
    deploy: str | None = None
    health_check: str | None = Field(default=None, alias="healthCheck")
    rollback: str | None = None

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @property
    def deployable(self) -> bool:
        return self.enabled and self.deploy is not None


class RepoConfig(BaseModel):
    url: str
    branch: str = "main"
    auth: str | None = None
    auth_scheme: Literal["Bearer", "Basic"] = Field(default="Bearer", alias="authScheme")
    # Departments that may use the repository; "*" = all. Unlisted means none (fail closed).
    departments: list[str] = Field(default_factory=list)
    push: bool = False
    commands: dict[str, Command] = Field(default_factory=dict)
    environments: dict[EnvironmentTier, DeploymentEnvironmentConfig] = Field(default_factory=dict)
    test_command: str | None = Field(default=None, alias="testCommand")
    verify: list[str] = Field(default_factory=list)
    # Releases: builds and publishes the commit once (its `artifact` report names the digest); every
    # environment of the release then deploys that same artifact (MAD_RELEASE_ARTIFACT).
    build_command: str | None = Field(default=None, alias="buildCommand")
    # The employee may delegate this repository's code tasks to Claude Code (approved per task;
    # the code leaves the organization).
    claude_code: bool = Field(default=False, alias="claudeCode")
    # The code agent may work on this repository with the cloud model (MAD_CODE_CLOUD_ENABLED; approved
    # per task, the code leaves the organization).
    cloud_code: bool = Field(default=False, alias="cloudCode")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def _check(self) -> RepoConfig:
        if self.auth is not None and not self.auth.startswith("env:"):
            raise ValueError('auth must be "env:VARIABLE" (no inline secrets)')
        if "@" in self.url.split("://", 1)[-1].split("/", 1)[0]:
            raise ValueError("no credentials in the url: use auth")
        for name in [*(self.verify), *([self.test_command] if self.test_command else [])]:
            if name not in self.commands:
                raise ValueError(f"unknown command {name!r}")
        if self.build_command is not None:
            build = self.commands.get(self.build_command)
            if build is None:
                raise ValueError(f"buildCommand: unknown command {self.build_command!r}")
            if build.artifact is None:
                raise ValueError("buildCommand: the command must declare the `artifact` report it writes")
        production = self.environments.get("production")
        if production is not None and not production.approval_required:
            raise ValueError("production environments must require approval")
        for tier, env in self.environments.items():
            for field, name in (("deploy", env.deploy), ("healthCheck", env.health_check), ("rollback", env.rollback)):
                if name is not None and name not in self.commands:
                    raise ValueError(f"{tier}.{field}: unknown command {name!r}")
            if env.deploy is not None and env.health_check is None:
                raise ValueError(f"{tier}: a deploy command needs a healthCheck command")
        for tier, predecessor in (("staging", "development"), ("production", "staging")):
            environment = self.environments.get(tier)
            previous = self.environments.get(predecessor)
            if environment is not None and environment.enabled and (previous is None or not previous.enabled):
                raise ValueError(f"enabled {tier} environment requires enabled {predecessor}")
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", self.branch):
            raise ValueError("invalid branch")
        return self

    def allowed_for(self, department_id: str) -> bool:
        return "*" in self.departments or department_id in self.departments

    def local_path(self) -> str | None:
        """The repository's path when it is a local folder (`/repos/x`, `file:///repos/x`, or a
        Windows path when MAD runs without Docker), else None."""
        path = self.url.removeprefix("file://")
        return path.rstrip("/\\") if path.startswith("/") or os.path.isabs(path) else None

    def git_env(self) -> dict[str, str]:
        env = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
        if self.auth:
            token = resolve(self.auth)
            if self.auth_scheme == "Basic":
                token = base64.b64encode(token.encode()).decode()
            env |= {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: {self.auth_scheme} {token}",
            }
        return env


class ReposConfig(BaseModel):
    repos: dict[str, RepoConfig] = Field(default_factory=dict)

    @field_validator("repos")
    @classmethod
    def _names(cls, repos: dict[str, RepoConfig]) -> dict[str, RepoConfig]:
        for name in repos:
            if not _NAME.match(name):
                raise ValueError(f"invalid repository name {name!r}")
        return repos

    def for_department(self, department_id: str) -> dict[str, RepoConfig]:
        return {n: r for n, r in self.repos.items() if r.allowed_for(department_id)}


def load(path: str | None) -> ReposConfig:
    if not path or not Path(path).is_file():
        return ReposConfig()
    try:
        return ReposConfig.model_validate(json.loads(Path(path).read_text(encoding="utf-8") or "{}"))
    except (ValueError, json.JSONDecodeError) as e:
        raise RepoConfigError(f"invalid repositories configuration in {path}: {e}") from e


@dataclass
class DiffSummary:
    files: list[str]
    insertions: int
    deletions: int
    text: str
    sha256: str
    truncated: bool
    base_commit: str
    tree: str

    @property
    def empty(self) -> bool:
        return not self.files


GIT_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=always"]

# The work volume is shared with mad-runner, where repository code runs. Code there could add
# config that makes MAD's own git run a command (filter drivers, diff.external, uploadpack,
# sshCommand, include…), so git only runs while the repository and MAD's global config hold
# nothing but the keys MAD, `git clone`, `git init` and `git worktree` write. The system config
# (the image's) and `-c`/GIT_CONFIG_* (MAD's) are trusted.
_LOCAL_CONFIG = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks)"
    r"|remote\.origin\.(url|fetch)|branch\..+\.(remote|merge)|extensions\.(objectformat|worktreeconfig|refstorage)",
    re.DOTALL,
)
_GLOBAL_CONFIG = re.compile(r"safe\.directory")


def _same_origin(stored: str, configured: str) -> bool:
    """`git clone` keeps a URL as given but stores a local path in its absolute form."""
    if stored == configured:
        return True
    if "://" in configured or "://" in stored:
        return False
    try:
        return Path(stored).resolve() == Path(configured).resolve()
    except OSError:
        return False


class Git:
    """Git operations of the code agent, rooted at `workdir`."""

    def __init__(self, workdir: Path, git: str | None = None):
        self.workdir = workdir.resolve()
        self.git = git or shutil.which("git") or "git"
        self._sync_locks: dict[str, asyncio.Lock] = {}

    def mirror(self, name: str) -> Path:
        return self.workdir / "mirrors" / f"{name}.git"

    def worktree_path(self, goal_id: str, task_id: str) -> Path:
        if not (_SAFE_ID.match(goal_id) and _SAFE_ID.match(task_id)):
            raise GitError("invalid goal or task id")
        return self.workdir / "tasks" / goal_id / task_id

    @staticmethod
    def branch(goal_id: str, task_id: str) -> str:
        return f"mad/{goal_id}/{task_id}"

    @staticmethod
    def _trust(home: Path, path: str) -> None:
        """A folder mounted from the host shows another owner (Docker Desktop: root) and git
        refuses it as "dubious ownership". Git only takes `safe.directory` from the global config
        for a local clone (not from `-c` nor GIT_CONFIG_*, checked with git 2.47), so the
        repository's path, and only that, is listed in the HOME git gets from MAD."""
        config = home / ".gitconfig"
        home.mkdir(parents=True, exist_ok=True)
        current = config.read_text(encoding="utf-8") if config.is_file() else ""
        # Quoted and escaped: a Windows path's backslashes are escapes in git's config syntax.
        quote = lambda p: '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
        wanted = [f"\tdirectory = {quote(path)}", f"\tdirectory = {quote(path + '/.git')}"]
        missing = [line for line in wanted if line not in current.splitlines()]
        if missing:
            config.write_text(current + "[safe]\n" + "\n".join(missing) + "\n", encoding="utf-8")

    async def _git(
        self, args: list[str], cwd: Path, repo: RepoConfig | None = None, timeout: float = 300
    ) -> CommandResult:
        result = await self._git_result(args, cwd, repo, timeout)
        if not result.ok:
            raise GitError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()[-500:]}")
        return result

    async def _git_result(
        self, args: list[str], cwd: Path, repo: RepoConfig | None = None, timeout: float = 300
    ) -> CommandResult:
        env = repo.git_env() if repo else {"GIT_TERMINAL_PROMPT": "0"}
        # MAD runs git at a repository's root (worktree, mirror, project) or where it creates one:
        # never pick up a repository above it, such as a `.git` planted in the shared volume.
        env = {**env, "GIT_CEILING_DIRECTORIES": str(cwd.resolve().parent)}
        home = self.workdir / "home" / "git"
        if repo is not None and (path := repo.local_path()):
            self._trust(home, path)
        await self._check_config(cwd, env, home, repo)
        return await run_command(self.git, [*GIT_SAFE, *args], cwd, env, Limits(timeout_s=timeout), home=home)

    async def _check_config(self, cwd: Path, env: dict[str, str], home: Path, repo: RepoConfig | None) -> None:
        if not cwd.is_dir():
            return
        listed = await run_command(
            self.git, [*GIT_SAFE, "config", "--list", "--show-scope", "-z"], cwd, env, Limits(timeout_s=30), home=home
        )
        if not listed.ok or listed.truncated:
            raise GitError("could not read the git configuration; refusing to run git")
        fields = listed.stdout.split("\0")
        for scope, entry in zip(fields[0::2], fields[1::2], strict=False):
            key, _, value = entry.partition("\n")
            if scope in ("system", "command"):
                continue
            allowed = _GLOBAL_CONFIG if scope == "global" else _LOCAL_CONFIG
            if not allowed.fullmatch(key):
                raise GitError(f"unexpected git configuration {key!r} ({scope}); refusing to run git")
            if key == "remote.origin.url" and repo is not None and not _same_origin(value, repo.url):
                raise GitError("the repository's origin changed; refusing to run git")

    async def sync(self, name: str, repo: RepoConfig) -> Path:
        """Clones the repository once (bare) and refreshes `origin/*` before each task."""
        lock = self._sync_locks.setdefault(name, asyncio.Lock())
        async with lock:
            return await self._sync_locked(name, repo)

    async def _sync_locked(self, name: str, repo: RepoConfig) -> Path:
        mirror = self.mirror(name)
        mirror.parent.mkdir(parents=True, exist_ok=True)
        if not (mirror / "HEAD").exists():
            await self._git(["clone", "--bare", "--", repo.url, str(mirror)], mirror.parent, repo, timeout=900)
            await self._git(["config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"], mirror)
            # Caches the tools create in a worktree never become part of a diff.
            (mirror / "info").mkdir(exist_ok=True)
            ignored = ["__pycache__/", "*.pyc", ".pytest_cache/", ".ruff_cache/", ".mypy_cache/", "node_modules/"]
            (mirror / "info" / "exclude").write_text("\n".join([*ignored, ".mad-home/", ""]), encoding="utf-8")
        await self._git(["fetch", "--prune", "origin"], mirror, repo, timeout=900)
        return mirror

    async def worktree(
        self,
        name: str,
        repo: RepoConfig,
        goal_id: str,
        task_id: str,
        *,
        start_commit: str | None = None,
        strict: bool = False,
        expected_heads: set[str] | None = None,
        allow_unexpected_head: bool = False,
    ) -> Path:
        """The task's worktree on `mad/<goal>/<task>`, created from `origin/<branch>` (reused on
        retries, so earlier edits are kept)."""
        path = self.worktree_path(goal_id, task_id)
        if start_commit is not None and not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", start_commit):
            raise GitError("invalid handoff commit")
        if not (path / ".git").exists():
            if strict and expected_heads:
                raise GitError("the recorded worktree is missing; create a new plan instead of resetting its branch")
            mirror = await self.sync(name, repo)
            if (
                strict
                and (
                    await self._git_result(
                        ["show-ref", "--verify", "--quiet", f"refs/heads/{self.branch(goal_id, task_id)}"], mirror
                    )
                ).ok
            ):
                raise GitError("the recorded worktree is missing; create a new plan instead of reusing its branch")
            if start_commit is not None:
                await self._git(["rev-parse", "--verify", f"{start_commit}^{{commit}}"], mirror)
            path.parent.mkdir(parents=True, exist_ok=True)
            await self._git(
                [
                    "worktree",
                    "add",
                    "-b" if strict else "-B",
                    self.branch(goal_id, task_id),
                    str(path),
                    start_commit or f"origin/{repo.branch}",
                ],
                mirror,
            )
        if strict:
            common = (await self._git(["rev-parse", "--git-common-dir"], path)).stdout.strip()
            if (path / common).resolve() != self.mirror(name).resolve():
                raise GitError("the worktree belongs to a different repository")
            branch = (await self._git(["symbolic-ref", "--short", "HEAD"], path)).stdout.strip()
            if branch != self.branch(goal_id, task_id):
                raise GitError("the worktree branch differs from the task branch")
            allowed = expected_heads or ({start_commit} if start_commit else None)
            if not allow_unexpected_head and allowed is not None and await self.head(path) not in allowed:
                raise GitError("the worktree HEAD differs from its recorded base or approved commit")
        return path

    async def diff(self, path: Path) -> DiffSummary:
        await self._git(["add", "-A"], path)
        parent = await self.head(path)
        tree = (await self._git(["write-tree"], path)).stdout.strip()
        stat = await self._git(["diff", "--no-ext-diff", "--no-textconv", "--numstat", parent, tree], path)
        files, ins, dels = [], 0, 0
        for line in stat.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                files.append(parts[2])
                ins += int(parts[0]) if parts[0].isdigit() else 0
                dels += int(parts[1]) if parts[1].isdigit() else 0
        output = await self._git(
            ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--binary", "--full-index", parent, tree], path
        )
        full = output.stdout
        truncated = output.truncated or len(full) > MAX_DIFF_CHARS
        return DiffSummary(
            files=files,
            insertions=ins,
            deletions=dels,
            text=full[:MAX_DIFF_CHARS],
            sha256=hashlib.sha256(full.encode()).hexdigest(),
            truncated=truncated,
            base_commit=parent,
            tree=tree,
        )

    async def init(self, path: Path, repo: RepoConfig, message: str, *, force: bool = False) -> str:
        """A new repository on `repo.branch` with everything in `path` as its first commit."""
        await self._git(["init", "-q", "-b", repo.branch], path, repo)
        await self._git(["add", *(["-f"] if force else []), "-A"], path, repo)
        await self._git(
            ["-c", "user.name=MAD", "-c", "user.email=mad@localhost", "commit", "-q", "--no-verify", "-m", message],
            path,
            repo,
        )
        return (await self._git(["rev-parse", "HEAD"], path, repo)).stdout.strip()

    async def head(self, path: Path) -> str:
        return (await self._git(["rev-parse", "HEAD"], path)).stdout.strip()

    async def resolve_commit(self, name: str, commit: str) -> tuple[bool | None, list[str]]:
        """Whether the local mirror has `commit` (None: never synced here) and which of its branches
        contain it. Read-only: it never fetches."""
        mirror = self.mirror(name)
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit) or not (mirror / "HEAD").exists():
            return None, []
        found = await self._git_result(["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"], mirror)
        if not found.ok:
            return False, []
        refs = await self._git(
            ["for-each-ref", "--contains", commit, "--format=%(refname)", "refs/remotes/origin", "refs/heads/mad"],
            mirror,
        )
        names = [r.removeprefix("refs/remotes/").removeprefix("refs/heads/") for r in refs.stdout.split()]
        return True, [n for n in names if not n.endswith("/HEAD")][:50]

    async def merge_commits(self, path: Path, commits: list[str], *, expected_head: str) -> str:
        """Create a clean, deterministic merge commit on the task branch without touching other refs."""
        if (
            not commits
            or len(commits) > 30
            or any(not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit) for commit in commits)
        ):
            raise GitError("parallel integration requires immutable parent commits")
        branch = (await self._git(["symbolic-ref", "--short", "HEAD"], path)).stdout.strip()
        current = await self.head(path)
        if current != expected_head or not re.fullmatch(r"mad/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", branch):
            raise GitError("the integration branch changed before merge")
        status = await self._git(["status", "--porcelain"], path)
        if status.stdout.strip():
            raise GitError("refusing to merge into a task worktree with local changes")

        merge_parents: list[str] = []
        for commit in commits:
            if commit == current:
                continue
            merge = await self._git_result(["merge-tree", "--write-tree", current, commit], path)
            if not merge.ok:
                detail = (merge.stderr or merge.stdout).strip()[-300:]
                raise GitError(f"parallel writer commits conflict and cannot be integrated: {detail}")
            tree = merge.stdout.splitlines()[0].strip()
            if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", tree):
                raise GitError("Git returned an invalid tree for parallel integration")
            current = (
                await self._git(
                    [
                        "-c",
                        "user.name=MAD",
                        "-c",
                        "user.email=mad@localhost",
                        "commit-tree",
                        tree,
                        "-p",
                        current,
                        "-p",
                        commit,
                        "-m",
                        "MAD: integrate parallel repository writers",
                    ],
                    path,
                )
            ).stdout.strip()
            if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", current):
                raise GitError("Git returned an invalid merge commit")
            merge_parents.append(commit)

        if not merge_parents:
            return expected_head
        await self._git(["update-ref", f"refs/heads/{branch}", current, expected_head], path)
        await self._git(["reset", "--hard", current], path)
        return current

    async def is_recoverable_parallel_merge(self, path: Path, base_commit: str, commits: list[str]) -> bool:
        """Verify that HEAD is the exact clean merge-tree result of the recorded writer commits."""
        if (
            len(commits) < 2
            or len(commits) > 30
            or commits[0] != base_commit
            or any(not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit) for commit in commits)
        ):
            return False
        if (await self._git(["status", "--porcelain"], path)).stdout.strip():
            return False

        added_commits = commits[1:]
        if not added_commits:
            return False
        head = await self.head(path)
        for second_parent in reversed(added_commits):
            parents = (await self._git(["show", "-s", "--format=%P", head], path)).stdout.split()
            if len(parents) != 2 or parents[1] != second_parent:
                return False
            tree = (await self._git(["rev-parse", f"{head}^{{tree}}"], path)).stdout.strip()
            expected = await self._git_result(["merge-tree", "--write-tree", parents[0], second_parent], path)
            if not expected.ok or tree != expected.stdout.splitlines()[0].strip():
                return False
            head = parents[0]
        return head == base_commit

    async def tree_files(self, path: Path, commit: str, paths: list[str]) -> tuple[str, dict[str, dict]]:
        """Read files from an immutable commit/tree object without checkout or executing contents."""
        from ..project_architect import safe_file_path

        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit):
            raise GitError("delivery requires an immutable Git object ID")
        if not paths or len(paths) > 84 or any(not safe_file_path(p) for p in paths):
            raise GitError("invalid delivery file paths")
        tree = (await self._git(["rev-parse", f"{commit}^{{tree}}"], path)).stdout.strip()
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", tree):
            raise GitError("invalid delivery tree")
        result = await self._git(["ls-tree", "-l", "-z", commit, "--", *paths], path)
        if result.truncated:
            raise GitError("delivery inventory was truncated")
        files = {p: {"present": False, "blobId": None, "size": None} for p in paths}
        for line in result.stdout.split("\0"):
            if not line:
                continue
            metadata, separator, name = line.partition("\t")
            parts = metadata.split()
            if not separator or len(parts) != 4:
                raise GitError("invalid delivery inventory")
            mode, kind, blob, size = parts
            if name in files and mode in ("100644", "100755") and kind == "blob" and size.isdigit():
                if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", blob):
                    raise GitError("invalid delivery blob")
                files[name] = {"present": int(size) > 0, "blobId": blob, "size": int(size)}
        return tree, files

    async def commit(
        self,
        path: Path,
        message: str,
        *,
        expected_diff: str | None = None,
        expected_parent: str | None = None,
        expected_tree: str | None = None,
        expected_branch: str | None = None,
    ) -> str:
        await self._git(["add", "-A"], path)
        if expected_diff is not None:
            current_branch = (await self._git(["symbolic-ref", "--short", "HEAD"], path)).stdout.strip()
            if current_branch != expected_branch:
                raise GitError("the branch changed after review; a new review and approval are required")
            parent = await self.head(path)
            if parent != expected_parent:
                raise GitError("the base commit changed after review; a new review and approval are required")
            tree = (await self._git(["write-tree"], path)).stdout.strip()
            if tree != expected_tree:
                raise GitError("the tree changed after review; a new review and approval are required")
            output = await self._git(
                ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--binary", "--full-index", parent, tree], path
            )
            if output.truncated or hashlib.sha256(output.stdout.encode()).hexdigest() != expected_diff:
                raise GitError("the diff changed after review; a new review and approval are required")
            # Commit the immutable tree we checked, not files/index that may change while Git runs.
            commit = (
                await self._git(
                    [
                        "-c",
                        "user.name=MAD",
                        "-c",
                        "user.email=mad@localhost",
                        "commit-tree",
                        tree,
                        "-p",
                        parent,
                        "-m",
                        message,
                    ],
                    path,
                )
            ).stdout.strip()
            await self._git(["update-ref", f"refs/heads/{expected_branch}", commit, parent], path)
            return commit
        await self._git(
            ["-c", "user.name=MAD", "-c", "user.email=mad@localhost", "commit", "--no-verify", "-m", message], path
        )
        return (await self._git(["rev-parse", "HEAD"], path)).stdout.strip()

    async def push(
        self, path: Path, repo: RepoConfig, goal_id: str, task_id: str, *, expected_commit: str | None = None
    ) -> str:
        """Pushes the task branch (never the repository's main branch)."""
        target = self.branch(goal_id, task_id)
        if target == repo.branch:
            raise GitError("refusing to push to the repository's main branch")
        if expected_commit is not None:
            if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", expected_commit):
                raise GitError("invalid approved push commit")
            if await self.head(path) != expected_commit:
                raise GitError("HEAD changed after push approval")
        await self._git(["push", "origin", f"{expected_commit or 'HEAD'}:refs/heads/{target}"], path, repo, timeout=900)
        return target

    async def remove_goal(self, goal_id: str) -> None:
        folder = self.workdir / "tasks" / goal_id
        if not folder.is_dir() or not _SAFE_ID.match(goal_id):
            return
        for wt in folder.iterdir():
            git_file = wt / ".git"
            if git_file.is_file():
                text = git_file.read_text(encoding="utf-8", errors="replace")
                m = re.search(r"gitdir: (.+)", text)
                if m:
                    mirror = Path(m.group(1).strip()).parent.parent
                    try:
                        await self._git(["worktree", "remove", "--force", str(wt)], mirror)
                    except GitError:
                        pass
        shutil.rmtree(folder, ignore_errors=True)
