"""auto:free is strict; plain auto keeps paid-first but skips paid models on
free-tier providers (OpenRouter's mixed catalog)."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from app.routing import free_policy as fp
from app.routing.fallback import resolve_candidates


def _p(name, pricing=None, base_url="https://x/v1"):
    return NS(name=name, pricing=pricing, base_url=base_url)


FREE = {"input_per_mtok": 0.0, "output_per_mtok": 0.0}
PAID = {"input_per_mtok": 0.27, "output_per_mtok": 1.1}

AVAIL = {
    "groq": (_p("groq", FREE), ["llama-3.3-70b"]),
    "openrouter": (_p("openrouter", FREE, "https://openrouter.ai/api/v1"),
                   ["z-ai/glm-5.4", "foo/bar:free", "openai/gpt-5"]),
    "deepseek": (_p("deepseek", PAID), ["deepseek-v4-pro"]),
    "local": (_p("local", None), ["tiny"]),
}
CHAIN = ["groq", "openrouter", "deepseek", "local"]


@pytest.fixture(autouse=True)
def _chain(monkeypatch):
    monkeypatch.setattr("app.routing.fallback.load_fallback_chains",
                        lambda: {"auto": CHAIN})
    monkeypatch.delenv("AUTO_FREE_ONLY", raising=False)


async def _models(alias):
    return [m for _p_, m in await resolve_candidates(None, alias, AVAIL)]


def test_openrouter_only_free_variants():
    got = fp.free_models(AVAIL["openrouter"][0], AVAIL["openrouter"][1])
    assert got == ["openrouter/free", "foo/bar:free"]


def test_paid_provider_has_no_free_models():
    assert fp.free_models(*AVAIL["deepseek"]) == []


def test_model_override_marks_paid():
    p = _p("x", {**FREE, "model_overrides": {"big": PAID}})
    assert fp.model_is_free(p, "small") and not fp.model_is_free(p, "big")


async def test_auto_free_is_strict():
    assert await _models("auto:free") == [
        "llama-3.3-70b", "openrouter/free", "foo/bar:free", "tiny"]


async def test_plain_auto_keeps_paid_providers_but_not_paid_openrouter_models():
    got = await _models("auto")
    assert "deepseek-v4-pro" in got                       # paid-first routing intact
    assert "z-ai/glm-5.4" not in got and "openai/gpt-5" not in got
    assert got == ["llama-3.3-70b", "openrouter/free", "foo/bar:free",
                   "deepseek-v4-pro", "tiny"]
    for alias in ("auto:coding", "auto:fast"):
        assert await _models(alias) == got


async def test_openrouter_configured_as_paid_may_use_its_whole_catalog(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "paid_providers", "openrouter")
    assert "openai/gpt-5" in await _models("auto")
    # ...but auto:free still only takes its free models, and nothing paid.
    assert await _models("auto:free") == [
        "llama-3.3-70b", "openrouter/free", "foo/bar:free", "tiny"]


async def test_free_only_env_makes_plain_aliases_strict(monkeypatch):
    monkeypatch.setenv("AUTO_FREE_ONLY", "true")
    assert "deepseek-v4-pro" not in await _models("auto")


async def test_pinned_model_is_never_filtered():
    got = await resolve_candidates(None, "deepseek/deepseek-v4-pro", AVAIL)
    assert [m for _p_, m in got] == ["deepseek-v4-pro"]
    got = await resolve_candidates(None, "openrouter/openai/gpt-5", AVAIL)
    assert [m for _p_, m in got] == ["openai/gpt-5"]
