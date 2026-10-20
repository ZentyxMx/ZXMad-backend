"""Reviewed ECC adaptations, never a loader of upstream instructions or executable hooks.

Derived from ECC, Copyright (c) 2026 Affaan Mustafa, MIT.
Notice: skill-packs/ecc/LICENSE.source.txt. Upstream bytes are integrity evidence only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from pydantic import Field

from .skills import SKILLS, SkillManifest

REVISION = "5af4395e5c52643b7f5ecc716079cd253504b354"
LICENSE_SHA256 = "326146379f01bb137c0a5d3c54770c1aa31076705c8b88a7f6b26a460f6221b2"


class EccSkillManifest(SkillManifest):
    origin: Literal["ecc"] = "ecc"
    source_path: str = Field(pattern=r"^skills/[a-z-]+/SKILL\.md$")
    source_revision: Literal[REVISION] = REVISION
    source_repository: Literal["https://github.com/affaan-m/ECC"] = "https://github.com/affaan-m/ECC"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    license: Literal["MIT"] = "MIT"
    license_sha256: Literal[LICENSE_SHA256] = LICENSE_SHA256


ECC_SKILLS = MappingProxyType(
    {
        s.id: s
        for s in (
            EccSkillManifest(
                id="ecc-verification-review",
                version=1,
                title="ECC: review verification evidence",
                templates=("qa", "reviewer"),
                source_path="skills/verification-loop/SKILL.md",
                source_sha256="5b06be54d4852f60e6cf1b04c6e9a4748554334eb3e41af6c0959b544e6464ae",
                instructions="Organize supplied evidence into build, types, lint, tests, security and diff review. "
                "For each applicable area report recorded success, recorded failure, or missing evidence. "
                "Distinguish checks that ran from proposed commands and state any unmeasured coverage. "
                "Identify unexpected file changes and unresolved errors using evidence identifiers. "
                "Recommend only the repository's configured checks; "
                "never run upstream command examples, install tools, "
                "print secret matches, or assign an arbitrary coverage threshold. This review cannot approve a release "
                "or replace MAD's independent code reviewer and action approvals.",
            ),
            EccSkillManifest(
                id="ecc-security-review",
                version=1,
                title="ECC: review security evidence",
                templates=("security", "reviewer"),
                source_path="skills/security-review/SKILL.md",
                source_sha256="b9eb6416eebc8dda046674f0a2dbb3be88aff526d182b60a0f55998d3d6d0d8d",
                instructions="Review supplied changes for access checks, tenant boundaries, input validation, "
                "parameterized queries, browser injection defenses where applicable, sensitive data exposure, "
                "dependency findings and limits on expensive operations. Explain concrete risks with file or evidence "
                "references and distinguish findings from untested suspicions. "
                "Do not reproduce secret values in reports. "
                "Do not presume a browser authentication pattern applies to a desktop client. Propose checks using "
                "registered tools only; do not install scanners, update dependencies automatically "
                "or make external calls. "
                "A clean narrative is not a security certification or permission to deploy.",
            ),
        )
    }
)


def approval_key(skill: SkillManifest) -> str:
    ref = skill.reference()
    return f"{ref.id}@{ref.version}:{ref.sha256}"


def _matches(root: Path, filename: str, digest: str) -> bool:
    """Only fixed reviewed filenames, bounded reads, no path escape or executable parsing."""
    try:
        path = (root / filename).resolve(strict=True)
        if path.parent != root or not path.is_file():
            return False
        with path.open("rb") as stream:
            content = stream.read(131_073)
        return len(content) <= 131_072 and hashlib.sha256(content).hexdigest() == digest
    except (OSError, RuntimeError, ValueError):
        return False


def reviewed_catalog(settings) -> tuple[dict[str, SkillManifest], list[str]]:
    """Metadata stays reviewable when disabled; only validated, exactly approved guides can run."""
    catalog = {**SKILLS, **ECC_SKILLS}
    allowed = [name for name in settings.team_allowed_skills if name in SKILLS]
    if not settings.ecc_enabled or not settings.ecc_skills_dir:
        return catalog, allowed
    try:
        root = Path(settings.ecc_skills_dir).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return catalog, allowed
    if not _matches(root, "LICENSE.source.txt", LICENSE_SHA256):
        return catalog, allowed
    for name, skill in ECC_SKILLS.items():
        if name not in settings.team_allowed_skills or approval_key(skill) not in settings.ecc_allowed_skills:
            continue
        filename = skill.source_path.replace("/", "__") + ".source.txt"
        if _matches(root, filename, skill.source_sha256):
            allowed.append(name)
    return catalog, allowed
