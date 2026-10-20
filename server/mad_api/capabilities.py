"""Authenticated capability inventory. Configuration is not a health probe or a grant."""

from __future__ import annotations

from typing import Literal

from .agent_factory import TEMPLATES
from .models import Camel, now_ms
from .registry import SPECS
from .store import Employee


class Capability(Camel):
    id: str
    implemented: bool = True
    configured: bool
    authorized: bool
    available: bool
    health: Literal["unknown"] = "unknown"
    checked_at: int | None = None


class Capabilities(Camel):
    schema_version: int = 1
    generated_at: int
    capabilities: list[Capability]


def inventory(brain, employee: Employee) -> Capabilities:
    disabled = brain.policy(employee.department_id).disabled_agents
    items = []
    for agent in SPECS:
        # Evaluate configuration within this department (MCP/A2A scopes), without its deny list.
        configured = bool(brain.router.chain(agent.model_role))
        if agent.mcp:
            configured = configured and bool(brain._mcp_tools(employee.department_id, agent.mcp_role))
        elif agent.remote:
            configured = configured and bool(brain.remote and brain.remote.available(employee.department_id))
        elif agent.media:
            configured = configured and (
                bool(brain.router.chain("vision")) if "look" in agent.media else brain.media is not None
            )
        elif agent.repo and not configured and brain.code is not None:
            configured = brain.code.can_delegate(employee.department_id, None) or brain.code.can_use_cloud(
                employee.department_id, None
            )
        authorized = agent.id not in disabled
        items.append(
            Capability(id=agent.id, configured=configured, authorized=authorized, available=configured and authorized)
        )
    enabled = brain.s.agent_factory_enabled
    permitted = any(t.id not in disabled and t.agent not in disabled for t in TEMPLATES.values())
    items.append(
        Capability(id="agentFactory", configured=enabled, authorized=permitted, available=enabled and permitted)
    )
    workflow_configured = enabled and brain.s.coding_workflow_enabled
    workflow_available = bool(
        workflow_configured
        and brain.code
        and any(
            brain.coding_workflow_available(employee.department_id, r["name"])
            for r in brain.code.listing(employee.department_id)
        )
    )
    items.append(
        Capability(
            id="codingWorkflow",
            configured=workflow_configured,
            authorized=all(
                t not in disabled for t in ("architect", "backend", "qa", "code-reviewer", "analyst", "code")
            ),
            available=workflow_available,
        )
    )
    handoff = enabled and brain.s.team_writer_handoff_enabled
    items.append(
        Capability(
            id="projectArchitect",
            configured=workflow_configured and brain.s.project_architect_enabled,
            authorized=all(
                t not in disabled for t in ("architect", "backend", "qa", "code-reviewer", "analyst", "code")
            ),
            available=workflow_available and brain.s.project_architect_enabled,
        )
    )
    writers_permitted = any(
        t.resolve().repo and t.id not in disabled and t.agent not in disabled for t in TEMPLATES.values()
    )
    items.append(
        Capability(
            id="writerHandoff",
            configured=handoff,
            authorized=writers_permitted,
            available=handoff and writers_permitted,
        )
    )
    return Capabilities(generated_at=now_ms(), capabilities=items)
