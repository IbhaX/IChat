"""Per-subject usage metering and plan entitlement checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, select

from app.models import Provider, UsageEvent
from app.services.auth import plan_limits


async def record(session: Any, subject: str, kind: str, *,
                 model: str = "", provider: str = "",
                 tokens_in: int = 0, tokens_out: int = 0
                 ) -> Optional[UsageEvent]:
    """Append one usage event; returns the row so callers can settle token
    counts after the upstream call completes. Never raises - metering must
    not break requests."""
    try:
        ev = UsageEvent(
            subject=str(subject or "anon"), kind=kind,
            model=model or "", provider=provider or "",
            tokens_in=int(tokens_in or 0), tokens_out=int(tokens_out or 0))
        session.add(ev)
        await session.flush()
        return ev
    except Exception:
        return None


async def settle_tokens(event_id: Optional[int], tokens_in: int,
                        tokens_out: int) -> None:
    """Backfill real token counts onto the UsageEvent row recorded at the
    start of a request - events are written upfront for quota counting,
    but credits only decrement once billed tokens land here. Uses its own
    session so it is safe to call after the request session closed."""
    if not event_id or not (tokens_in or tokens_out):
        return
    try:
        from app.db import get_session_factory

        async with get_session_factory()() as s:
            row = await s.get(UsageEvent, int(event_id))
            if row is not None:
                row.tokens_in = max(0, int(tokens_in))
                row.tokens_out = max(0, int(tokens_out))
                # Use configured provider/model prices when present. When a
                # provider has no trustworthy price metadata, apply a
                # deliberately conservative floor so an unpriced premium
                # route cannot bypass the subscription spend ceiling.
                input_rate, output_rate = 0.50, 2.00  # USD / million tokens
                if row.provider:
                    provider = (await s.execute(
                        select(Provider).where(Provider.name == row.provider)
                    )).scalar_one_or_none()
                    pricing = dict(provider.pricing or {}) if provider else {}
                    overrides = pricing.pop("model_overrides", None) or {}
                    pricing.update(overrides.get(row.model) or {})
                    configured_in = float(pricing.get("input_per_mtok") or 0)
                    configured_out = float(pricing.get("output_per_mtok") or 0)
                    input_rate = max(input_rate, configured_in)
                    output_rate = max(output_rate, configured_out)
                    if str(pricing.get("currency") or "USD").upper() == "INR":
                        input_rate = max(0.50, configured_in / 86.0)
                        output_rate = max(2.00, configured_out / 86.0)
                row.cost_usd = (
                    row.tokens_in * input_rate + row.tokens_out * output_rate
                ) / 1_000_000
                await s.commit()
    except Exception:
        pass  # metering must never break the response path


async def today_count(session: Any, subject: str, kind: str | None = None) -> int:
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
    q = select(func.count(UsageEvent.id)).where(
        UsageEvent.subject == str(subject), UsageEvent.ts >= day_ago)
    if kind:
        q = q.where(UsageEvent.kind == kind)
    return int((await session.execute(q)).scalar() or 0)


async def token_usage(session: Any, subject: str, days: int = 30) -> int:
    """Actual input + output tokens used in the rolling subscription window."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    total = (await session.execute(
        select(func.coalesce(func.sum(UsageEvent.tokens_in + UsageEvent.tokens_out), 0))
        .where(UsageEvent.subject == str(subject), UsageEvent.ts >= since)
    )).scalar()
    return max(0, int(total or 0))


async def check_quota(session: Any, subject: str, kind: str,
                      plan: str = "free") -> tuple[bool, str]:
    """Enforce rolling 30-day token allowance and per-day request limits."""
    limits = plan_limits(plan)
    token_limit = int(limits.get("credits_per_month", 0)) * 100
    used_tokens = await token_usage(session, subject, 30)
    if token_limit > 0 and used_tokens >= token_limit:
        return False, (
            f"Your {plan.title()} plan's AI token allowance is exhausted "
            f"({used_tokens:,}/{token_limit:,} tokens used in the last 30 days). "
            "Upgrade your plan or wait for your usage window to refresh."
        )

    # A second, cost-aware ceiling protects margins when a user selects
    # expensive models. The budget is a fraction of subscription revenue;
    # all costs are estimated conservatively in USD.
    cost_budget = int(limits.get("cost_budget_microusd", 0)) / 1_000_000
    if cost_budget > 0:
        since = datetime.now(timezone.utc) - timedelta(days=30)
        spent = (await session.execute(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
                UsageEvent.subject == str(subject), UsageEvent.ts >= since
            )
        )).scalar() or 0.0
        if float(spent) >= cost_budget:
            return False, (
                f"Your {plan.title()} plan has reached its monthly AI capacity. "
                "Upgrade your plan or wait for your usage window to refresh."
            )

    key = {"chat": "requests_per_day", "research": "research_per_day"}.get(kind)
    if key:
        limit = int(limits.get(key, 0))
        if limit > 0:
            # Chat and agent/roleplay chat calls share the chat request quota;
            # research has its own independent daily quota.
            count_kind = "research" if kind == "research" else "chat"
            used = await today_count(session, subject, count_kind)
            if used >= limit:
                return False, (
                    f"{kind.title()} limit reached for the {plan} plan "
                    f"({used}/{limit} per day). Upgrade your plan or try again later."
                )
    return True, ""


async def summary(session: Any, subject: str, days: int = 30) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (await session.execute(
        select(UsageEvent.kind,
               func.count(UsageEvent.id),
               func.coalesce(func.sum(UsageEvent.tokens_in), 0),
               func.coalesce(func.sum(UsageEvent.tokens_out), 0))
        .where(UsageEvent.subject == str(subject), UsageEvent.ts >= since)
        .group_by(UsageEvent.kind))).all()
    by_kind = {
        r[0]: {"events": r[1], "tokens_in": r[2], "tokens_out": r[3]}
        for r in rows
    }
    return {"subject": str(subject), "days": days, "by_kind": by_kind,
            "total_events": sum(v["events"] for v in by_kind.values())}
