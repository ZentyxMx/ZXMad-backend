"""Workspace sandbox: every file MAD writes or serves lives under one root, isolated per goal
(and per task in 11.3).

- Paths are canonicalized; `..`, absolute paths, drive letters and links that leave the root
  are refused.
- Sizes and extensions are limited; writes are atomic (temp file + rename).
- Leftover temp files are cleaned at start-up.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

ALLOWED_EXTENSIONS = frozenset({".md", ".txt", ".json", ".diff", ".png", ".jpg", ".webp", ".mp4"})
TEXT_EXTENSIONS = frozenset({".md", ".txt", ".json", ".diff"})
_SAFE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


class SandboxError(Exception):
    pass


class Workspace:
    def __init__(self, root: Path, max_bytes: int, extensions: frozenset[str] = ALLOWED_EXTENSIONS):
        self.root = root.resolve()
        self.max_bytes = max_bytes
        self.extensions = extensions

    def resolve(self, relative: str) -> Path:
        """The real path of `relative` inside the root, or SandboxError."""
        parts = relative.replace("\\", "/").split("/")
        if not relative or relative.startswith("/") or ":" in relative or any(p in ("", ".", "..") for p in parts):
            raise SandboxError("path outside the workspace")
        path = (self.root / Path(*parts)).resolve()
        if not path.is_relative_to(self.root):
            raise SandboxError("path outside the workspace")
        return path

    def folder(self, *parts: str) -> Path:
        for p in parts:
            if not _SAFE_PART.match(p):
                raise SandboxError(f"invalid folder name {p!r}")
        path = self.resolve("/".join(parts))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write(self, folder: tuple[str, ...], name: str, text: str) -> str:
        """Writes a new file atomically; returns its path relative to the root. An existing name
        gets a numeric suffix (files are never overwritten)."""
        return self.write_bytes(folder, name, text.encode("utf-8"))

    def write_bytes(self, folder: tuple[str, ...], name: str, data: bytes, max_bytes: int | None = None) -> str:
        if len(data) > (max_bytes or self.max_bytes):
            raise SandboxError(f"file too large ({len(data)} bytes; limit {self.max_bytes})")
        stem, ext = Path(name).stem, Path(name).suffix.lower()
        if ext not in self.extensions or not _SAFE_PART.match(name):
            raise SandboxError(f"file name or type not allowed: {name!r}")
        target_dir = self.folder(*folder)
        candidate, n = name, 2
        while (target_dir / candidate).exists():
            candidate, n = f"{stem}-{n}{ext}", n + 1
        tmp = target_dir / f".{candidate}.tmp"
        tmp.write_bytes(data)
        tmp.replace(target_dir / candidate)
        return "/".join((*folder, candidate))

    def read(self, relative: str) -> str:
        if Path(relative).suffix.lower() not in TEXT_EXTENSIONS:
            raise SandboxError("not a text file")
        return self.read_bytes(relative).decode("utf-8")

    def read_bytes(self, relative: str, max_bytes: int | None = None) -> bytes:
        path = self.resolve(relative)
        if path.suffix.lower() not in self.extensions or not path.is_file():
            raise SandboxError("file not found")
        if path.stat().st_size > (max_bytes or self.max_bytes):
            raise SandboxError("file too large")
        return path.read_bytes()

    def remove(self, *folder: str) -> None:
        path = self.resolve("/".join(folder))
        if path.is_dir():
            shutil.rmtree(path)

    def clean_temp(self) -> int:
        if not self.root.is_dir():
            return 0
        removed = 0
        for tmp in self.root.rglob(".*.tmp"):
            if tmp.is_file() and tmp.resolve().is_relative_to(self.root):
                tmp.unlink(missing_ok=True)
                removed += 1
        return removed
