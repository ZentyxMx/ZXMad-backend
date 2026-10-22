"""New projects from MAD's architecture templates (user's decision, 2026-10-09).

The employee picks an architecture (`project_templates/<id>/template.json`: SvelteKit, Next.js) or
describes their own (`node`, a TypeScript base). MAD creates the project in a folder of the host
mounted at `MAD_PROJECTS_ROOT` (git repository on `main`, with the template's files and an
ARCHITECTURE.md the code agent follows) and registers it as a repository of the employee's
department, so code goals can work on it like on the operator's repositories.

The registry lives on the volume shared with mad-runner (`<workdir>/projects.json`). The runner
resolves a project's commands from it, so both sides only accept the exact commands the templates
generate: `node /opt/toolchains/run.mjs <toolchain> check|test` (dependencies are in the runner's
image, which has no network). Code that runs in the runner can write that file, so mad-api only
trusts an entry (its department, its folder) when it carries MAD's seal: an HMAC with a key kept
where the runner has no access (the artifacts volume).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .repos import Git, GitError, RepoConfig, ReposConfig

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "project_templates"
RUN_SCRIPT = "/opt/toolchains/run.mjs"
TOOLCHAINS = ("sveltekit", "nextjs", "node")
COMMANDS = ("check", "test")
MEMORY_MB = 65_536  # Node reserves far more address space than it uses (see Command.memory_mb)
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
MAX_ARCHITECTURE_CHARS = 8_000


log = logging.getLogger("mad.projects")


class ProjectError(ValueError):
    pass


def seal_key(path: Path) -> tuple[bytes, bool]:
    """The registry's sealing key, created on first use (owner-only). Returns (key, created)."""
    if path.is_file():
        return path.read_bytes(), False
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(key)
    tmp.chmod(0o600)
    tmp.replace(path)
    return key, True


def _seal(key: bytes, name: str, entry: dict[str, Any]) -> str:
    body = json.dumps({"name": name, "entry": entry}, sort_keys=True, separators=(",", ":"))
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Architecture:
    id: str
    name: str
    description: str
    stack: list[str]
    custom: bool
    architecture: str
    commands: dict[str, int]  # name -> timeout (s)
    test_command: str | None
    verify: list[str]

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "stack": self.stack,
            "custom": self.custom,
            "commands": sorted(self.commands),
        }


def architectures(root: Path = TEMPLATES_DIR) -> list[Architecture]:
    """The templates, ready-made ones first and the employee's own (`custom`) last."""
    out = []
    for folder in sorted(p for p in root.iterdir() if (p / "template.json").is_file()):
        if folder.name not in TOOLCHAINS:
            continue
        meta = json.loads((folder / "template.json").read_text(encoding="utf-8"))
        commands = {n: int(c.get("timeoutS", 600)) for n, c in meta.get("commands", {}).items() if n in COMMANDS}
        out.append(
            Architecture(
                id=folder.name,
                name=meta["name"],
                description=meta["description"],
                stack=list(meta.get("stack", [])),
                custom=bool(meta.get("custom", False)),
                architecture=meta["architecture"],
                commands=commands,
                test_command=meta.get("testCommand"),
                verify=[v for v in meta.get("verify", []) if v in commands],
            )
        )
    return sorted(out, key=lambda a: (a.custom, a.name))


def project_repo(
    path: str, toolchain: str, department_id: str, commands: dict[str, int], test: str | None, verify: list[str]
) -> RepoConfig:
    return RepoConfig.model_validate(
        {
            "url": path,
            "branch": "main",
            "departments": [department_id],
            "push": True,
            "commands": {
                n: {"argv": ["node", RUN_SCRIPT, toolchain, n], "timeoutS": t, "memoryMb": MEMORY_MB}
                for n, t in commands.items()
            },
            "testCommand": test,
            "verify": verify,
        }
    )


def is_project_repo(cfg: RepoConfig) -> bool:
    """Only what `project_repo` creates: anything else in the registry is ignored."""
    if cfg.auth is not None or cfg.claude_code or len(cfg.departments) != 1 or cfg.departments[0] == "*":
        return False
    for name, cmd in cfg.commands.items():
        argv = cmd.argv
        if name not in COMMANDS or cmd.junit is not None or len(argv) != 4:
            return False
        if argv[0] != "node" or argv[1] != RUN_SCRIPT or argv[2] not in TOOLCHAINS or argv[3] != name:
            return False
    return cfg.local_path() is not None


