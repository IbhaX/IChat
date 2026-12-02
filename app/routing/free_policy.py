"""Free-model policy for the ``auto*`` aliases.

Two different guarantees:

* ``auto:free`` is **strict**: it only ever resolves to free models - no
  paid provider (DeepSeek's own API, anything in ``NOVA_PAID_PROVIDERS`` or
  with a non-zero price in providers.yaml) and no paid model on a free-tier
  aggregator.
* The other aliases (``auto``, ``auto:coding``, ``auto:fast``) keep the
  gateway's paid-first routing, but never wander into paid *models* on a
  provider that is configured as free: OpenRouter's catalog lists ~450
  models and only ``openrouter/free`` and the ``:free`` variants cost
  nothing, so a free-tier key would burn the fallback chain on paid models
  that reject it (HTTP 401). A provider listed in ``NOVA_PAID_PROVIDERS``
  may use its whole catalog.

Pinned (explicit ``provider/model``) requests are never filtered - choosing
a model by hand is the user's call. ``AUTO_FREE_ONLY=true`` makes the plain
aliases strict too.
"""

from __future__ import annotations

import os
from typing import Any

FREE_ALIAS = "auto:free"
OPENROUTER_META = "openrouter/free"


def auto_free_only() -> bool:
    return os.environ.get("AUTO_FREE_ONLY", "false").strip().lower() \
        in ("1", "true", "yes", "on")


def enforce_for(requested: str) -> bool:
    """Whether a requested alias is restricted to free models."""
    return requested == FREE_ALIAS or auto_free_only()


def _price(d: Any, key: str) -> float:
    try:
        return float((d or {}).get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def _configured_paid() -> set[str]:
    from app.config import get_settings

    return {n.strip() for n in
            (get_settings().paid_providers or "").split(",") if n.strip()}


def provider_is_paid(provider: Any) -> bool:
    """Same rule as ``Gateway.is_paid``: ``NOVA_PAID_PROVIDERS`` when set,
    else ``pricing.tier`` / a non-zero per-token price."""
    configured = _configured_paid()
    if configured:
        return getattr(provider, "name", "") in configured
    pr = getattr(provider, "pricing", None) or {}
    tier = str(pr.get("tier") or "").lower()
    if tier in ("paid", "free"):
        return tier == "paid"
    return _price(pr, "input_per_mtok") > 0 or _price(pr, "output_per_mtok") > 0


def provider_is_free(provider: Any) -> bool:
    """Provider-level price check from its ``pricing`` block. A provider
    with no pricing info (custom / local) is treated as free."""
    pr = getattr(provider, "pricing", None) or {}
    if str(pr.get("tier") or "").lower() == "paid":
        return False
    return _price(pr, "input_per_mtok") <= 0 and _price(pr, "output_per_mtok") <= 0


def _is_openrouter(provider: Any) -> bool:
    return getattr(provider, "name", "") == "openrouter" or \
        "openrouter.ai" in str(getattr(provider, "base_url", "") or "")


def _override_is_paid(provider: Any, model: str) -> bool:
    pr = getattr(provider, "pricing", None) or {}
    ov = (pr.get("model_overrides") or {}).get(model)
    return bool(ov) and (_price(ov, "input_per_mtok") > 0
                         or _price(ov, "output_per_mtok") > 0)


def model_is_free(provider: Any, model: str) -> bool:
    if not provider_is_free(provider) or _override_is_paid(provider, model):
        return False
    if _is_openrouter(provider):
        return model == OPENROUTER_META or model.endswith(":free")
    return True


def _openrouter_free(provider: Any, models: list[str]) -> list[str]:
    out = [m for m in models if model_is_free(provider, m)]
    return [OPENROUTER_META] + [m for m in out if m != OPENROUTER_META]


def free_models(provider: Any, models: list[str]) -> list[str]:
    """Strict (``auto:free``) subset of a provider's models, catalog order.
    OpenRouter always leads with its free meta-router (it picks a live free
    model, even for an account that otherwise pays)."""
    if not provider_is_free(provider):
        return []
    if _is_openrouter(provider):
        return _openrouter_free(provider, models)
    if provider_is_paid(provider):       # e.g. listed in NOVA_PAID_PROVIDERS
        return []
    return [m for m in models if model_is_free(provider, m)]


def usable_models(provider: Any, models: list[str]) -> list[str]:
    """Plain ``auto*`` aliases: keep paid-first routing, but a provider that
    is not configured as paid never gets its paid models tried."""
    if provider_is_paid(provider):
        return models
    if _is_openrouter(provider):
        return _openrouter_free(provider, models)
    return [m for m in models if not _override_is_paid(provider, m)]
