from __future__ import annotations

from datetime import UTC

import httpx
import pytest
import respx

from app.gateway import Gateway, GatewayExhausted
from app.models import Provider
from tests.conftest import make_key


async def _provider(session, name: str, url: str, models: list[str]) -> Provider:
    p = Provider(name=name, base_url=url, default_models=models, limits={})
    session.add(p)
    await session.commit()
    return p


def _ok_payload(model: str) -> dict:
    return {
        "id": "chatcmpl-1", "object": "chat.completion", "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }


async def test_429_rotates_to_next_key(session):
    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    k1 = await make_key(session, p, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p, "sk-bbb-2222", label="b")
    calls = {"n": 0}

    def side(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(200, json=_ok_payload("m1"))

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(side_effect=side)
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert result["model"] == "m1"
    assert key.id == k2.id
    await session.refresh(k1)
    assert k1.consecutive_failures == 1
    assert k1.cooldown_until is not None


async def test_provider_failover_when_keys_exhausted(session):
    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    p2 = await _provider(session, "p2", "https://p2.example/v1", ["m1"])
    await make_key(session, p1, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p2, "sk-bbb-2222", label="b")

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={"error": "limit"})
        )
        respx.post("https://p2.example/v1/chat/completions").mock(
            return_value=httpx.Response(200, json=_ok_payload("m1"))
        )
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "m1", "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert provider.name == "p2"
    assert key.id == k2.id


async def test_all_exhausted_raises(session):
    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    await make_key(session, p, "sk-aaa-1111")

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(500, json={"error": "boom"})
        )
        gw = Gateway()
        with pytest.raises(GatewayExhausted):
            await gw.chat(
                session, {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}]}
            )
        await gw.close()


async def test_stream_passthrough(session):
    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    k = await make_key(session, p, "sk-aaa-1111", label="a")
    chunks = [
        b'data: {"choices":[{"delta":{"content":"he"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n',
        b"data: [DONE]\n\n",
    ]

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(
                200, content=b"".join(chunks),
                headers={"content-type": "text/event-stream"},
            )
        )
        gw = Gateway()
        stream, provider, key, model = await gw.chat_stream(
            session, {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}],
                      "stream": True}
        )
        body = b"".join([c async for c in stream])
        await gw.close()

    assert b'"content":"he"' in body and b'"content":"llo"' in body
    assert provider.name == "p1"
    await session.refresh(k)
    assert k.daily_request_count == 1


async def test_stream_retries_before_first_token(session):
    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    await make_key(session, p, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p, "sk-bbb-2222", label="b")
    calls = {"n": 0}

    def side(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200, content=b"data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(side_effect=side)
        gw = Gateway()
        stream, provider, key, model = await gw.chat_stream(
            session, {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}],
                      "stream": True}
        )
        body = b"".join([c async for c in stream])
        await gw.close()

    assert key.id == k2.id
    assert b"[DONE]" in body


async def test_auto_failover_to_next_provider(session, monkeypatch):
    """auto must try every provider in the chain, not just the first."""
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    p2 = await _provider(session, "p2", "https://p2.example/v1", ["m1"])
    await make_key(session, p1, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p2, "sk-bbb-2222", label="b")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1", "p2"]})

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={"error": "limit"})
        )
        respx.post("https://p2.example/v1/chat/completions").mock(
            return_value=httpx.Response(200, json=_ok_payload("m1"))
        )
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "auto",
                      "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert provider.name == "p2"
    assert key.id == k2.id


async def test_auto_stream_timeout_fails_over_to_next_provider(session, monkeypatch):
    """A silent first stream must not prevent a later provider from answering."""
    import asyncio

    import app.gateway as gateway_module
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    p2 = await _provider(session, "p2", "https://p2.example/v1", ["m1"])
    p1.limits = {"request_timeout_s": 0.01}
    p2.limits = {"request_timeout_s": 1}
    await make_key(session, p1, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p2, "sk-bbb-2222", label="b")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1", "p2"]})
    calls = {"p1": 0, "p2": 0}

    class StubAdapter:
        def __init__(self, name):
            self.name = name

        async def _silent_stream(self):
            await asyncio.sleep(1)
            yield b"data: [DONE]\n\n"

        async def _answer_stream(self):
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        def chat_stream(self, client, api_key, payload):
            calls[self.name] += 1
            return (self._silent_stream() if self.name == "p1"
                    else self._answer_stream())

    monkeypatch.setattr(
        gateway_module, "build_adapter",
        lambda provider: StubAdapter(provider.name),
    )

    gw = Gateway()
    try:
        stream, provider, key, model = await gw.chat_stream(
            session, {"model": "auto",
                      "messages": [{"role": "user", "content": "hi"}],
                      "stream": True}
        )
        body = b"".join([chunk async for chunk in stream])
    finally:
        await gw.close()

    assert calls == {"p1": 1, "p2": 1}
    assert provider.name == "p2"
    assert key.id == k2.id
    assert model == "m1"
    assert b'"content":"ok"' in body