def load_registry(path: Path, key: bytes | None = None) -> dict[str, RepoConfig]:
    """The registered projects; a malformed file or entry is skipped, never half-trusted. With
    `key` (mad-api), only entries carrying MAD's seal count."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, RepoConfig] = {}
    for name, entry in (raw.get("projects") or {}).items() if isinstance(raw, dict) else []:
        if not isinstance(name, str) or not _NAME.match(name) or not isinstance(entry, dict):
            continue
        entry = dict(entry)
        seal = entry.pop("seal", None)
        if key is not None and not (isinstance(seal, str) and hmac.compare_digest(seal, _seal(key, name, entry))):
            continue
        try:
            cfg = RepoConfig.model_validate(entry)
        except ValueError:
            continue
        if is_project_repo(cfg):
            out[name] = cfg
    return out


def merged(static: ReposConfig, registry: Path | None, key: bytes | None = None) -> ReposConfig:
    """The operator's repositories plus the registered projects (the operator's win on a name)."""
    if registry is None:
        return static
    projects = {n: c for n, c in load_registry(registry, key).items() if n not in static.repos}
    return ReposConfig(repos={**static.repos, **projects}) if projects else static


class ProjectStore:
    def __init__(self, root: Path, registry: Path, git: Git, key: bytes | None = None):
        self.root = root
        self.registry = registry
        self.git = git
        # None: entries are trusted as written (tests, setups without a separate runner).
        self.key = key
        self._lock = asyncio.Lock()

    def projects(self) -> dict[str, RepoConfig]:
        return load_registry(self.registry, self.key)

    def adopt_unsealed(self) -> None:
        """First start with a sealing key: seals what the registry already holds (trust on first
        use, logged) so projects created before sealing keep working."""
        if self.key is None:
            return
        for name, cfg in load_registry(self.registry).items():
            log.warning("sealing project %s registered before the registry was sealed", name)
            self._register(name, cfg)

    async def create(
        self,
        name: str,
        architecture_id: str,
        department_id: str,
        taken: set[str],
        custom_architecture: str | None = None,
    ) -> tuple[RepoConfig, Architecture]:
        if not _NAME.match(name):
            raise ProjectError("name: 2 to 40 lowercase letters, digits or dashes, starting with a letter or digit")
        arch = next((a for a in architectures() if a.id == architecture_id), None)
        if arch is None:
            raise ProjectError(f"unknown architecture {architecture_id!r}")
        text = (custom_architecture or "").strip()
        if arch.custom and not text:
            raise ProjectError("describe your architecture")
        if len(text) > MAX_ARCHITECTURE_CHARS:
            raise ProjectError(f"the architecture is too long (up to {MAX_ARCHITECTURE_CHARS} characters)")
        async with self._lock:
            folder = self.root / name
            if name in taken or name in load_registry(self.registry) or folder.exists():
                raise ProjectError(f"a project or repository named {name!r} already exists")
            self._write_files(folder, arch, name, text)
            cfg = project_repo(str(folder), arch.id, department_id, arch.commands, arch.test_command, arch.verify)
            try:
                await self.git.init(folder, cfg, f"MAD: new project ({arch.name})")
            except GitError:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self._register(name, cfg)
        return cfg, arch

    def _write_files(self, folder: Path, arch: Architecture, name: str, custom: str) -> None:
        source = TEMPLATES_DIR / arch.id / "files"
        folder.mkdir(parents=True)
        for src in sorted(source.rglob("*")):
            if src.is_dir():
                continue
            dest = folder / src.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(src.read_text(encoding="utf-8").replace("{{name}}", name), encoding="utf-8")
        doc = arch.architecture.replace("{{architecture}}", custom) if arch.custom else arch.architecture
        if custom and not arch.custom:
            doc += f"\n## Notas del equipo\n\n{custom}\n"
        (folder / "ARCHITECTURE.md").write_text(doc, encoding="utf-8")
        (folder / "README.md").write_text(
            f"# {name}\n\nProyecto creado por MAD con la arquitectura **{arch.name}** "
            f"({', '.join(arch.stack)}). La arquitectura está en [ARCHITECTURE.md](ARCHITECTURE.md).\n\n"
            "```\nnpm install\nnpm run check\nnpm test\n```\n",
            encoding="utf-8",
        )

    def _register(self, name: str, cfg: RepoConfig) -> None:
        try:
            raw = json.loads(self.registry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        projects = raw.get("projects") if isinstance(raw, dict) and isinstance(raw.get("projects"), dict) else {}
        entry = cfg.model_dump(by_alias=True, exclude_none=True, mode="json")
        projects[name] = {**entry, "seal": _seal(self.key, name, entry)} if self.key is not None else entry
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.registry.with_suffix(".tmp")
        tmp.write_text(json.dumps({"projects": projects}, indent=2), encoding="utf-8")
        tmp.replace(self.registry)
