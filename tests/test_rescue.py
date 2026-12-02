"""Guaranteed-answer fallback: paid first, then free, then cooldown reset."""

import asyncio
from types import SimpleNamespace

from app.services.reliable import _plain_messages, answer_or_last_resort, rescue_answer


class FakeGateway:
    def __init__(self, answers: dict[str, list]):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.calls: list[str] = []
        self.released = 0

    async def chat(self, session, payload, on_event=None):
        model = payload["model"]
        self.calls.append(model)
        assert "tools" not in payload
        queue = self.answers.get(model) or [RuntimeError("exhausted")]
        out = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(out, Exception):
            raise out
        return ({"choices": [{"message": {"content": out}}]}, None, None, model)

    async def _release_cooldowns(self, session):
        self.released += 1


class FakeSession:
    async def rollback(self):
        pass


MSGS = [
    {"role": "system", "content": "be helpful"},
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": None,
     "tool_calls": [{"id": "1", "function": {"name": "x"}}]},
    {"role": "tool", "content": "result"},
    {"role": "user", "content": "what is 2+2?"},
]


def run(coro):
    return asyncio.run(coro)


def test_plain_messages_strip_tools():
    plain = _plain_messages(MSGS)
    assert [m["role"] for m in plain] == ["system", "user", "user"]
    assert plain[-1]["content"] == "what is 2+2?"


def test_paid_answer_wins():
    gw = FakeGateway({"auto:paid": ["4 (paid)"], "auto": ["4 (free)"]})
    text = run(rescue_answer(gw, MSGS, session=FakeSession()))
    assert text == "4 (paid)"
    assert gw.calls == ["auto:paid"]


def test_falls_back_to_free_when_paid_fails():
    gw = FakeGateway({"auto:paid": [RuntimeError("no paid route")],
                      "auto": ["4 (free)"]})
    assert run(rescue_answer(gw, MSGS, session=FakeSession())) == "4 (free)"
    assert gw.calls == ["auto:paid", "auto"]


def test_retries_after_releasing_cooldowns():
    gw = FakeGateway({"auto:paid": [RuntimeError("x")],
                      "auto": [RuntimeError("all cooling"), "4"]})
    assert run(rescue_answer(gw, MSGS, session=FakeSession())) == "4"
    assert gw.released == 1
    assert gw.calls == ["auto:paid", "auto", "auto"]


def test_last_resort_only_when_everything_fails():
    gw = FakeGateway({})
    answer, rescued = run(answer_or_last_resort(
        gw, MSGS, "what is 2+2?", session=FakeSession(), failures=["boom"]))
    assert not rescued
    assert "wasn't able" in answer


def test_paid_tier_detection(monkeypatch):
    from app.gateway import Gateway

    gw = Gateway.__new__(Gateway)
    gw.settings = SimpleNamespace(paid_providers="")
    prov = lambda name, **pricing: SimpleNamespace(name=name, pricing=pricing)  # noqa: E731
    assert gw.is_paid(prov("deepseek", input_per_mtok=0.27))
    assert gw.is_paid(prov("openrouter", tier="paid"))
    assert not gw.is_paid(prov("groq", input_per_mtok=0.0))
    gw.settings = SimpleNamespace(paid_providers="groq, mistral")
    assert gw.is_paid(prov("groq")) and not gw.is_paid(prov("deepseek", input_per_mtok=1))


def test_empty_completion_detection():
    from app.gateway import _is_empty_completion

    assert _is_empty_completion({"choices": [{"message": {"content": ""}}]})
    assert _is_empty_completion(
        {"choices": [{"message": {"content": None, "reasoning": "..."}}]})
    assert not _is_empty_completion({"choices": [{"message": {"content": "Hi"}}]})
    assert not _is_empty_completion(
        {"choices": [{"message": {"content": None, "tool_calls": [{"id": "1"}]}}]})
