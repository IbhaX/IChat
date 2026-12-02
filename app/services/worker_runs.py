"""AI generations that run in the Celery worker, not in the web process.

The web route validates + bills the request, then ``submit()``s a *run*: a
JSON-serialisable spec handed to the ``ichat.run`` Celery task (queue
``chat``). The worker executes the registered runner for the run's ``kind``
(an async generator of SSE frames) and appends every frame to a Redis
stream. The web process only ``tail()``s that stream back to the browser.

Why: a web restart/deploy, a dropped client connection or a slow request
handler can no longer interrupt or change a generation - the worker owns it
end to end (routing probe, memory, provider calls, enforcement, reply
persistence). Frames are buffered, so a refreshed page re-attaches and
replays from the first frame.

Layout (per run, TTL ``TTL_S`` after it ends):

    ichat:run:<id>:f   stream  - SSE frames (field ``f``) + an end marker
    ichat:run:<id>:m   hash    - status/model/error/heartbeat/final reply
    ichat:run:<id>:x   string  - cancel flag
    ichat:conv:<key>   string  - run id currently answering a conversation

Liveness: the worker heartbeats ``hb`` every few seconds; ``tail`` turns a
stale heartbeat (worker died) or a run nobody picked up into an error frame
instead of hanging.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any, Protocol

log = logging.getLogger("nova.runs")

_END = b"\x00ichat-end"
_KEEPALIVE = b": ka\n\n"
_DONE = b"data: [DONE]\n\n"

TTL_S = 3600                 # finished runs stay replayable for 1h
CONV_TTL_S = 7200
MAX_FRAMES = 50_000
MAX_REPLY = 200_000
HEARTBEAT_S = 3.0
BLOCK_MS = 5_000             # tail wakes this often to check liveness / keepalive
STALE_S = 30.0               # running, but no heartbeat for this long => dead
QUEUE_TIMEOUT_S = float(os.getenv("ICHAT_RUN_QUEUE_TIMEOUT", "90"))
RUN_MAX_S = float(os.getenv("ICHAT_RUN_MAX_S", "1800"))
ACTIVE = ("queued", "running")


class WorkerUnavailable(RuntimeError):
    """The run could not be handed to a worker (broker/store down)."""


# ------------------------------------------------------------------ stores

class RunStore(Protocol):
    start_cursor: str

    async def create(self, run_id: str, meta: dict[str, Any]) -> None: ...
    async def add(self, run_id: str, frame: bytes) -> None: ...
    async def read(self, run_id: str, cursor: str,
                   block_ms: int) -> tuple[list[bytes], str]: ...
    async def set_meta(self, run_id: str, **kw: Any) -> None: ...
    async def get_meta(self, run_id: str) -> dict[str, str]: ...
    async def expire(self, run_id: str) -> None: ...
    async def request_cancel(self, run_id: str) -> None: ...
    async def is_cancelled(self, run_id: str) -> bool: ...
    async def set_conv(self, key: str, run_id: str) -> None: ...
    async def get_conv(self, key: str) -> str | None: ...


def _strs(kw: dict[str, Any]) -> dict[str, str]:
    return {k: ("" if v is None else str(v)) for k, v in kw.items()}


class RedisStore:
    start_cursor = "0-0"

    def __init__(self, url: str) -> None:
        self.url = url
        self._clients: dict[int, Any] = {}

    def _r(self) -> Any:
        # redis.asyncio connections are bound to the loop that made them.
        import redis.asyncio as aioredis

        lid = id(asyncio.get_running_loop())
        c = self._clients.get(lid)
        if c is None:
            # Read timeout well above BLOCK_MS so a blocking XREAD normally
            # returns before the client gives up on the socket.
            c = aioredis.Redis.from_url(
                self.url, decode_responses=False,
                socket_timeout=BLOCK_MS / 1000 + 10,
                socket_connect_timeout=5, health_check_interval=30)
            self._clients[lid] = c
        return c

    @staticmethod
    def _k(run_id: str, part: str) -> str:
        return f"ichat:run:{run_id}:{part}"

    async def create(self, run_id: str, meta: dict[str, Any]) -> None:
        r = self._r()
        await r.hset(self._k(run_id, "m"), mapping=_strs(meta))
        await r.expire(self._k(run_id, "m"), TTL_S + CONV_TTL_S)

    async def add(self, run_id: str, frame: bytes) -> None:
        await self._r().xadd(self._k(run_id, "f"), {"f": frame},
                             maxlen=MAX_FRAMES, approximate=True)

    async def read(self, run_id: str, cursor: str,
                   block_ms: int) -> tuple[list[bytes], str]:
        from redis.exceptions import ConnectionError as RedisConnError
        from redis.exceptions import TimeoutError as RedisTimeout

        try:
            res = await self._r().xread(
                {self._k(run_id, "f"): cursor}, count=200,
                block=max(1, block_ms))
        except (TimeoutError, asyncio.TimeoutError, RedisTimeout):
            # The client's read timeout can fire at the same moment the
            # blocking XREAD expires on the server. That only means "no
            # new frames yet" - never let it abort the client's stream.
            return [], cursor
        except RedisConnError:
            # Dropped connection: redis-py reconnects on the next call.
            await asyncio.sleep(0.5)
            return [], cursor
        items: list[bytes] = []
        for _key, entries in res or []:
            for eid, fields in entries:
                cursor = eid.decode() if isinstance(eid, bytes) else eid
                items.append(fields[b"f"])
        return items, cursor

    async def set_meta(self, run_id: str, **kw: Any) -> None:
        await self._r().hset(self._k(run_id, "m"), mapping=_strs(kw))

    async def get_meta(self, run_id: str) -> dict[str, str]:
        raw = await self._r().hgetall(self._k(run_id, "m"))
        return {k.decode(): v.decode("utf-8", "replace")
                for k, v in (raw or {}).items()}

    async def expire(self, run_id: str) -> None:
        r = self._r()
        for part in ("f", "m", "x"):
            await r.expire(self._k(run_id, part), TTL_S)

    async def request_cancel(self, run_id: str) -> None:
        await self._r().set(self._k(run_id, "x"), "1", ex=TTL_S)

    async def is_cancelled(self, run_id: str) -> bool:
        return bool(await self._r().exists(self._k(run_id, "x")))

    async def set_conv(self, key: str, run_id: str) -> None:
        await self._r().set(f"ichat:conv:{key}", run_id, ex=CONV_TTL_S)

    async def get_conv(self, key: str) -> str | None:
        v = await self._r().get(f"ichat:conv:{key}")
        return v.decode() if v else None


class MemoryStore:
    """In-process store with the same semantics (tests, single-process dev)."""

    start_cursor = "0"

    def __init__(self) -> None:
        self.frames: dict[str, list[bytes]] = {}
        self.meta: dict[str, dict[str, str]] = {}
        self.cancel: set[str] = set()
        self.conv: dict[str, str] = {}
        self._cond: asyncio.Condition | None = None

    def _c(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    async def create(self, run_id: str, meta: dict[str, Any]) -> None:
        self.meta[run_id] = _strs(meta)
        self.frames.setdefault(run_id, [])

    async def add(self, run_id: str, frame: bytes) -> None:
        async with self._c():
            self.frames.setdefault(run_id, []).append(frame)
            self._c().notify_all()

    async def read(self, run_id: str, cursor: str,
                   block_ms: int) -> tuple[list[bytes], str]:
        idx = int(cursor)
        fr = self.frames.setdefault(run_id, [])
        if idx >= len(fr):
            async with self._c():
                with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self._c().wait_for(lambda: idx < len(fr)),
                        timeout=block_ms / 1000)
        out = fr[idx:]
        return out, str(idx + len(out))

    async def set_meta(self, run_id: str, **kw: Any) -> None:
        self.meta.setdefault(run_id, {}).update(_strs(kw))

    async def get_meta(self, run_id: str) -> dict[str, str]:
        return dict(self.meta.get(run_id, {}))

    async def expire(self, run_id: str) -> None:
        return None

    async def request_cancel(self, run_id: str) -> None:
        self.cancel.add(run_id)

    async def is_cancelled(self, run_id: str) -> bool:
        return run_id in self.cancel

    async def set_conv(self, key: str, run_id: str) -> None:
        self.conv[key] = run_id

    async def get_conv(self, key: str) -> str | None:
        return self.conv.get(key)


_store: RunStore | None = None


def redis_url() -> str:
    return os.getenv("ICHAT_REDIS_URL") or os.getenv(
        "ICHAT_CELERY_BROKER", "redis://127.0.0.1:6379/3")


def get_store() -> RunStore:
    global _store
    if _store is None:
        _store = RedisStore(redis_url())
    return _store


def set_store(store: RunStore | None) -> None:
    global _store
    _store = store


def enabled() -> bool:
    from app.config import get_settings

    return bool(get_settings().chat_worker_enabled)


# --------------------------------------------------------------- dispatch

Dispatcher = Callable[[str, str, dict[str, Any]], Awaitable[None]]


async def _celery_dispatch(run_id: str, kind: str, spec: dict[str, Any]) -> None:
    from app.celery_app import celery

    def _send() -> None:
        celery.send_task("ichat.run", args=[run_id, kind, spec],
                         queue="chat", retry=False, ignore_result=True)

    await asyncio.wait_for(asyncio.to_thread(_send), timeout=5)


async def local_dispatch(run_id: str, kind: str, spec: dict[str, Any]) -> None:
    """Run in this process (tests / dev without a worker)."""
    asyncio.ensure_future(execute(run_id, kind, spec))


_dispatch: Dispatcher = _celery_dispatch


def set_dispatcher(fn: Dispatcher | None) -> None:
    global _dispatch
    _dispatch = fn or _celery_dispatch


# ------------------------------------------------------------- web side

def _error_frame(text: str) -> bytes:
    return ("data: " + json.dumps(
        {"nova": {"event": "error", "text": text}}) + "\n\n").encode()


async def submit(kind: str, spec: dict[str, Any], *,
                 conv_key: str | None = None) -> str:
    """Create a run and hand it to a worker. Raises ``WorkerUnavailable``."""
    run_id = uuid.uuid4().hex
    now = time.time()
    try:
        store = get_store()
        await store.create(run_id, {
            "status": "queued", "kind": kind, "created": now, "hb": now,
            "conv": conv_key or "", "model": "", "error": ""})
        if conv_key:
            await store.set_conv(conv_key, run_id)
        await _dispatch(run_id, kind, spec)
    except Exception as e:
        log.warning("could not hand run to a worker: %s", e)
        with contextlib.suppress(Exception):
            await _finish_meta(run_id, "error", error="worker unavailable")
        raise WorkerUnavailable(str(e)) from e
    return run_id


def _problem(meta: dict[str, str], now: float) -> str | None:
    """Why an unfinished run can no longer make progress (or None)."""
    if not meta:
        return "this run has expired"
    st = meta.get("status")
    if st == "queued" and now - float(meta.get("created") or now) > QUEUE_TIMEOUT_S:
        return "the AI worker did not pick this request up"
    if st == "running" and now - float(meta.get("hb") or now) > STALE_S:
        return "the AI worker stopped responding"
    return None


async def _finish_meta(run_id: str, status: str, *, error: str = "",
                       **extra: Any) -> None:
    store = get_store()
    await store.set_meta(run_id, status=status, error=error,
                         done_at=time.time(), **extra)
    await store.add(run_id, _END)
    await store.expire(run_id)


async def tail(run_id: str) -> AsyncIterator[bytes]:
    """Replay buffered SSE frames from the start, then follow live; ends
    with ``[DONE]``. Safe to call many times (page refresh re-attach)."""
    store = get_store()
    cursor = store.start_cursor
    while True:
        items, cursor = await store.read(run_id, cursor, BLOCK_MS)
        if not items:
            meta = await store.get_meta(run_id)
            why = _problem(meta, time.time()) \
                if meta.get("status") in (*ACTIVE, None) else None
            if why:
                await store.add(run_id, _error_frame(f"generation failed: {why}"))
                await _finish_meta(run_id, "error", error=why)
                continue
            yield _KEEPALIVE
            continue
        for frame in items:
            if frame == _END:
                yield _DONE
                return
            yield frame


async def collect(run_id: str, timeout: float = 300.0) -> list[bytes]:
    """Wait for a run to finish and return all its frames (non-streaming)."""
    out: list[bytes] = []

    async def _go() -> None:
        async for f in tail(run_id):
            if f not in (_KEEPALIVE, _DONE):
                out.append(f)

    try:
        await asyncio.wait_for(_go(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        await request_cancel_run(run_id)
        raise
    return out


async def get_running(conv_key: str) -> str | None:
    """Run id currently answering this conversation, if it is alive."""
    try:
        store = get_store()
        run_id = await store.get_conv(conv_key)
        if not run_id:
            return None
        meta = await store.get_meta(run_id)
        if meta.get("status") in ACTIVE and not _problem(meta, time.time()):
            return run_id
    except Exception:
        log.debug("run lookup failed", exc_info=True)
    return None


async def latest(conv_key: str) -> str | None:
    """Most recent run id for a conversation (finished runs replay too)."""
    try:
        return await get_store().get_conv(conv_key)
    except Exception:
        return None


async def status(conv_key: str) -> dict[str, Any] | None:
    """Same shape as ``chat_jobs.status``; None when no run is known."""
    try:
        store = get_store()
        run_id = await store.get_conv(conv_key)
        if not run_id:
            return None
        meta = await store.get_meta(run_id)
    except Exception:
        return None
    if not meta:
        return None
    now = time.time()
    st = meta.get("status", "")
    dead = st in ACTIVE and bool(_problem(meta, now))
    running = st in ACTIVE and not dead
    end = float(meta.get("done_at") or 0) or now
    out: dict[str, Any] = {
        "running": running,
        "done": not running,
        "model": meta.get("model", ""),
        "error": (meta.get("error") or None) if st != "done" else None,
        "elapsed_s": round(end - float(meta.get("created") or now), 1),
    }
    if dead and not out["error"]:
        out["error"] = _problem(meta, now)
    if st in ("done", "cancelled", "error") and meta.get("reply"):
        out["reply"] = meta["reply"]
    return out


async def request_cancel_run(run_id: str) -> None:
    await get_store().request_cancel(run_id)


async def cancel(conv_key: str) -> bool:
    run_id = await get_running(conv_key)
    if run_id is None:
        return False
    await request_cancel_run(run_id)
    return True


# ------------------------------------------------------------ worker side

Runner = Callable[[dict[str, Any]], AsyncIterator[bytes]]
_RUNNERS: dict[str, Runner] = {}


def register_runner(kind: str) -> Callable[[Runner], Runner]:
    def deco(fn: Runner) -> Runner:
        _RUNNERS[kind] = fn
        return fn
    return deco


def _load_runners() -> None:
    import app.services.chat_runner  # noqa: F401  (registers its kinds)


async def execute(run_id: str, kind: str, spec: dict[str, Any]) -> None:
    """Run one generation to completion, publishing frames to the store."""
    from app.services import chat_jobs

    store = get_store()
    _load_runners()
    runner = _RUNNERS.get(kind)
    if runner is None:
        await store.add(run_id, _error_frame(f"unknown run kind '{kind}'"))
        await _finish_meta(run_id, "error", error=f"unknown run kind '{kind}'")
        return
    now = time.time()
    await store.set_meta(run_id, status="running", started=now, hb=now)
    acc = SimpleNamespace(reply="", model="")

    async def pump() -> None:
        async for frame in runner(spec):
            chat_jobs._accumulate(acc, frame)
            await store.add(run_id, frame)

    task = asyncio.ensure_future(pump())

    async def watch() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            while not task.done():
                await asyncio.sleep(HEARTBEAT_S)
                with contextlib.suppress(Exception):
                    await store.set_meta(run_id, hb=time.time())
                    if await store.is_cancelled(run_id):
                        task.cancel()
                        return

    watcher = asyncio.ensure_future(watch())
    try:
        await asyncio.wait({task}, timeout=RUN_MAX_S)
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            status, error = "error", f"timed out after {int(RUN_MAX_S)}s"
        elif task.cancelled():
            status, error = "cancelled", "cancelled"
        elif task.exception() is not None:
            exc = task.exception()
            log.error("run %s (%s) failed: %r", run_id, kind, exc)
            status, error = "error", str(exc)[:300]
        else:
            status, error = "done", ""
    finally:
        watcher.cancel()
        if not task.done():
            task.cancel()
    if error and status != "cancelled":
        await store.add(run_id, _error_frame(f"generation failed: {error}"))
    # Persist BEFORE the end marker: "done" means the reply is stored.
    if acc.reply and spec.get("persist") and spec.get("conv_id"):
        await chat_jobs._persist_reply(
            str(spec["conv_id"]), acc.reply, acc.model)
    await _finish_meta(run_id, status, error=error, model=acc.model,
                       reply=acc.reply[:MAX_REPLY])
