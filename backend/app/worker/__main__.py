"""Standalone worker entrypoint: python -m backend.app.worker."""

from __future__ import annotations

import asyncio
import signal

from backend.app.db.session import SessionLocal, _default_engine, init_db
from backend.app.worker.runner import run_worker_loop


async def main() -> None:
    init_db(_default_engine)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass
    await run_worker_loop(SessionLocal, stop_event)


if __name__ == "__main__":
    asyncio.run(main())
