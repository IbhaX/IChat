"""AI generations run in the worker; the web process only tails frames."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.services import chat_runner, worker_runs
from app.services.worker_runs import MemoryStore


def _sse(obj: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(obj)}\n\n".encode()


def _delta(text: str) -> bytes:
    return _sse({"choices": [{"delta": {"content": text}}]})


@pytest.fixture(autouse=True)
def _store(monkeypatch):
    store = MemoryStore()
    worker_runs.set_store(store)
    worker_runs.set_dispatcher(worker_runs.local_dispatch)
    monkeypatch.setattr(worker_runs, "HEARTBEAT_S", 0.05)
    monkeypatch.setattr(worker_runs, "BLOCK_MS", 50)
    yield store
    worker_runs.set_store(None)
    worker_runs.set_dispatcher(None)
    worker_runs._RUNNERS.pop("t-echo", None)
    worker_runs._RUNNERS.pop("t-slow", None)
    worker_runs._RUNNERS.pop("t-boom", None)


async def _drain(run_id: str) -> list[bytes]:
    return [f async for f in worker_runs.tail(run_id)
            if f != worker_runs._KEEPALIVE]


async def test_frames_are_replayed_and_stream_ends_with_done():
    @worker_runs.register_runner("t-echo")
    async def echo(spec) -> AsyncIterator[bytes]:
        for w in spec["words"]:
            yield _delta(w)

    rid = await worker_runs.submit("t-echo", {"words": ["Hello ", "world"]})
    out = await _drain(rid)
    assert out[:2] == [_delta("Hello "), _delta("world")]
    assert out[-1] == worker_runs._DONE
    # A page refresh re-attaches and replays from the first frame.
    assert await _drain(rid) == out
    meta = await worker_runs.get_store().get_meta(rid)
    assert meta["status"] == "done" and meta["reply"] == "Hello world"


async def test_reply_is_persisted_before_run_is_marked_done(monkeypatch):
    persisted: list[tuple] = []

    async def fake_persist(conv_id, text, model):
        persisted.append((conv_id, text, await worker_runs.get_store().get_meta(rid)))

    monkeypatch.setattr("app.services.chat_jobs._persist_reply", fake_persist)

    @worker_runs.register_runner("t-echo")
    async def echo(spec) -> AsyncIterator[bytes]:
        yield _delta("saved")

    rid = await worker_runs.submit(
        "t-echo", {"persist": True, "conv_id": "c1"}, conv_key="c1")
    await _drain(rid)
    assert persisted and persisted[0][:2] == ("c1", "saved")
    assert persisted[0][2]["status"] == "running"   # not yet "done"
    st = await worker_runs.status("c1")
    assert st["done"] and st["reply"] == "saved" and not st["running"]


async def test_runner_exception_becomes_error_frame():
    @worker_runs.register_runner("t-boom")
    async def boom(spec) -> AsyncIterator[bytes]:
        yield _delta("partial")
        raise RuntimeError("provider exploded")

    rid = await worker_runs.submit("t-boom", {}, conv_key="cb")
    out = await _drain(rid)
    assert any(b"provider exploded" in f for f in out)
    assert out[-1] == worker_runs._DONE
    st = await worker_runs.status("cb")
    assert st["done"] and "provider exploded" in st["error"]
    assert st["reply"] == "partial"


async def test_cancel_stops_the_run_and_keeps_partial_reply():
    @worker_runs.register_runner("t-slow")
    async def slow(spec) -> AsyncIterator[bytes]:
        yield _delta("so far")
        await asyncio.sleep(30)
        yield _delta("never")

    rid = await worker_runs.submit("t-slow", {}, conv_key="cs")
    await asyncio.sleep(0.1)
    assert await worker_runs.get_running("cs") == rid
    assert await worker_runs.cancel("cs") is True
    out = await asyncio.wait_for(_drain(rid), timeout=5)
    assert b"never" not in b"".join(out)
    meta = await worker_runs.get_store().get_meta(rid)
    assert meta["status"] == "cancelled" and meta["reply"] == "so far"
    assert await worker_runs.get_running("cs") is None


async def test_unclaimed_run_times_out_instead_of_hanging(monkeypatch):
    async def nobody(run_id, kind, spec):
        return None

    worker_runs.set_dispatcher(nobody)
    monkeypatch.setattr(worker_runs, "QUEUE_TIMEOUT_S", 0.05)
    rid = await worker_runs.submit("t-echo", {})
    await asyncio.sleep(0.1)
    out = await asyncio.wait_for(_drain(rid), timeout=5)
    assert any(b"did not pick this request up" in f for f in out)
    assert out[-1] == worker_runs._DONE


async def test_dead_worker_is_detected_by_stale_heartbeat(monkeypatch):
    store = worker_runs.get_store()
    await store.create("dead", {"status": "running", "created": time.time() - 99,
                                "hb": time.time() - 99, "conv": "", "model": ""})
    monkeypatch.setattr(worker_runs, "STALE_S", 1.0)
    out = await asyncio.wait_for(_drain("dead"), timeout=5)
    assert any(b"stopped responding" in f for f in out)
    assert (await store.get_meta("dead"))["status"] == "error"


async def test_dispatch_failure_raises_worker_unavailable():
    async def broken(run_id, kind, spec):
        raise ConnectionError("redis down")

    worker_runs.set_dispatcher(broken)
    with pytest.raises(worker_runs.WorkerUnavailable):
        await worker_runs.submit("t-echo", {}, conv_key="x")
    assert await worker_runs.get_running("x") is None


async def test_unknown_kind_is_an_error_not_a_hang():
    rid = await worker_runs.submit("nope", {})
    out = await asyncio.wait_for(_drain(rid), timeout=5)
    assert any(b"unknown run kind" in f for f in out)


# ------------------------------------------------------------ the route

@pytest.fixture
def worker_route(monkeypatch):
    """Chat route with the worker path on (local dispatcher + fake provider)."""
    from app.config import get_settings
    from app.gateway import Gateway

    monkeypatch.setattr(get_settings(), "chat_worker_enabled", True)
    seen: dict[str, Any] = {"threads": []}

    async def chat_stream(self, session, payload, *a, **k):
        seen["payload"] = payload

        async def gen():
            yield _delta("hello from worker")
            yield b"data: [DONE]\n\n"
        return (gen(), SimpleNamespace(name="fakeprov", id=0),
                SimpleNamespace(label="k1", id=0), "fake-model")

    async def chat(self, session, payload, *a, **k):
        seen["json_payload"] = payload
        return ({"choices": [{"message": {"role": "assistant", "content": "json ok"}}],
                 "usage": {"prompt_tokens": 1, "completion_tokens": 2}},
                SimpleNamespace(name="fakeprov"), SimpleNamespace(label="k1"),
                "fake-model")

    monkeypatch.setattr(Gateway, "chat_stream", chat_stream)
    monkeypatch.setattr(Gateway, "chat", chat)
    monkeypatch.setattr("app.services.astra_memory.ensure_collections", lambda: None)
    monkeypatch.setattr("app.services.astra_memory.store_short", lambda *a, **k: None)

    async def no_memory(*_a, **_k):
        return ""

    monkeypatch.setattr("app.services.agents.get_memory_text", no_memory)
    chat_runner.set_gateway(Gateway())
    yield seen
    chat_runner.set_gateway(None)


def _text(frames: str) -> str:
    out = ""
    for line in frames.splitlines():
        if line.startswith('data: {"choices"'):
            for ch in json.loads(line[5:])["choices"]:
                out += (ch.get("delta") or {}).get("content") or ""
    return out


def test_stream_runs_in_worker_and_reply_is_available_after(worker_route):
    from app.main import app

    body = {"model": "auto", "stream": True, "nova_structured": False,
            "conversation_id": "w-1",
            "messages": [{"role": "user", "content": "hi"}]}
    with TestClient(app) as c:
        r = c.post("/v1/chat/completions", json=body)
        assert r.status_code == 200
        assert _text(r.text) == "hello from worker"
        assert r.text.rstrip().endswith("data: [DONE]")
        # Refresh: the finished generation replays and its status is readable.
        again = c.get("/v1/conversations/w-1/live/stream")
        assert _text(again.text) == "hello from worker"
        live = c.get("/v1/conversations/w-1/live").json()
        assert live["done"] and not live["running"]
        assert live["reply"] == "hello from worker"
    # conversation_id is consumed by the runner, never forwarded upstream
    assert "conversation_id" not in worker_route["payload"]


def test_non_stream_completion_runs_in_worker(worker_route):
    from app.main import app

    body = {"model": "auto", "nova_structured": False,
            "messages": [{"role": "user", "content": "hi"}]}
    with TestClient(app) as c:
        r = c.post("/v1/chat/completions", json=body)
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "json ok"
    assert r.headers["X-Gateway-Provider"] == "fakeprov"
    assert r.headers["X-Gateway-Model"] == "fake-model"


def test_falls_back_in_process_when_worker_unreachable(worker_route):
    from app.main import app

    async def broken(run_id, kind, spec):
        raise ConnectionError("broker down")

    worker_runs.set_dispatcher(broken)
    body = {"model": "auto", "stream": True, "nova_structured": False,
            "conversation_id": "w-2",
            "messages": [{"role": "user", "content": "hi"}]}
    with TestClient(app) as c:
        r = c.post("/v1/chat/completions", json=body)
    assert r.status_code == 200
    assert _text(r.text) == "hello from worker"


def test_redis_read_timeout_does_not_abort_tail():
    """A client-side read timeout racing the blocking XREAD means 'no new
    frames yet' - it must not kill the browser's stream."""
    import asyncio as _asyncio

    import pytest

    pytest.importorskip("redis")
    from redis.exceptions import TimeoutError as RedisTimeout

    from app.services.worker_runs import RedisStore

    class Boom:
        async def xread(self, *a, **k):
            raise RedisTimeout("Timeout reading from socket")

    store = RedisStore("redis://127.0.0.1:6379/15")
    store._r = lambda: Boom()  # type: ignore[method-assign]
    items, cursor = _asyncio.run(store.read("r1", "5-0", 5000))
    assert items == [] and cursor == "5-0"
