"""The employee's connections to services (MAD 3.0 Integration Hub, Bloque E). Secrets go in once and
never come back out: responses show the account and site, never a token."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ..integrations import CATALOG, IntegrationError
from ..store import Employee
from .deps import Api

STATUS = {"unavailable": 503, "not_connected": 404, "bad_site": 422, "auth": 422, "invalid": 422, "rate_limited": 503}


class JiraConnectIn(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True
    )
    site: str = Field(min_length=8, max_length=200, description="https://<tenant>.atlassian.net")
    email: str = Field(min_length=3, max_length=200)
    api_token: str = Field(min_length=8, max_length=500)


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    def hub():
        manager = svc().integrations
        if manager is None:
            raise HTTPException(503, "the Integration Hub is not available")
        return manager

    def fail(e: IntegrationError) -> HTTPException:
        return HTTPException(STATUS.get(e.code, 502), e.message)

    @router.get("/v1/integrations")
    def integrations(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return hub().list(emp.id, emp.department_id)

    @router.post("/v1/integrations/jira/connect")
    async def connect_jira(body: JiraConnectIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return await hub().connect_jira(emp.id, emp.department_id, body.site, body.email, body.api_token)
        except IntegrationError as e:
            raise fail(e) from e

    @router.post("/v1/integrations/{provider}/connect")
    def connect_other(provider: str, _: Employee = Depends(employee)) -> None:
        if provider not in CATALOG:
            raise HTTPException(404, "unknown integration")
        raise HTTPException(501, f"{CATALOG[provider]['name']} has no connector yet")

    @router.get("/v1/integrations/{provider}/health")
    async def health(provider: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        if provider not in CATALOG:
            raise HTTPException(404, "unknown integration")
        try:
            return await hub().health(emp.id, emp.department_id, provider)
        except IntegrationError as e:
            raise fail(e) from e

    @router.delete("/v1/integrations/{provider}", status_code=204)
    def disconnect(provider: str, emp: Employee = Depends(employee)) -> Response:
        if not hub().disconnect(emp.id, emp.department_id, provider):
            raise HTTPException(404, "not connected")
        return Response(status_code=204)

    return router
