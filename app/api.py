"""HTTP routes for openapi.yaml."""
from __future__ import annotations

import base64
import json
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Query
from pydantic import BaseModel, StrictInt

from app import services
from app.builder import run_build
from app.errors import ApiProblem
from app.tenancy import Tenant, current_tenant

router = APIRouter(prefix="/v1/tenants/{tenant}", dependencies=[Depends(current_tenant)])

Version = Annotated[int | None, Query(description="Version to read")]
Limit = Annotated[int, Query(ge=1, le=1000)]
Cursor = Annotated[str | None, Query()]


class BuildRequest(BaseModel):
    version: StrictInt


class JoinSide(BaseModel):
    dataset: str
    column: str
    version: StrictInt | None = None


class JoinRequest(BaseModel):
    left: JoinSide
    right: JoinSide


def encode_cursor(parts: list[Any] | None) -> str | None:
    if parts is None:
        return None
    return base64.urlsafe_b64encode(json.dumps(parts, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None, shape: tuple[type, ...]) -> tuple | None:
    if cursor is None:
        return None
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if (isinstance(parts, list) and len(parts) == len(shape)
                and all(isinstance(p, t) and not isinstance(p, bool) for p, t in zip(parts, shape))):
            return tuple(parts)
    except (ValueError, UnicodeError):
        pass
    raise ApiProblem(422, "invalid_cursor", "cursor is not valid. Use next_cursor from the previous page as is.")


@router.post("/suggestions", status_code=201)
def post_suggestion(tenant: Tenant, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    return services.submit_suggestion(tenant, body)


@router.get("/suggestions/{suggestion_id}")
def get_suggestion(tenant: Tenant, suggestion_id: str) -> dict[str, Any]:
    return services.get_suggestion(tenant, suggestion_id)


@router.post("/suggestions/{suggestion_id}/approve")
def approve_suggestion(tenant: Tenant, suggestion_id: str,
                       body: Annotated[dict[str, Any] | None, Body()] = None) -> dict[str, Any]:
    return services.approve_suggestion(tenant, suggestion_id, body or {})


@router.get("/datasets/{dataset}/versions")
def list_versions(tenant: Tenant, dataset: str) -> dict[str, Any]:
    return services.list_versions(tenant, dataset)


@router.get("/datasets/{dataset}/versions/{version}")
def get_version(tenant: Tenant, dataset: str, version: int) -> dict[str, Any]:
    return services.get_version(tenant, dataset, version)


@router.post("/datasets/{dataset}/builds", status_code=202)
def post_build(tenant: Tenant, dataset: str, body: BuildRequest, background: BackgroundTasks) -> dict[str, Any]:
    job_id = services.queue_build(tenant, dataset, body.version)
    background.add_task(run_build, job_id, tenant, dataset, body.version)
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def get_job(tenant: Tenant, job_id: str) -> dict[str, Any]:
    return services.get_job(tenant, job_id)


@router.get("/datasets/{dataset}/rows")
def get_rows(tenant: Tenant, dataset: str, version: Version = None, limit: Limit = 100,
             cursor: Cursor = None) -> dict[str, Any]:
    page = services.read_rows(tenant, dataset, version, limit, decode_cursor(cursor, (int, str, int)))
    page["next_cursor"] = encode_cursor(page["next_cursor"])
    return page


@router.get("/datasets/{dataset}/rejected")
def get_rejected(tenant: Tenant, dataset: str, version: Annotated[int, Query()], limit: Limit = 100,
                 cursor: Cursor = None) -> dict[str, Any]:
    page = services.read_rejected(tenant, dataset, version, limit, decode_cursor(cursor, (str, int, int)))
    page["next_cursor"] = encode_cursor(page["next_cursor"])
    return page


@router.post("/joins/check")
def check_join(tenant: Tenant, body: JoinRequest) -> dict[str, Any]:
    return services.check_join(tenant, body.left.model_dump(), body.right.model_dump())


@router.post("/datasets/{dataset}/versions/{version}/activate")
def activate(tenant: Tenant, dataset: str, version: int) -> dict[str, Any]:
    return services.activate(tenant, dataset, version)


@router.post("/datasets/{dataset}/versions/{version}/rollback")
def rollback(tenant: Tenant, dataset: str, version: int) -> dict[str, Any]:
    return services.rollback(tenant, dataset, version)
