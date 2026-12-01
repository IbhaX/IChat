"""Celery worker for iChat's durable research jobs.

The job queue itself is unchanged: `jobs` rows in the database, claimed with
an atomic lease (app.services.jobqueue.JobRunner). What moves is *who runs
them*. Instead of an in-process loop inside the web app, a Celery worker
claims and executes jobs, so a web restart/deploy no longer interrupts a
research run and long runs don't compete with request handling.

    web: create_run() -> enqueue(job row) -> kick() --> Redis --> worker
    worker: ichat.work -> JobRunner.run_once() (claim + run one job)
            -> if it did work, kick again to keep draining
    beat:   ichat.work every 30s  (picks up expired leases / missed kicks)

Progress is already persisted as run events in the database, so the SSE
endpoint keeps working unchanged. Set RESEARCH_WORKER_ENABLED=false for the
web service so it doesn't also run the in-process loop.

Run:  celery -A app.celery_app worker -B --concurrency=2
"""
from __future__ import annotations

import asyncio
import logging
import os

from celery import Celery

log = logging.getLogger("nova.celery")

BROKER_URL = os.getenv("ICHAT_CELERY_BROKER", "redis://127.0.0.1:6379/3")
CELERY_JOB_KINDS = frozenset({"run_research"})

celery = Celery("ichat", broker=BROKER_URL, backend=None)
celery.conf.update(
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    task_time_limit=3 * 3600,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
    beat_schedule={"ichat-sweep": {"task": "ichat.work", "schedule": 30.0}},
)


def kick(countdown: int = 2) -> bool:
    """Ask the worker to claim the next runnable job (best effort)."""
    try:
        celery.send_task("ichat.work", countdown=countdown)
        return True
    except Exception:
        log.warning("could not reach the celery broker", exc_info=True)
        return False


# One long-lived event loop per worker process: the async DB engine and the
# provider gateway (httpx) are bound to it, so tasks must not use asyncio.run.
_loop: asyncio.AbstractEventLoop | None = None
_ready = False


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
    return _loop


async def _init_once() -> None:
    global _ready
    if _ready:
        return
    from app.gateway import Gateway
    from app.services import evidence_store as ev
    from app.services import research_v2 as rv2

    ev.ensure_vector_collection()
    rv2.configure(Gateway())
    _ready = True
    log.info("ichat worker initialised")


async def _work() -> bool:
    from app.db import get_session_factory
    from app.services.jobqueue import JobRunner

    await _init_once()
    runner = JobRunner(get_session_factory())
    return await runner.run_once()


@celery.task(name="ichat.work", acks_late=True)
def work() -> bool:
    did = _get_loop().run_until_complete(_work())
    if did:
        kick(0)          # more may be waiting - keep draining
    return did
