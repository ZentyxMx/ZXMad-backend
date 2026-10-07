"""What the brain needs for code tasks: the operator's repositories, git and the runner."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .exec import Limits
from .repos import Git, RepoConfig, ReposConfig
from .runner_client import HttpRunner, LocalRunner, Runner


@dataclass
class CodeService:
    repos: ReposConfig
    git: Git
    runner: Runner
    max_file_bytes: int = 1_000_000

    @classmethod
    def build(
        cls,
        repos: ReposConfig,
        workdir: Path,
        runner_url: str | None,
        runner_token: str | None,
        limits: Limits,
        max_file_bytes: int,
    ) -> CodeService:
        runner: Runner = (
            HttpRunner(runner_url, runner_token or "") if runner_url else LocalRunner(repos, workdir, limits)
        )
        return cls(repos, Git(workdir), runner, max_file_bytes)

    def repo(self, name: str, department_id: str) -> RepoConfig | None:
        cfg = self.repos.repos.get(name)
        return cfg if cfg is not None and cfg.allowed_for(department_id) else None

    def listing(self, department_id: str) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "branch": r.branch,
                "commands": sorted(r.commands),
                "testCommand": r.test_command,
                "verify": r.verify,
                "push": r.push,
            }
            for name, r in sorted(self.repos.for_department(department_id).items())
        ]
