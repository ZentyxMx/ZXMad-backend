"""Explicit updater for local OSV snapshots used by the offline dependency audit."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

import httpx

OSV_SNAPSHOTS = (
    ("PyPI", "https://osv-vulnerabilities.storage.googleapis.com/PyPI/all.zip"),
    ("npm", "https://osv-vulnerabilities.storage.googleapis.com/npm/all.zip"),
    ("crates.io", "https://osv-vulnerabilities.storage.googleapis.com/crates.io/all.zip"),
)
MAX_TOTAL_DOWNLOAD_BYTES = 512_000_000
MAX_ARCHIVE_ENTRIES = 250_000
MAX_MEMBER_BYTES = 2_000_000
MAX_UNCOMPRESSED_BYTES = 2_000_000_000
DOWNLOAD_TIMEOUT_SECONDS = 60
DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class AdvisoryFeedUpdateError(Exception):
    """An OSV snapshot download or validation failed."""


def _validate_archive(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_ENTRIES:
                raise AdvisoryFeedUpdateError(f"{path.name}: archive entry limit exceeded")

            uncompressed_bytes = 0
            json_entries = 0
            for entry in entries:
                if entry.is_dir():
                    continue
                if entry.file_size > MAX_MEMBER_BYTES:
                    raise AdvisoryFeedUpdateError(f"{path.name}: {entry.filename} exceeds the member size limit")
                uncompressed_bytes += entry.file_size
                if uncompressed_bytes > MAX_UNCOMPRESSED_BYTES:
                    raise AdvisoryFeedUpdateError(f"{path.name}: archive uncompressed size limit exceeded")
                if entry.filename.lower().endswith(".json"):
                    json_entries += 1

            if json_entries == 0:
                raise AdvisoryFeedUpdateError(f"{path.name}: archive contains no JSON advisories")
            invalid_member = archive.testzip()
            if invalid_member is not None:
                raise AdvisoryFeedUpdateError(f"{path.name}: invalid ZIP member {invalid_member}")
    except zipfile.BadZipFile as error:
        raise AdvisoryFeedUpdateError(f"{path.name}: invalid ZIP archive") from error
    except (OSError, RuntimeError, zlib.error) as error:
        raise AdvisoryFeedUpdateError(f"{path.name}: archive validation failed ({type(error).__name__})") from error


def _download(url: str, destination: Path, downloaded_bytes: int) -> int:
    with httpx.stream(
        "GET",
        url,
        headers={"User-Agent": "MAD-OSV-snapshot-updater"},
        timeout=DOWNLOAD_TIMEOUT_SECONDS,
    ) as response:
        response.raise_for_status()
        with destination.open("wb") as output:
            for chunk in response.iter_bytes(chunk_size=DOWNLOAD_CHUNK_BYTES):
                downloaded_bytes += len(chunk)
                if downloaded_bytes > MAX_TOTAL_DOWNLOAD_BYTES:
                    raise AdvisoryFeedUpdateError("combined OSV download exceeds the configured size limit")
                output.write(chunk)
    return downloaded_bytes


def update_advisory_snapshots(destination: Path) -> list[Path]:
    """Download, validate, then atomically replace each current ecosystem snapshot."""
    try:
        destination = destination.expanduser().resolve()
        if destination.exists() and not destination.is_dir():
            raise AdvisoryFeedUpdateError(f"destination is not a directory: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
    except (OSError, RuntimeError) as error:
        raise AdvisoryFeedUpdateError(f"cannot prepare OSV destination: {error}") from error

    staged: list[tuple[Path, Path]] = []
    replaced: list[Path] = []
    downloaded_bytes = 0
    try:
        for ecosystem, url in OSV_SNAPSHOTS:
            target = destination / f"mad-osv-{ecosystem}-all.zip"
            descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".part", dir=destination)
            os.close(descriptor)
            temporary = Path(temporary_name)
            staged.append((temporary, target))
            downloaded_bytes = _download(url, temporary, downloaded_bytes)
            _validate_archive(temporary)

        for temporary, target in staged:
            os.replace(temporary, target)
            replaced.append(target)
        return [target for _, target in staged]
    except (OSError, httpx.HTTPError, AdvisoryFeedUpdateError) as error:
        partial_update = f" after replacing {', '.join(path.name for path in replaced)}" if replaced else ""
        raise AdvisoryFeedUpdateError(f"OSV snapshot update failed{partial_update}: {error}") from error
    finally:
        for temporary, _ in staged:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as error:
                raise AdvisoryFeedUpdateError(f"could not remove staging file {temporary}: {error}") from error


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh local OSV ZIP snapshots for MAD's offline audit.")
    parser.add_argument(
        "--destination",
        required=True,
        type=Path,
        help="directory mounted as MAD_ADVISORY_DIR; existing snapshots will be replaced",
    )
    args = parser.parse_args()

    try:
        paths = update_advisory_snapshots(args.destination)
    except AdvisoryFeedUpdateError as error:
        print(str(error), file=sys.stderr)
        return 1

    for path in paths:
        print(f"Updated {path}")
    print("Audit remains offline; snapshots were replaced only after all three downloads validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
