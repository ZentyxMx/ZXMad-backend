"""What the employee's department can use: models, agents, repositories, project templates,
A2A agents and MCP servers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from .. import metrics
from ..code.projects import ProjectError, architectures
from ..code.repos import GitError
from ..store import Employee
from .deps import Api
from .schemas import ProjectIn

log = logging.getLogger("mad")


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/router")
    async def router_status(_: Employee = Depends(employee)) -> dict[str, Any]:
        return await svc().router.status()

    @router.get("/v1/agents")
    async def agents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.agents(emp)

    @router.get("/v1/repos")
    async def repos(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The repositories the code agent may work on for the employee's department."""
        code = svc().code
        return code.listing(emp.department_id) if code is not None else []

    @router.get("/v1/architectures")
    async def list_architectures(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """Templates for new projects; empty when MAD_PROJECTS_ROOT is not set."""
        code = svc().code
        return [a.public() for a in architectures()] if code is not None and code.projects is not None else []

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
