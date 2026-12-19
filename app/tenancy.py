"""The one place that decides which tenant a request belongs to."""
from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, Header, Path

from app.config import api_keys
from app.errors import ApiProblem
from app.logs import tenant_var


def _tenant_for_key(key: str) -> str | None:
    for known, tenant in api_keys().items():
        if hmac.compare_digest(known.encode(), key.encode()):
            return tenant
    return None


async def current_tenant(  # async so the tenant log context reaches the handler
    tenant: Annotated[str, Path(description="The school group")],
    x_api_key: Annotated[str | None, Header(alias="X-Api-Key")] = None,
) -> str:
    authenticated = _tenant_for_key(x_api_key) if x_api_key else None
    if authenticated is None:
        raise ApiProblem(401, "unauthorized", "Send a valid API key in the X-Api-Key header.")
    if authenticated != tenant:
        # 404, not 403: don't confirm another tenant's data exists.
        raise ApiProblem(404, "not_found", "The requested resource was not found.")
    tenant_var.set(authenticated)
    return authenticated


Tenant = Annotated[str, Depends(current_tenant)]
