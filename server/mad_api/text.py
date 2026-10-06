"""Tokenizer and chunker shared by retrieval. Ports of `src-tauri/src/mad/rag/{text,chunk}.rs`.

Lowercase, Spanish/English accent folding, identifier splitting (camelCase, snake_case,
letters/digits) and a small stop list; chunks keep their source, line range and heading path.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

STOPWORDS = frozenset(
    """the an and or of to in is it for on with as by at be this that from are was were has have had not
    but if then so into its can will which what how el la los las un una unos unas de del en que es por
    para con se su sus al lo como mas pero le les ya o u y e son esta este estos estas ese esa hay sin
    sobre entre cuando donde cual cuales muy tambien""".split()
)

_SPLIT = re.compile(r"[^\w]+", re.UNICODE)
_BOUNDARY = re.compile(r"(?<=[a-zà-ÿ])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for raw in _SPLIT.split(text):
        raw = raw.replace("_", " ")
        for word in raw.split():
            if len(word) > 64:
                continue
            whole = fold(word)
            if 2 <= len(whole) <= 40 and whole not in STOPWORDS:
                out.append(whole)
            parts = [fold(p) for p in _BOUNDARY.split(word) if p]
            if len(parts) > 1:
                out.extend(p for p in parts if len(p) >= 2 and p != whole and p not in STOPWORDS)
    return out


TARGET_CHARS = 1_400
MAX_CHARS = 2_000
OVERLAP_LINES = 3
PROSE = (".md", ".mdx", ".markdown", ".txt", ".rst", ".adoc")


@dataclass(frozen=True)
class Chunk:
    source: str
    start_line: int
    end_line: int
    heading: str | None
    text: str

    def indexed_text(self) -> str:
        return f"{self.source} › {self.heading}\n{self.text}" if self.heading else f"{self.source}\n{self.text}"


def _lines(text: str) -> list[str]:
    """Like Rust's `str::lines`: no extra empty line after a final newline."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def chunk_file(source: str, text: str) -> list[Chunk]:
    text = text.replace("\r\n", "\n")
    if not text.strip():
        return []
    if source.lower().endswith(PROSE):
        return _chunk_prose(source, text)
    return _chunk_lines(source, text)


def _split_long(line: str) -> list[str]:
    return [line[i : i + MAX_CHARS] for i in range(0, len(line), MAX_CHARS)] or [""]


def _chunk_lines(source: str, text: str) -> list[Chunk]:
    lines: list[tuple[int, str]] = []
    for i, line in enumerate(_lines(text), start=1):
        lines.extend((i, piece) for piece in (_split_long(line) if len(line) > MAX_CHARS else [line]))
    chunks: list[Chunk] = []
    start = 0
    while start < len(lines):
        end, size, last_blank = start, 0, None
        while end < len(lines):
            length = len(lines[end][1]) + 1
            if size + length > MAX_CHARS and end > start:
                break
            size += length
            if not lines[end][1].strip() and end > start:
                last_blank = end
            end += 1
            if size >= TARGET_CHARS:
                break
        if end < len(lines) and last_blank is not None and last_blank > start + (end - start) * 3 // 5:
            end = last_blank + 1
        window = lines[start:end]
        body = "\n".join(t for _, t in window).rstrip()
        if body.strip():
            chunks.append(Chunk(source, window[0][0], window[-1][0], None, body))
        if end >= len(lines):
            break
        nxt = end - OVERLAP_LINES
        start = nxt if nxt > start else end
    return chunks


def _heading(line: str) -> tuple[int, str] | None:
    stripped = line.lstrip()
    level = len(stripped) - len(stripped.lstrip("#"))
    if 1 <= level <= 6 and stripped[level : level + 1] == " ":
        return level, stripped[level:].strip()
    return None


def _chunk_prose(source: str, text: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    path: list[tuple[int, str]] = []
    buf: list[tuple[int, str]] = []
    size = 0
    in_fence = False

    def flush() -> None:
        nonlocal size
        body = "\n".join(t for _, t in buf).strip()
        if body:
            heading = " › ".join(h for _, h in path) or None
            for piece in _split_text(body):
                chunks.append(Chunk(source, buf[0][0], buf[-1][0], heading, piece.strip()))
        buf.clear()
        size = 0

    for n, line in enumerate(_lines(text), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        head = None if in_fence else _heading(line)
        if head:
            flush()
            path[:] = [p for p in path if p[0] < head[0]]
            path.append(head)
            continue
        length = len(line) + 1
        if size + length > TARGET_CHARS and not line.strip() and not in_fence:
            flush()
            continue
        buf.append((n, line))
        size += length
        if size > MAX_CHARS * 2:
            flush()
    flush()
    return chunks


def _split_text(body: str) -> list[str]:
    if len(body) <= MAX_CHARS:
        return [body]
    out: list[str] = []
    current = ""
    for sentence in re.split(r"(?<=[.\n?!])", body):
        if len(current) + len(sentence) > MAX_CHARS and current:
            out.append(current)
            current = ""
        if len(sentence) > MAX_CHARS:
            out.extend(_split_long(sentence))
        else:
            current += sentence
    if current.strip():
        out.append(current)
    return out
