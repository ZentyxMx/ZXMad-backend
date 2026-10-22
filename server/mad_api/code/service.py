"""What the brain needs for code tasks: the operator's repositories, git and the runner."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .claude import Delegate
from .exec import Limits
from .projects import ProjectStore, merged, seal_key
from .repos import Git, RepoConfig, ReposConfig
from .runner_client import HttpRunner, LocalRunner, Runner


@dataclass
class CodeService:
    repos: ReposConfig
    git: Git
    runner: Runner
    max_file_bytes: int = 1_000_000
    delegate: Delegate | None = None
    # New projects from MAD's templates (MAD_PROJECTS_ROOT), registered next to the operator's.
    projects: ProjectStore | None = None
    # The cloud code model is configured (MAD_CODE_CLOUD_ENABLED), and may also work on new projects.
    cloud: bool = False
    cloud_projects: bool = False

    def all(self) -> ReposConfig:
        """The operator's repositories plus the projects MAD created."""
        if self.projects is None:
            return self.repos
        return merged(self.repos, self.projects.registry, self.projects.key)

    @classmethod
    def build(
        cls,
        repos: ReposConfig,
        workdir: Path,
        runner_url: str | None,
        runner_token: str | None,
        limits: Limits,
        max_file_bytes: int,
        delegate: Delegate | None = None,
        projects_root: Path | None = None,
        seal_key_path: Path | None = None,
    ) -> CodeService:
        git = Git(workdir)
        projects = None
        if projects_root:
            key, created = seal_key(seal_key_path) if seal_key_path else (None, False)
            projects = ProjectStore(projects_root, workdir / "projects.json", git, key)
            if created:
                projects.adopt_unsealed()
        registry = projects.registry if projects else None
        key = projects.key if projects else None
        runner: Runner = (
            HttpRunner(runner_url, runner_token or "")
            if runner_url
            else LocalRunner(repos, workdir, limits, config_fn=lambda: merged(repos, registry, key))
        )
        return cls(repos, git, runner, max_file_bytes, delegate, projects)

    def can_delegate(self, department_id: str, repo: str | None = None) -> bool:
        if self.delegate is None:
            return False
        repos = self.all().for_department(department_id)
        if repo is not None:
            return repo in repos and repos[repo].claude_code
        return any(r.claude_code for r in repos.values())

    def can_use_cloud(self, department_id: str, repo: str | None = None) -> bool:
        """The operator allows the cloud code model on this repository (or on some, without one)."""
        if not self.cloud:
            return False
        repos = self.all().for_department(department_id)
        own = self.projects.projects() if self.projects else {}

        def allowed(name: str, cfg: RepoConfig) -> bool:
            return cfg.cloud_code or (self.cloud_projects and name in own)

        if repo is not None:
            return repo in repos and allowed(repo, repos[repo])
        return any(allowed(name, cfg) for name, cfg in repos.items())

    def repo(self, name: str, department_id: str) -> RepoConfig | None:
        cfg = self.all().repos.get(name)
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
                "claudeCode": r.claude_code and self.delegate is not None,
                "cloudCode": self.can_use_cloud(department_id, name),
            }
            for name, r in sorted(self.all().for_department(department_id).items())
        ]
