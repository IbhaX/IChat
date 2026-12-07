from datetime import UTC, datetime, timedelta

from app.models import UsageEvent
from app.services.usage import check_quota, token_usage


async def test_free_plan_blocks_at_100k_rolling_tokens(session):
    session.add(UsageEvent(
        subject="u101", kind="chat", tokens_in=60_000, tokens_out=40_000,
        ts=datetime.now(UTC),
    ))
    await session.commit()
    assert await token_usage(session, "u101") == 100_000
    allowed, reason = await check_quota(session, "u101", "chat", "free")
    assert not allowed
    assert "100,000/100,000" in reason


async def test_free_plan_allows_usage_below_token_limit(session):
    session.add(UsageEvent(
        subject="u102", kind="chat", tokens_in=40_000, tokens_out=59_999,
        ts=datetime.now(UTC),
    ))
    await session.commit()
    allowed, reason = await check_quota(session, "u102", "chat", "free")
    assert allowed and not reason


async def test_usage_older_than_30_days_does_not_count(session):
    session.add(UsageEvent(
        subject="u103", kind="chat", tokens_in=100_000, tokens_out=0,
        ts=datetime.now(UTC) - timedelta(days=31),
    ))
    await session.commit()
    assert await token_usage(session, "u103") == 0
    allowed, reason = await check_quota(session, "u103", "chat", "free")
    assert allowed and not reason


async def test_research_and_chat_daily_quotas_are_independent(session):
    now = datetime.now(UTC)
    session.add_all([
        UsageEvent(subject="u104", kind="chat", ts=now),
        UsageEvent(subject="u104", kind="chat", ts=now),
        UsageEvent(subject="u104", kind="research", ts=now),
    ])
    await session.commit()
    allowed, reason = await check_quota(session, "u104", "research", "free")
    assert allowed and not reason
