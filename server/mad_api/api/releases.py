"""Releases (P3): request, follow and cancel the promotion of a commit (releases.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException

from ..releases import ReleaseError, ReleaseService
from ..store import Employee
from .deps import Api
from .schemas import DeploymentIn


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    def service() -> ReleaseService:
        releases = svc().releases
        if releases is None:
            raise HTTPException(409, "releases need the code agent's repositories")
        return releases

    def refused(e: ReleaseError) -> HTTPException:
        return HTTPException(404 if "not found" in str(e) else 409, str(e))

    @router.post("/v1/deployments", status_code=202)
    async def request_release(
        body: DeploymentIn,
        emp: Employee = Depends(employee),
        idempotency_key: str | None = Header(default=None, max_length=100),
    ) -> dict[str, Any]:
        """Starts a release: checks at the commit, then each environment of the chain with its
        approval, deploy, health check and, on failure, rollback. Repeating it with the same
        `Idempotency-Key` returns the same release."""
        try:
            return service().request(emp, body.repo, body.environment, body.commit, idempotency_key)
        except ReleaseError as e:
            raise refused(e) from e

    @router.get("/v1/deployments")
    def list_releases(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return service().list_of(emp)

    @router.get("/v1/deployments/{release_id}")
    def get_release(release_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return service().get(emp, release_id)
        except ReleaseError as e:
            raise refused(e) from e

    @router.post("/v1/deployments/{release_id}/rollback", status_code=202)
    async def rollback_release(
        release_id: str,
        emp: Employee = Depends(employee),
        idempotency_key: str | None = Header(default=None, max_length=100),
    ) -> dict[str, Any]:
        """Undoes a succeeded release in its environment (a new release of kind `rollback`)."""
        try:
            return service().rollback(emp, release_id, idempotency_key)
        except ReleaseError as e:
            raise refused(e) from e

    @router.post("/v1/deployments/{release_id}/cancel")
    def cancel_release(release_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return service().cancel(emp, release_id)
        except ReleaseError as e:
            raise refused(e) from e

    return router
