"""FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.api.routes import router
from backend.app.db.session import _default_engine, init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(_default_engine)
    yield


app = FastAPI(title="PulseRecover API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
