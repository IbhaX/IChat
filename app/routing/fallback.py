"""Ordered provider/model fallback resolution."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Provider
from app.providers.registry import load_fallback_chains
from app.routing import free_policy


async def resolve_candidates(
    session: AsyncSession,
    requested: str,
    available: dict[str, tuple[Provider, list[str]]],
) -> list[tuple[Provider, str]]:
    """Return ordered (provider, model) candidates.

    `available` maps provider name -> (Provider, known model ids).

    ``auto:free`` only ever resolves to free models; the other ``auto*``
    aliases keep paid-first routing but skip paid models on free-tier
    providers (see ``app.routing.free_policy``).
    """
    if requested.startswith("auto"):
        chains = load_fallback_chains()
        chain = chains.get(requested) or chains.get(
            free_policy.FREE_ALIAS if requested == free_policy.FREE_ALIAS
            else "auto", []
        ) or chains.get("auto", [])
        strict = free_policy.enforce_for(requested)
        out: list[tuple[Provider, str]] = []
        for name in chain:
            if name not in available:
                continue
            provider, models = available[name]
            models = (free_policy.free_models(provider, list(models)) if strict
                      else free_policy.usable_models(provider, list(models)))
            for m in models:
                out.append((provider, m))
        return out

    if "/" in requested:
        pname, model = requested.split("/", 1)
        if pname in available:
            return [(available[pname][0], model)]
        # Not a known provider prefix — treat whole string as model id below.

    # Bare model id: every provider that serves it, seed order.
    out = [
        (provider, requested)
        for provider, models in available.values()
        if not models or requested in models
    ]
    return out
