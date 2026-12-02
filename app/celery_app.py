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

Chat generations (every AI call behind /v1/chat/completions) run on a
second, dedicated queue - see app.services.worker_runs:

    web: validate + bill -> worker_runs.submit() --> Redis (queue "chat")
    chat worker: ichat.run -> chat_runner (routing, memory, providers,
                 enforcement) -> frames appended to a Redis stream
    web: tails that stream back to the browser as SSE

Research jobs keep the prefork worker below (default queue); chats are
I/O-bound and long-lived, so they get a threads-pool worker whose tasks all
share ONE event loop (one DB engine / HTTP client for many concurrent chats):

Run:  celery -A app.celery_app worker -B --concurrency=2
      celery -A app.celery_app worker -Q chat --pool=threads --concurrency=32 -n chat@%h
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading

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
    task_routes={"ichat.run": {"queue": "chat"}},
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
# The loop runs in a daemon thread; Celery task threads submit coroutines to
# it and block on the result - that is what lets a threads-pool worker serve
# dozens of concurrent chats on one loop.
_loop: asyncio.AbstractEventLoop | None = None
_loop_pid = 0
_loop_lock = threading.Lock()
_init_lock: asyncio.Lock | None = None
_ready = False
_gateway = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop, _loop_pid
    with _loop_lock:
        if _loop is None or _loop.is_closed() or _loop_pid != os.getpid():
            loop = asyncio.new_event_loop()

            def _run() -> None:
                asyncio.set_event_loop(loop)
                loop.run_forever()

            threading.Thread(target=_run, daemon=True, name="ichat-loop").start()
            _loop, _loop_pid = loop, os.getpid()
        return _loop


def run_coro(coro):
    """Run a coroutine on the worker's shared loop from any task thread."""
    return asyncio.run_coroutine_threadsafe(coro, _get_loop()).result()


def get_gateway():
    """The worker process's provider gateway (created by _init_once)."""
    return _gateway


async def _init_once() -> None:
    global _ready, _init_lock, _gateway
    if _ready:
        return
    if _init_lock is None:
        _init_lock = asyncio.Lock()
    async with _init_lock:
        if _ready:
            return
        from app.gateway import Gateway
        from app.services import evidence_store as ev
        from app.services import research_v2 as rv2
        from app.services.skills import load_packaged_skills

        ev.ensure_vector_collection()
        _gateway = Gateway()
        rv2.configure(_gateway)
        try:
            load_packaged_skills()
        except Exception:
            log.exception("packaged skills failed to load")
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
    did = run_coro(_work())
    if did:
        kick(0)          # more may be waiting - keep draining
    return did


async def _run(run_id: str, kind: str, spec: dict) -> None:
    from app.services import worker_runs

    await _init_once()
    await worker_runs.execute(run_id, kind, spec)


# At-most-once on purpose: a chat generation is billed + streamed, so a
# crashed worker must NOT redeliver and silently re-run it. The web side
# notices the dead run via the heartbeat and tells the user to resend.
@celery.task(name="ichat.run", acks_late=False, ignore_result=True)
def run(run_id: str, kind: str, spec: dict) -> None:
    run_coro(_run(run_id, kind, spec))