async def test_auto_has_no_global_attempt_cutoff():
    gw = Gateway()
    try:
        plan = [(None, ["m1", "m2", "m3"]) for _ in range(13)]
        assert gw._attempt_budget("auto", plan) is None
    finally:
        await gw.close()


async def test_undecryptable_key_skipped_without_cooldown(session):
    from app.gateway import KeyUndecryptable
    p = await _provider(session, "pbad", "https://pbad.example/v1", ["m1"])
    k = await make_key(session, p, "sk-bad-0000", label="bad")
    k.encrypted_key = "gAAAAAB" + "x" * 100  # undecryptable under test key
    await session.commit()

    gw = Gateway()
    with pytest.raises(KeyUndecryptable):
        gw._decrypt_key(k)
    assert k.id in gw._undecryptable
    # Second call fails fast from the in-memory cache.
    with pytest.raises(KeyUndecryptable):
        gw._decrypt_key(k)
    await gw.close()



async def test_sequential_failover_stops_after_first_success(session, monkeypatch):
    """Try providers in order and stop immediately after the first success."""
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    p2 = await _provider(session, "p2", "https://p2.example/v1", ["m1"])
    p3 = await _provider(session, "p3", "https://p3.example/v1", ["m1"])
    await make_key(session, p1, "sk-aaa-1111", label="a")
    k2 = await make_key(session, p2, "sk-bbb-2222", label="b")
    await make_key(session, p3, "sk-ccc-3333", label="c")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1", "p2", "p3"]})

    with respx.mock:
        first = respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={"error": "rate limited"})
        )
        second = respx.post("https://p2.example/v1/chat/completions").mock(
            return_value=httpx.Response(200, json=_ok_payload("m1"))
        )
        third = respx.post("https://p3.example/v1/chat/completions").mock(
            return_value=httpx.Response(200, json=_ok_payload("m1"))
        )
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert provider.name == "p2"
    assert key.id == k2.id
    assert first.call_count == 1
    assert second.call_count == 1
    assert third.call_count == 0


async def test_model_fault_tries_next_model_without_cooling(session, monkeypatch):
    """A model-level rejection (unsupported tools, oversized request, dead
    model) retries the provider's next model and must NOT cool the key."""
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1",
                         ["m-small", "m-big"])
    k1 = await make_key(session, p1, "sk-aaa-1111", label="a")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1"]})
    calls: list[str] = []

    def side(request: httpx.Request) -> httpx.Response:
        import json as _json
        model = _json.loads(request.content)["model"]
        calls.append(model)
        if model == "m-small":
            return httpx.Response(
                400, json={"error": {"message":
                       "model m-small does not support tools"}})
        return httpx.Response(200, json=_ok_payload("m-big"))

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(side_effect=side)
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "auto",
                      "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert calls == ["m-small", "m-big"]
    assert model == "m-big"
    assert key.id == k1.id
    await session.refresh(k1)
    assert k1.consecutive_failures == 0
    assert k1.cooldown_until is None


async def test_auto_does_not_implicitly_fall_back_to_local_ollama(session, monkeypatch):
    """Auto stays hosted-only even if a local Ollama key is available."""
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    await make_key(session, p1, "sk-aaa-1111", label="a")
    oll = await _provider(session, "ollama", "http://localhost:11434/v1",
                          ["llama3.2:1b"])
    await make_key(session, oll, "sk-local", label="local")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1"]})  # ollama not in chain

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={"error": "rate limited"})
        )
        local = respx.post("http://localhost:11434/v1/chat/completions").mock(
            return_value=httpx.Response(200, json=_ok_payload("llama3.2:1b")))
        gw = Gateway()
        try:
            with pytest.raises(GatewayExhausted):
                await gw.chat(
                    session, {"model": "auto",
                              "messages": [{"role": "user", "content": "hi"}]})
        finally:
            await gw.close()

    assert local.call_count == 0


async def test_auto_budget_scales_with_plan(session, monkeypatch):
    """auto must try every servable provider, not stop at the global cap."""
    import app.routing.fallback as fb

    names = [f"p{i}" for i in range(5)]
    chain = list(names)
    for n in names:
        p = await _provider(session, n, f"https://{n}.example/v1", ["m1"])
        await make_key(session, p, f"sk-{n}-1", label=n)
    # Last provider succeeds; the first four fail.
    ok = names[-1]
    monkeypatch.setattr(fb, "load_fallback_chains", lambda: {"auto": chain})

    def side(request: httpx.Request) -> httpx.Response:
        if ok in str(request.url):
            return httpx.Response(200, json=_ok_payload("m1"))
        return httpx.Response(429, json={"error": "rate limited"})

    with respx.mock:
        route = respx.post(url__regex=r"https://p\d\.example/v1/chat/completions")\
            .mock(side_effect=side)
        gw = Gateway()
        result, provider, key, model = await gw.chat(
            session, {"model": "auto",
                      "messages": [{"role": "user", "content": "hi"}]}
        )
        await gw.close()

    assert provider.name == ok
    assert route.call_count == 5


