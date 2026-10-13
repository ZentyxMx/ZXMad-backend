"""Bounded source snapshots from an explicitly selected MADI folder. Never accepts Git config,
commands, credentials, links or a destination path from the client. Each snapshot is immutable.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from .projects import ProjectError, ProjectStore, load_registry
from .repos import RepoConfig

MAX_BYTES = 8_000_000
BLOCKED = {
    ".git",
    ".hg",
    ".svn",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    ".docker",
    ".gnupg",
    "node_modules",
    "target",
    "dist",
    "build",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".cache",
    "coverage",
    "appdata",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
}


class SourceFile(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=1_000_000)


class SnapshotIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    branch: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._/-]+$")
    commit: str | None = Field(default=None, pattern=r"^[a-f0-9]{40,64}$")
    files: list[SourceFile] = Field(min_length=1, max_length=3000)


def validate_files(files: list[SourceFile]) -> None:
    seen: set[str] = set()
    total = 0
    for f in files:
        p = PurePosixPath(f.path)
        parts = f.path.lower().split("/")
        if (
            p.is_absolute()
            or "\\" in f.path
            or ":" in f.path
            or any(c in f.path for c in "\x00\r\n")
            or any(x in {"", ".", ".."} or x in BLOCKED for x in parts)
            or any(x.startswith((".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")) for x in parts)
            or p.suffix.lower()
            in {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".kdbx", ".ppk", ".tfvars", ".tfstate"}
            or f.path.lower() in seen
            or "\x00" in f.content
        ):
            raise ProjectError("snapshot contains an unsupported or private path")
        seen.add(f.path.lower())
        total += len(f.content.encode("utf-8"))
        if total > MAX_BYTES:
            raise ProjectError("snapshot exceeds 8 MB of source text")
    if any(any(parent.as_posix().lower() in seen for parent in PurePosixPath(f.path).parents) for f in files):
        raise ProjectError("snapshot paths overlap")


async def import_snapshot(store: ProjectStore, body: SnapshotIn, employee: str, department: str) -> dict:
    validate_files(body.files)
    store.git.workdir.mkdir(parents=True, exist_ok=True)
    # Client text never becomes a ref expression; Git checks it before it can become a branch.
    await store.git._git(["check-ref-format", "--branch", body.branch], store.git.workdir)
    digest = hashlib.sha256(
        (employee + "\n" + json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False)).encode()
    ).hexdigest()[:20]
    label = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:15] or "project"
    name = f"pc-{label}-{digest}"
    folder = store.git.workdir / "imports" / name
    cfg = RepoConfig(url=str(folder), branch=body.branch, departments=[department], push=False)
    async with store._lock:
        existing = load_registry(store.registry).get(name)
        if existing is None:
            # A failed import is never published; retry in a fresh staging directory.
            folder.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="import-", dir=folder.parent) as staging:
                root = Path(staging)
                for f in body.files:
                    dest = root / f.path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(f.content.encode("utf-8"))
                await store.git.init(root, cfg, "MADI: selected source snapshot", force=True)
                if not folder.exists():
                    root.rename(folder)
            store._register(name, cfg)
    return {"repo": name, "branch": cfg.branch, "commit": body.commit, "files": len(body.files)}
