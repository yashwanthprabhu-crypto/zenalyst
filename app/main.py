"""FastAPI application wiring."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI

from app.api import router
from app.db import close_pool
from app.errors import install_error_handlers
from app.logs import RequestContextMiddleware, configure_logging

configure_logging(os.environ.get("LOG_LEVEL", "INFO").upper())


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    yield
    close_pool()


app = FastAPI(title="SchoolSync schema registry and clean-table service", version="1.0.0", lifespan=lifespan)
app.add_middleware(RequestContextMiddleware)
install_error_handlers(app)
app.include_router(router)