async def test_no_second_sweep_after_all_providers_fail(session, monkeypatch):
    """A failed routing pass must not repeat providers in a hidden second sweep."""
    import app.routing.fallback as fb

    p1 = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    p2 = await _provider(session, "p2", "https://p2.example/v1", ["m1"])
    await make_key(session, p1, "sk-aaa-1111", label="a")
    await make_key(session, p2, "sk-bbb-2222", label="b")
    monkeypatch.setattr(fb, "load_fallback_chains",
                        lambda: {"auto": ["p1", "p2"]})

    with respx.mock:
        first = respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(500, json={"error": "server error"})
        )
        second = respx.post("https://p2.example/v1/chat/completions").mock(
            return_value=httpx.Response(500, json={"error": "server error"})
        )
        gw = Gateway()
        with pytest.raises(GatewayExhausted):
            await gw.chat(
                session, {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
            )
        await gw.close()

    assert first.call_count == 1
    assert second.call_count == 1


def test_scrub_body_strips_nulls():
    """Ollama (and other strict parsers) 400 on explicit null params."""
    from app.gateway import _scrub_body
    body = {"model": "m", "temperature": None, "top_p": None, "stop": None,
            "max_tokens": 8,
            "messages": [
                {"role": "assistant", "content": None, "tool_calls": [{"id": "t"}]},
                {"role": "user", "content": "hi"},
            ]}
    out = _scrub_body(body)
    assert "temperature" not in out and "top_p" not in out and "stop" not in out
    assert out["max_tokens"] == 8
    assert out["messages"][0]["content"] == ""
    assert out["messages"][0]["tool_calls"] == [{"id": "t"}]
    assert out["messages"][1] == {"role": "user", "content": "hi"}
    # Original untouched
    assert body["temperature"] is None


async def test_400_request_fault_does_not_cool_key(session):
    """A 400 rejects the request, not the key - the key must stay usable."""
    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    k = await make_key(session, p, "sk-aaa-1111", label="a")

    with respx.mock:
        respx.post("https://p1.example/v1/chat/completions").mock(
            return_value=httpx.Response(
                400, json={"error": "invalid value at 'temperature'"})
        )
        gw = Gateway()
        with pytest.raises(GatewayExhausted):
            await gw.chat(
                session,
                {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}]},
            )
        await gw.close()

    await session.refresh(k)
    assert k.cooldown_until is None


async def test_no_route_reports_cooldowns(session):
    """When every enabled key is cooling, the error must say so - not claim
    no keys exist."""
    from datetime import datetime, timedelta


    p = await _provider(session, "p1", "https://p1.example/v1", ["m1"])
    k = await make_key(session, p, "sk-aaa-1111", label="a")
    k.cooldown_until = datetime.now(UTC) + timedelta(minutes=30)
    await session.commit()

    gw = Gateway()
    with pytest.raises(GatewayExhausted) as exc:
        await gw.chat(
            session,
            {"model": "p1/m1", "messages": [{"role": "user", "content": "hi"}]},
        )
    await gw.close()
    assert "cooldown" in str(exc.value).lower()


def test_model_quality_orders_by_capability():
    """Bigger instruct models rank above tiny/reasoning-tuned ones."""
    from app.gateway import Gateway
    q = Gateway._model_quality
    assert q("llama-3.3-70b-versatile") > q("llama3.2:1b")
    assert q("llama3.2:1b") > q("deepseek-r1:1.5b")  # reasoning penalized
    assert q("command-r7b-12-2024") > 0  # NOT a reasoning model (r7b != r1)
    assert q("mistral-large-latest") == 0.0  # unknown size -> neutral


def test_order_models_prefers_capable_alternates():
    """Curated defaults stay first; discovered models rank by quality."""
    import types

    from app.gateway import Gateway
    gw = Gateway.__new__(Gateway)
    p = types.SimpleNamespace(default_models=["tiny:1b"])
    out = gw._order_models(
        p, ["tiny:1b", "deepseek-r1:1.5b", "llama3.2:1b", "llama-3.3-70b"])
    assert out[0] == "tiny:1b"  # curated default keeps its slot
    assert out.index("llama-3.3-70b") < out.index("llama3.2:1b")
    assert "deepseek-r1:1.5b" not in out  # weakest is capped out entirely
