"""What the employee's department can use: models, agents, repositories, project templates,
A2A agents and MCP servers."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .. import metrics
from ..agent_factory import AgentTemplateView
from ..capabilities import Capabilities, inventory
from ..ci import generate as generate_ci
from ..code.imports import SnapshotIn, import_snapshot
from ..code.projects import ProjectError, architectures
from ..code.repos import GitError
from ..deployments import DeploymentPlanError, environments_of
from ..deployments import plan as deployment_plan
from ..ollama import inventory as ollama_inventory
from ..readiness import Readiness
from ..store import Employee
from .deps import Api, guarded
from .schemas import DeploymentPlanIn, ProjectIn

log = logging.getLogger("mad")


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/readiness", response_model=Readiness)
    async def readiness(response: Response, _: Employee = Depends(employee)) -> Readiness:
        response.headers["Cache-Control"] = "no-store"
        return await api.readiness.get()

    @router.get("/v1/capabilities", response_model=Capabilities)
    async def capabilities(emp: Employee = Depends(employee)) -> Capabilities:
        return inventory(svc().brain, emp)

    @router.get("/v1/agent-templates", response_model=list[AgentTemplateView])
    async def agent_templates(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.agent_templates(emp)

    @router.get("/v1/skills")
    async def skills(emp: Employee = Depends(employee), include_ecc: bool = Query(False, alias="includeEcc")) -> dict:
        return svc().brain.skill_catalog(emp, include_ecc=include_ecc)

    @router.get("/v1/team-options")
    async def team_options(
        repo: str | None = Query(None, max_length=40), emp: Employee = Depends(employee)
    ) -> dict[str, Any]:
        return guarded(lambda: svc().brain.team_options(emp, repo or None))

    @router.get("/v1/router")
    async def router_status(_: Employee = Depends(employee)) -> dict[str, Any]:
        return await svc().router.status()

    @router.get("/v1/models")
    async def model_queues(_: Employee = Depends(employee)) -> dict[str, Any]:
        """Model Router queues (MAD + MADI 3.0): limits, capabilities and load per model alias, and
        what the own server's Ollama really has (installed tags, capabilities, VRAM) when configured."""
        s = svc()
        installed = await ollama_inventory(s.llm.http, s.settings.ollama_url) if s.settings.ollama_url else None
        return {"enabled": s.settings.model_registry_enabled, "models": s.router.gate.snapshot(), "ollama": installed}

    @router.get("/v1/chat-models")
    async def chat_models(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        brain = svc().brain
        names = {
            "plan": ("Nemotron 3 Ultra 550B-A55B", "Análisis, planificación y conversación"),
            "work": ("Nemotron 3.5 Lightning 30B-A3B", "Conversación y búsqueda"),
            "code": ("Qwen3 · 8B", "Programación local"),
            "vision": ("Nemotron 3 Nano Omni 30B-A3B Reasoning", "Conversación multimodal"),
            "guard": ("Nemotron 3.5 Content Safety", "Protección automática de entradas y salidas"),
            "embed": ("Nemotron 3 Embed 1B", "Indexación y búsqueda semántica automática"),
        }
        out = []
        for role, (label, purpose) in names.items():
            ep = getattr(brain.s, role, None)
            available = ep is not None and role not in brain.policy(emp.department_id).disabled_agents
            if role == "code":
                available = available and brain.s.code_enabled
            out.append(
                {
                    "id": role,
                    "name": label if ep and ep.model == "mad-" + role else ep.model if ep else label,
                    "purpose": purpose,
                    "model": ep.model if ep else None,
                    "selectable": role not in ("guard", "embed"),
                    "available": available,
                }
            )
        return out

    @router.get("/v1/agents")
    async def agents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.agents(emp)

    @router.get("/v1/repos")
    async def repos(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The repositories the code agent may work on for the employee's department."""
        code = svc().code
        return (
            [
                {
                    **repo,
                    "codingWorkflowAvailable": svc().brain.coding_workflow_available(emp.department_id, repo["name"]),
                    "projectWorkflowAvailable": svc().brain.project_workflow_available(emp.department_id, repo["name"]),
                }
                for repo in code.listing(emp.department_id)
            ]
            if code is not None
            else []
        )

    @router.get("/v1/repos/{name}/ci")
    async def repo_ci(
        name: str, provider: Literal["github", "gitlab"] = "github", emp: Employee = Depends(employee)
    ) -> dict[str, Any]:
        """A CI pipeline built from the repository's commands, for a person to review and commit.
        No side effects: MAD neither writes nor runs it."""
        code = svc().code
        cfg = code.repo(name, emp.department_id) if code is not None else None
        if cfg is None:
            raise HTTPException(404, "repository not found")
        return generate_ci(name, cfg, provider)

    @router.get("/v1/environments")
    async def environments(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """Deployment environments the operator declared on the department's repositories."""
        code = svc().code
        if code is None:
            return []
        repos = code.all().for_department(emp.department_id)
        return [
            env
            for name, cfg in sorted(repos.items())
            for env in environments_of(name, cfg, deploy_enabled=svc().settings.deploy_enabled)
        ]

    @router.post("/v1/deployments/plan")
    async def plan_deployment(body: DeploymentPlanIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        """What promoting a commit would take. No side effects; nothing is deployed (P3, plan only)."""
        code = svc().code
        cfg = code.repo(body.repo, emp.department_id) if code is not None else None
        if code is None or cfg is None:
            raise HTTPException(404, "repository not found")
        known, refs = await code.git.resolve_commit(body.repo, body.commit)
        try:
            return deployment_plan(
                body.repo,
                cfg,
                body.environment,
                body.commit,
                commit_known=known,
                containing_refs=refs,
                deploy_enabled=svc().settings.deploy_enabled,
            )
        except DeploymentPlanError as e:
            raise HTTPException(409, str(e)) from e

    @router.get("/v1/architectures")
    async def list_architectures(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """Templates for new projects; empty when MAD_PROJECTS_ROOT is not set."""
        code = svc().code
        return [a.public() for a in architectures()] if code is not None and code.projects is not None else []

    @router.post("/v1/repos/import")
    async def import_repo(body: SnapshotIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        code = svc().code
        if code is None or code.projects is None:
            raise HTTPException(409, "folder imports require MAD_PROJECTS_ROOT and the code agent")
        try:
            result = await import_snapshot(code.projects, body, emp.id, emp.department_id)
        except (ProjectError, GitError) as e:
            raise HTTPException(422, "could not import source snapshot: check branch, paths and size") from e
        svc().store.audit(
            f"emp-{emp.id}",
            emp.id,
            "project",
            None,
            f"imported {result['repo']}",
            actor=emp.id,
            department_id=emp.department_id,
        )
        return result

    @router.post("/v1/projects")
    async def create_project(body: ProjectIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        """Creates the project (folder, template, ARCHITECTURE.md, git on main) and registers it as a
        repository of the employee's department for code goals."""
        s = svc()
        code = s.code
        if code is None or code.projects is None:
            raise HTTPException(409, "new projects are not enabled on this MAD (MAD_PROJECTS_ROOT)")
        custom = (body.custom_architecture or "").strip()
        if custom:
            # It becomes ARCHITECTURE.md, which the code agent reads: checked like any input (rule 1).
            verdict = await s.guard.check_input(f"Architecture of project {body.name}:\n{custom}")
            metrics.GUARD.labels("input", "safe" if verdict.safe else verdict.reason).inc()
            if not verdict.safe:
                raise HTTPException(
                    422,
                    "the Safety Guard could not give a verdict"
                    if verdict.reason != "unsafe"
                    else f"blocked by the Safety Guard ({', '.join(verdict.categories) or 'unsafe content'})",
                )
        try:
            cfg, arch = await code.projects.create(
                body.name, body.architecture, emp.department_id, set(code.repos.repos), custom or None
            )
        except ProjectError as e:
            raise HTTPException(422, str(e)) from e
        except GitError as e:
            log.warning("project %s: %s", body.name, e)
            raise HTTPException(500, "could not create the project's git repository") from e
        s.store.audit(
            f"emp-{emp.id}",
            emp.id,
            "project",
            None,
            f"created {body.name} ({arch.id})",
            actor=emp.id,
            department_id=emp.department_id,
        )
        return {"repo": body.name, "branch": cfg.branch, "architecture": arch.id, "commands": sorted(cfg.commands)}

    @router.get("/v1/remote-agents")
    async def remote_agents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """External A2A agents the department may use through the `remote` agent."""
        remote = svc().remote
        return remote.status(emp.department_id) if remote is not None else []

    @router.get("/v1/mcp")
    async def mcp_servers(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The MCP servers the employee's department may use, with their classified tools."""
        mcp = svc().mcp
        return mcp.status(emp.department_id) if mcp is not None else []

    @router.post("/v1/mcp/refresh")
    async def mcp_refresh(emp: Employee = Depends(employee)) -> dict[str, bool]:
        """Reconnects every MCP server and reloads its tools (admins only)."""
        if emp.role != "admin":
            raise HTTPException(403, "only admins can refresh the MCP servers")
        mcp = svc().mcp
        if mcp is not None:
            await mcp.refresh()
        return {"ok": True}

    return router
