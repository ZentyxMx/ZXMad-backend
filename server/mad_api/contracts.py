"""Wire contracts, independent of feature flags, provider health and employee policy."""

from types import MappingProxyType
from typing import Any

API_VERSION = 1
CONTRACT_VERSIONS = MappingProxyType(
    {
        "capabilities": 1,
        "agentTeams": 1,
        "agentSkills": 1,
        "eccSkills": 1,
        "executionEvidence": 1,
        "verifiedLearning": 1,
        "codingWorkflow": 1,
        "projectArchitect": 1,
        "manualTeams": 1,
        "readiness": 1,
        "releases": 1,
    }
)
CONTRACT_DEPENDENCIES = MappingProxyType(
    {
        "agentTeams": ("capabilities",),
        "eccSkills": ("agentSkills",),
        "verifiedLearning": ("executionEvidence",),
        "codingWorkflow": ("agentTeams",),
        "projectArchitect": ("codingWorkflow",),
        "manualTeams": ("agentTeams",),
    }
)


def supports_contract(info: Any, name: str) -> bool:
    """Negotiate known exact versions; unknown extensions cannot grant a capability."""
    if not isinstance(info, dict) or type(info.get("api")) is not int or info["api"] != API_VERSION:
        return False
    versions = info.get("contracts")
    if not isinstance(versions, dict) or name not in CONTRACT_VERSIONS:
        return False
    version = versions.get(name)
    return (
        type(version) is int
        and version == CONTRACT_VERSIONS[name]
        and all(supports_contract(info, dependency) for dependency in CONTRACT_DEPENDENCIES.get(name, ()))
    )
