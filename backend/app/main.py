"""FastAPI application entrypoint with startup credential validation and background worker."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.routes import get_notifier, get_payment_link_adapter, router
from backend.app.config import get_settings
from backend.app.db.session import SessionLocal, _default_engine, init_db
from backend.app.worker.runner import run_worker_loop


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.validate_startup()
    init_db(_default_engine)

    stop_event = asyncio.Event()
    worker_task = None
    if settings.enable_background_worker:
        adapter = get_payment_link_adapter(settings)
        notifier = get_notifier()
        worker_task = asyncio.create_task(
            run_worker_loop(
                SessionLocal,
                stop_event,
                poll_interval_seconds=0.5,
                adapter=adapter,
                notifier=notifier,
            )
        )
    try:
        yield
    finally:
        stop_event.set()
        if worker_task is not None:
            await worker_task


app = FastAPI(title="PulseRecover API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
