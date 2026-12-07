"""/admin management API - provider + key CRUD, key testing, stats."""

from __future__ import annotations

import asyncio
import csv
import io
import time
from datetime import datetime, timedelta, timezone

import httpx
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import Integer, case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (entitled, optional_user, require_admin,
                          require_user_or_admin)
from app.crypto import decrypt_key
from app.db import get_session
from app.gateway import Gateway
from app.models import ApiKey, AuthToken, KeyUsage, Provider, RequestLog, User
from app.providers.registry import build_adapter, seed_providers
from app.schemas import (
    KeyBulkTestItem,
    KeyBulkTestResult,
    KeyCreate,
    RawKeyTestIn,
    RawKeyTestItem,
    RawKeyTestResult,
    KeyImportResult,
    KeyOut,
    KeyTestResult,
    KeyUpdate,
    ProviderCreate,
    ProviderOut,
    ProviderUpdate,
    StatsOut,
)
from app.services.keys import add_key

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
# Read-only dashboard data - any signed-in user (admin token, gateway key,
# or open mode too). Writes and settings stay on `router` behind require_admin.
user_router = APIRouter(
    prefix="/admin", dependencies=[Depends(require_user_or_admin)])


def _memory_owner_id(user: User | None) -> int | None:
    """Tenant id for SQL memory rows: the authenticated account id, or
    None for admin-token tooling (which sees only unowned rows). Never
    derived from request payloads."""
    return user.id if user is not None else None


def _gateway(request: Request) -> Gateway:
    return request.app.state.gateway


async def _provider(session: AsyncSession, name: str) -> Provider:
    p = (
        await session.execute(
            select(Provider).where(Provider.name == name).options(selectinload(Provider.keys))
        )
    ).scalar_one_or_none()
    if p is None:
        raise HTTPException(404, f"provider '{name}' not found")
    return p


def _utc(dt: datetime | None) -> datetime | None:
    """DB timestamps are stored naive-UTC - attach the zone so serialized
    ISO strings carry an offset. A bare ``2026-11-23 08:00:00`` is parsed
    as *local* time by browsers, which mis-compares cooldowns and shifts
    every displayed timestamp by the client's UTC offset."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _key_out(k: ApiKey) -> KeyOut:
    now = datetime.now(timezone.utc)
    cd = k.cooldown_until
    cooling = cd is not None and (cd.tzinfo and cd or cd.replace(tzinfo=timezone.utc)) > now
    try:
        decrypt_key(k.encrypted_key)
        decryptable = True
    except ValueError:
        decryptable = False
    return KeyOut(
        id=k.id, provider=k.provider.name if k.provider else "",
        label=k.label, key_hint=k.key_hint, quota_group=k.quota_group,
        enabled=k.enabled, priority=k.priority, weight=k.weight,
        daily_request_count=k.daily_request_count,
        daily_token_count=k.daily_token_count,
        last_used_at=_utc(k.last_used_at), cooldown_until=_utc(k.cooldown_until),
        consecutive_failures=k.consecutive_failures, last_error=k.last_error,
        created_at=_utc(k.created_at), notes=k.notes,
        healthy=k.enabled and not cooling and decryptable,
        decryptable=decryptable,
    )


# ---------- providers ----------

@user_router.get("/providers", response_model=list[ProviderOut])
async def list_providers(session: AsyncSession = Depends(get_session)) -> list[ProviderOut]:
    providers = (
        (await session.execute(select(Provider).options(selectinload(Provider.keys))))
        .scalars().all()
    )
    now = datetime.now(timezone.utc)
    out = []
    for p in providers:
        healthy = sum(
            1 for k in p.keys
            if k.enabled and (k.cooldown_until is None
                              or k.cooldown_until.replace(tzinfo=k.cooldown_until.tzinfo or timezone.utc) <= now)
        )
        out.append(ProviderOut(
            id=p.id, name=p.name, display_name=p.display_name, adapter=p.adapter,
            base_url=p.base_url, enabled=p.enabled,
            rotation_strategy=p.rotation_strategy, fallback_chain=p.fallback_chain,
            auto_route_tags=p.auto_route_tags, limits=p.limits,
            pricing=p.pricing or {},
            default_models=p.default_models, requires_card=p.requires_card,
            commercial_ok=p.commercial_ok, docs_url=p.docs_url, notes=p.notes,
            verified_on=p.verified_on, key_count=len(p.keys),
            healthy_key_count=healthy,
        ))
    return out


@router.post("/providers", response_model=ProviderOut, status_code=201)
async def create_provider(
    body: ProviderCreate, session: AsyncSession = Depends(get_session)
) -> ProviderOut:
    exists = (
        await session.execute(select(Provider).where(Provider.name == body.name))
    ).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "provider already exists")
    p = Provider(**body.model_dump())
    session.add(p)
    await session.commit()
    return ProviderOut(
        id=p.id, name=p.name, display_name=p.display_name, adapter=p.adapter,
        base_url=p.base_url, enabled=p.enabled,
        rotation_strategy=p.rotation_strategy, fallback_chain=p.fallback_chain,
        auto_route_tags=p.auto_route_tags, limits=p.limits,
            pricing=p.pricing or {},
        default_models=p.default_models, requires_card=p.requires_card,
        commercial_ok=p.commercial_ok, docs_url=p.docs_url, notes=p.notes,
        verified_on=p.verified_on,
    )


@router.patch("/providers/{name}", response_model=ProviderOut)
async def update_provider(
    name: str, body: ProviderUpdate, session: AsyncSession = Depends(get_session)
) -> ProviderOut:
    p = await _provider(session, name)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(p, k, v)
    await session.commit()
    return ProviderOut(
        id=p.id, name=p.name, display_name=p.display_name, adapter=p.adapter,
        base_url=p.base_url, enabled=p.enabled,
        rotation_strategy=p.rotation_strategy, fallback_chain=p.fallback_chain,
        auto_route_tags=p.auto_route_tags, limits=p.limits,
            pricing=p.pricing or {},
        default_models=p.default_models, requires_card=p.requires_card,
        commercial_ok=p.commercial_ok, docs_url=p.docs_url, notes=p.notes,
        verified_on=p.verified_on, key_count=len(p.keys),
    )


@router.delete("/providers/{name}", status_code=204)
async def delete_provider(name: str, session: AsyncSession = Depends(get_session)) -> None:
    p = await _provider(session, name)
    await session.delete(p)
    await session.commit()


@router.post("/providers/reseed")
async def reseed(session: AsyncSession = Depends(get_session)) -> dict:
    return {"upserted": await seed_providers(session)}


@router.post("/providers/{name}/refresh-models")
async def refresh_models(
    name: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    p = await _provider(session, name)
    key = next((k for k in p.keys if k.enabled), None)
    if key is None:
        raise HTTPException(400, "no enabled key for provider")
    models = await _gateway(request).refresh_models(
        session, p, decrypt_key(key.encrypted_key)
    )
    return {"models": models, "count": len(models)}


@router.post("/ollama/scan")
async def ollama_scan(session: AsyncSession = Depends(get_session)) -> dict:
    """Auto-detect running Ollama servers and sync the ollama provider.

    Probes OLLAMA_HOST, then localhost:11434 and 127.0.0.1:11434. The first
    reachable host becomes the provider's base_url and its pulled models
    (/api/tags) are written to the model cache. If nothing responds, the
    provider is disabled so routing skips it.
    """
    from app.services import ollama as ollama_svc

    scans = await ollama_svc.scan_ollama_hosts()
    reachable = next((s for s in scans if s.reachable), None)
    synced: dict | None = None
    if reachable is not None:
        provider = await ollama_svc.sync_ollama_provider(session, reachable)
        synced = {"provider": provider.name, "base_url": provider.base_url,
                  "enabled": provider.enabled}
    else:
        provider = (
            await session.execute(
                select(Provider).where(Provider.name == ollama_svc.OLLAMA_PROVIDER_NAME)
            )
        ).scalar_one_or_none()
        if provider is not None and provider.enabled:
            provider.enabled = False
            await session.commit()
    return {
        "reachable": reachable.host if reachable else None,
        "version": reachable.version if reachable else "",
        "models": [
            {
                "name": m.name,
                "size_bytes": m.size_bytes,
                "modified_at": m.modified_at,
                "parameter_size": m.parameter_size,
                "quantization": m.quantization,
            }
            for m in (reachable.models if reachable else ())
        ],
        "scanned": [{"host": s.host, "reachable": s.reachable} for s in scans],
        "synced": synced,
    }


# ---------- keys ----------

@user_router.get("/keys", response_model=list[KeyOut])
async def list_keys(
    provider: str | None = None, session: AsyncSession = Depends(get_session)
) -> list[KeyOut]:
    stmt = select(ApiKey).options(selectinload(ApiKey.provider))
    if provider:
        stmt = stmt.join(Provider).where(Provider.name == provider)
    keys = (await session.execute(stmt)).scalars().all()
    return [_key_out(k) for k in keys]


@router.post("/keys", response_model=KeyImportResult, status_code=201)
async def create_keys(
    body: KeyCreate, session: AsyncSession = Depends(get_session)
) -> KeyImportResult:
    p = await _provider(session, body.provider)
    created: list[int] = []
    skipped = 0
    for i, raw in enumerate(body.keys):
        raw = raw.strip()
        if not raw:
            skipped += 1
            continue
        label = f"{body.label_prefix}{i + 1}" if body.label_prefix else ""
        k = await add_key(
            session, p, raw, label=label, quota_group=body.quota_group,
            priority=body.priority, weight=body.weight, notes=body.notes,
        )
        if k is None:
            skipped += 1
        else:
            created.append(k.id)
    await session.commit()
    return KeyImportResult(created=len(created), skipped=skipped, key_ids=created)


@router.post("/keys/import-env", response_model=KeyImportResult)
async def import_keys_from_env(
    body: dict[str, str], session: AsyncSession = Depends(get_session)
) -> KeyImportResult:
    """Import keys from environment variables: {"groq": "GROQ_API_KEY", ...}."""
    created: list[int] = []
    skipped = 0
    from app.providers.registry import _env_value

    for pname, env_name in body.items():
        p = await _provider(session, pname)
        raw = _env_value(env_name)
        if not raw:
            skipped += 1
            continue
        for i, single in enumerate(raw.split(",")):
            k = await add_key(session, p, single.strip(), label=f"{env_name}-{i + 1}")
            if k is None:
                skipped += 1
            else:
                created.append(k.id)
    await session.commit()
    return KeyImportResult(created=len(created), skipped=skipped, key_ids=created)


@router.post("/keys/import-csv", response_model=KeyImportResult)
async def import_keys_csv(
    file: UploadFile, session: AsyncSession = Depends(get_session)
) -> KeyImportResult:
    """CSV columns: provider,key[,label,quota_group]."""
    content = (await file.read()).decode()
    reader = csv.DictReader(io.StringIO(content))
    created: list[int] = []
    skipped = 0
    for row in reader:
        p = (
            await session.execute(
                select(Provider).where(Provider.name == row["provider"].strip())
            )
        ).scalar_one_or_none()
        if p is None:
            skipped += 1
            continue
        k = await add_key(
            session, p, row["key"].strip(),
            label=row.get("label", ""), quota_group=row.get("quota_group") or None,
        )
        if k is None:
            skipped += 1
        else:
            created.append(k.id)
    await session.commit()
    return KeyImportResult(created=len(created), skipped=skipped, key_ids=created)


async def _key(session: AsyncSession, key_id: int) -> ApiKey:
    k = (
        await session.execute(
            select(ApiKey).where(ApiKey.id == key_id).options(selectinload(ApiKey.provider))
        )
    ).scalar_one_or_none()
    if k is None:
        raise HTTPException(404, "key not found")
    return k


@user_router.get("/keys/{key_id}", response_model=KeyOut)
async def get_key(key_id: int, session: AsyncSession = Depends(get_session)) -> KeyOut:
    return _key_out(await _key(session, key_id))


@router.patch("/keys/{key_id}", response_model=KeyOut)
async def update_key(
    key_id: int, body: KeyUpdate, session: AsyncSession = Depends(get_session)
) -> KeyOut:
    k = await _key(session, key_id)
    for field, v in body.model_dump(exclude_none=True).items():
        setattr(k, field, v)
    await session.commit()
    return _key_out(k)


@router.delete("/keys/{key_id}", status_code=204)
async def delete_key(key_id: int, session: AsyncSession = Depends(get_session)) -> None:
    k = await _key(session, key_id)
    await session.execute(delete(KeyUsage).where(KeyUsage.key_id == k.id))
    await session.delete(k)
    await session.commit()


@router.post("/keys/{key_id}/reset-cooldown", response_model=KeyOut)
async def reset_cooldown(
    key_id: int, session: AsyncSession = Depends(get_session)
) -> KeyOut:
    k = await _key(session, key_id)
    k.cooldown_until = None
    k.consecutive_failures = 0
    k.last_error = None
    await session.commit()
    return _key_out(k)


@router.post("/keys/{key_id}/test", response_model=KeyTestResult)
async def test_key(
    key_id: int, request: Request, session: AsyncSession = Depends(get_session)
) -> KeyTestResult:
    k = await _key(session, key_id)
    provider = k.provider
    model = (provider.default_models or [None])[0]
    if model is None:
        raise HTTPException(400, "provider has no default model to test")
    adapter = build_adapter(provider)
    gateway = _gateway(request)
    t0 = time.monotonic()
    try:
        await adapter.chat_completion(
            gateway.client,
            decrypt_key(k.encrypted_key),
            {"model": model, "messages": [{"role": "user", "content": "hi"}],
             "max_tokens": 1, "stream": False},
        )
    except Exception as e:
        status_code = getattr(e, "status_code", None)
        if status_code == 404 and "model" in str(e).lower():
            await gateway._mark_model_dead(session, provider, model)
        return KeyTestResult(
            ok=False, status_code=status_code,
            latency_ms=(time.monotonic() - t0) * 1000,
            error=str(e)[:300], model_used=model,
        )
    return KeyTestResult(
        ok=True, status_code=200,
        latency_ms=(time.monotonic() - t0) * 1000, model_used=model,
    )


async def _ping_key(gateway: Gateway, k: ApiKey, adapters: dict) -> dict:
    """Minimal chat ping for one key; never raises."""
    provider = k.provider
    base = {
        "key_id": k.id,
        "provider": provider.name if provider else "",
        "label": k.label or "",
        "key_hint": k.key_hint or "",
        "enabled": bool(k.enabled),
    }

    def fail(error: str, **kw) -> dict:
        return {**base, "ok": False, "skipped": bool(kw.get("skipped", False)),
                "error": error[:500], "status_code": kw.get("status_code"),
                "latency_ms": kw.get("latency_ms"), "model_used": kw.get("model_used")}

    if provider is None:
        return fail("provider missing")
    if not k.enabled:
        return fail("key is disabled", skipped=True)
    if not provider.enabled:
        return fail("provider is disabled", skipped=True)
    model = (provider.default_models or [None])[0]
    if model is None:
        return fail("no test model configured; refresh the provider model list", skipped=True)
    try:
        raw_key = decrypt_key(k.encrypted_key)
    except ValueError:
        return fail("cannot decrypt - ENCRYPTION_KEY changed; re-enter the key")
    adapter = adapters.get(provider.id)
    if adapter is None:
        adapter = build_adapter(provider)
        adapters[provider.id] = adapter
    # AI Horde is a volunteer queue: a chat-completion probe can wait for a
    # worker for minutes. Validate its live OpenAI-compatible model catalogue
    # instead; this is a provider-availability check, not a generation test.
    if provider.adapter == "ai_horde":
        t0 = time.monotonic()
        try:
            models = await asyncio.wait_for(
                adapter.list_models(gateway.client, raw_key), timeout=12
            )
            if not models:
                return fail("AI Horde model catalogue is unavailable", status_code=503,
                            latency_ms=(time.monotonic() - t0) * 1000)
            return {**base, "ok": True, "status_code": 200,
                    "latency_ms": (time.monotonic() - t0) * 1000,
                    "model_used": f"catalogue reachable · {len(models)} models"}
        except Exception as e:
            return fail("AI Horde catalogue check failed: " + str(e),
                        status_code=getattr(e, "status_code", None),
                        latency_ms=(time.monotonic() - t0) * 1000)
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(
            adapter.chat_completion(
                gateway.client, raw_key,
                {"model": model,
                 "messages": [{"role": "user", "content": "hi"}],
                 "max_tokens": 16 if provider.name == "ai-horde" else 2,
                 "stream": False},
            ),
            timeout=45 if provider.name == "nvidia" else 30,
        )
    except asyncio.TimeoutError:
        return fail("timed out after 30s", latency_ms=(time.monotonic() - t0) * 1000,
                    model_used=model)
    except Exception as e:
        status = getattr(e, "status_code", None)
        message = str(e)
        if status == 401:
            if provider.name == "gemini":
                message = "Google rejected this API key (401). Generate a valid Gemini API key in Google AI Studio and replace this stored key."
            elif provider.name == "openrouter":
                message = "OpenRouter rejected this account/key (401: User not found). Verify the key belongs to an active OpenRouter account, then replace it."
            else:
                message = f"{provider.display_name} rejected this API key (401). Verify the key and replace it if needed."
        return fail(message, status_code=status,
                    latency_ms=(time.monotonic() - t0) * 1000, model_used=model)
    return {**base, "ok": True, "status_code": 200,
            "latency_ms": (time.monotonic() - t0) * 1000, "model_used": model}


@router.post("/keys/test-all", response_model=KeyBulkTestResult)
async def test_all_keys(
    request: Request, session: AsyncSession = Depends(get_session)
) -> KeyBulkTestResult:
    """Ping every stored key against its provider (4 at a time, 30s each)."""
    keys = (
        await session.execute(
            select(ApiKey)
            .options(selectinload(ApiKey.provider))
            .order_by(ApiKey.provider_id, ApiKey.id)
        )
    ).scalars().all()
    gateway = _gateway(request)
    sem = asyncio.Semaphore(4)
    adapters: dict[int, object] = {}

    async def guarded(k: ApiKey) -> dict:
        async with sem:
            return await _ping_key(gateway, k, adapters)

    results = await asyncio.gather(*(guarded(k) for k in keys))
    # A 404 "model ... not found" means the model is retired, not the key:
    # prune it from the catalog so /v1/models stops offering it.
    for k, r in zip(keys, results):
        if (
            not r["ok"]
            and r.get("status_code") == 404
            and "model" in (r.get("error") or "").lower()
            and k.provider is not None
            and r.get("model_used")
        ):
            await gateway._mark_model_dead(session, k.provider, r["model_used"])
    items = [KeyBulkTestItem(**r) for r in results]
    return KeyBulkTestResult(
        tested=len(items),
        ok=sum(1 for i in items if i.ok),
        failed=sum(1 for i in items if not i.ok and not i.skipped),
        skipped=sum(1 for i in items if i.skipped),
        results=items,
    )


@router.post("/keys/test-raw", response_model=RawKeyTestResult)
async def test_raw_keys(
    body: RawKeyTestIn, request: Request, session: AsyncSession = Depends(get_session)
) -> RawKeyTestResult:
    """Ping unsaved keys against a provider before they are added (4 at a time)."""
    provider = await _provider(session, body.provider)
    if provider is None:
        raise HTTPException(404, f"unknown provider '{body.provider}'")
    model = (provider.default_models or [None])[0]
    gateway = _gateway(request)
    adapter = build_adapter(provider)
    sem = asyncio.Semaphore(4)

    async def ping(raw_key: str) -> dict:
        hint = (raw_key[:4] + "…" + raw_key[-4:]) if len(raw_key) > 10 else "…"
        base = {"key_hint": hint, "model_used": model}

        def fail(error: str, **kw) -> dict:
            return {**base, "ok": False, "error": error[:300],
                    "status_code": kw.get("status_code"),
                    "latency_ms": kw.get("latency_ms")}

        if model is None:
            return fail("provider has no default model to test")
        async with sem:
            t0 = time.monotonic()
            try:
                await asyncio.wait_for(
                    adapter.chat_completion(
                        gateway.client, raw_key,
                        {"model": model,
                         "messages": [{"role": "user", "content": "hi"}],
                         "max_tokens": 16 if provider.name == "ai-horde" else 2,
                         "stream": False},
                    ),
                    timeout=30,
                )
            except asyncio.TimeoutError:
                return fail("timed out after 30s",
                            latency_ms=(time.monotonic() - t0) * 1000)
            except Exception as e:
                return fail(str(e), status_code=getattr(e, "status_code", None),
                            latency_ms=(time.monotonic() - t0) * 1000)
            return {**base, "ok": True, "status_code": 200,
                    "latency_ms": (time.monotonic() - t0) * 1000}

    keys = [k.strip() for k in body.keys if k and k.strip()][:50]
    results = await asyncio.gather(*(ping(k) for k in keys))
    items = [RawKeyTestItem(**r) for r in results]
    return RawKeyTestResult(
        tested=len(items),
        ok=sum(1 for i in items if i.ok),
        failed=sum(1 for i in items if not i.ok),
        results=items,
    )


# ---------- conversations (server-side chat sync) ----------

@router.get("/conversations")
async def list_conversations(session: AsyncSession = Depends(get_session)) -> list[dict]:
    from app.services import conversations as convs

    return await convs.list_summaries(session)


@router.put("/conversations/{client_id}")
async def upsert_conversation(
    client_id: str, body: dict, session: AsyncSession = Depends(get_session)
) -> dict:
    from app.services import conversations as convs

    await convs.upsert(session, client_id, body.get("name") or "",
                       body.get("messages") or [])
    return {"ok": True}


@router.get("/conversations/{client_id}")
async def get_conversation(
    client_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    from app.services import conversations as convs

    conv = await convs.get(session, client_id)
    if conv is None:
        raise HTTPException(404, "conversation not found")
    return {"client_id": conv.client_id, "name": conv.name,
            "messages": conv.messages or []}


@router.delete("/conversations/{client_id}", status_code=204)
async def delete_conversation(
    client_id: str, session: AsyncSession = Depends(get_session)
) -> None:
    from app.services import conversations as convs

    await convs.remove(session, client_id)


# ---------- settings (custom instructions) ----------

CUSTOM_INSTRUCTIONS_KEY = "custom_instructions"


@router.get("/settings/custom-instructions")
async def get_custom_instructions(session: AsyncSession = Depends(get_session)) -> dict:
    from app.models import Setting

    row = (
        await session.execute(select(Setting).where(Setting.key == CUSTOM_INSTRUCTIONS_KEY))
    ).scalar_one_or_none()
    return {"custom_instructions": row.value if row else ""}


@router.put("/settings/custom-instructions")
async def put_custom_instructions(
    body: dict, session: AsyncSession = Depends(get_session)
) -> dict:
    from app.models import Setting

    value = str(body.get("custom_instructions") or "")[:8000]
    row = (
        await session.execute(select(Setting).where(Setting.key == CUSTOM_INSTRUCTIONS_KEY))
    ).scalar_one_or_none()
    if row is None:
        row = Setting(key=CUSTOM_INSTRUCTIONS_KEY, value=value)
        session.add(row)
    else:
        row.value = value
    await session.commit()
    return {"custom_instructions": row.value}


# ---------- memories ----------

@router.get("/memories")
async def list_memories(
    session: AsyncSession = Depends(get_session),
    user: User | None = Depends(optional_user),
) -> list[dict]:
    from app.models import Memory

    rows = (
        await session.execute(
            select(Memory)
            .where(Memory.owner_id == _memory_owner_id(user))
            .order_by(Memory.id.desc()).limit(100))
    ).scalars().all()
    return [
        {"id": m.id, "content": m.content, "source": m.source,
         "created_at": m.created_at.isoformat()}
        for m in rows
    ]


@router.post("/memories", status_code=201)
async def create_memory(
    body: dict, session: AsyncSession = Depends(get_session),
    user: User | None = Depends(optional_user),
) -> dict:
    from app.models import Memory

    content = (body.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "content required")
    # owner_id comes from verified auth only - an "owner_id"/"user_id"
    # key in the request body is ignored, never trusted.
    m = Memory(content=content, source=body.get("source", "user"),
               owner_id=_memory_owner_id(user))
    session.add(m)
    await session.commit()
    return {"id": m.id, "content": m.content}


@router.delete("/memories/{mem_id}", status_code=204)
async def delete_memory(
    mem_id: int, session: AsyncSession = Depends(get_session),
    user: User | None = Depends(optional_user),
) -> None:
    from app.models import Memory

    # id + owner in the same predicate: a memory owned by another user
    # resolves to 404 - no existence leak, no cross-tenant delete.
    m = (
        await session.execute(
            select(Memory).where(
                Memory.id == mem_id,
                Memory.owner_id == _memory_owner_id(user)))
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(404, "memory not found")
    await session.delete(m)
    await session.commit()


@user_router.get("/memory/graph")
async def memory_graph(user: User | None = Depends(require_user_or_admin)) -> dict:
    """Node/edge graph of Astra memory for the Memory Explorer page.

    Read-only, user-level (same as /admin/stats): returns the *caller's*
    stored memories plus conversation chains and labeled vector-similarity
    edges. The Astra scan is filtered by tenant inside the query and the
    result cache is keyed per-tenant. The scan + matmul is synchronous -
    run it off the event loop."""
    import asyncio

    from app.services import astra_memory
    from app.services import memory_graph as mg

    # Plan gate: plus+. user=None means ADMIN_TOKEN or no-auth local mode -
    # both fully entitled. Signed-in users are checked against their tier.
    if user is not None and not entitled(user, "memory_explorer"):
        from app.services import entitlements
        raise HTTPException(403, entitlements.upgrade_error(
            "memory_explorer"))

    return await asyncio.to_thread(
        mg.graph_cached, astra_memory.tenant_key(user))


# ---------- tools (agent plugins) ----------

@user_router.get("/tools")
async def list_available_tools() -> list[dict]:
    """Built-in tool plugins that agents can enable."""
    from app.services.tools import list_tools

    return list_tools()


# ---------- stats ----------

@user_router.get("/stats", response_model=StatsOut)
async def stats(session: AsyncSession = Depends(get_session)) -> StatsOut:
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
    total = (await session.execute(select(func.count(RequestLog.id)))).scalar() or 0
    recent = (
        await session.execute(
            select(
                func.count(RequestLog.id),
                func.coalesce(func.sum(RequestLog.tokens_in), 0),
                func.coalesce(func.sum(RequestLog.tokens_out), 0),
                func.coalesce(
                    func.sum(case((RequestLog.status != "ok", 1), else_=0).cast(Integer)), 0
                ),
            ).where(RequestLog.ts >= day_ago)
        )
    ).one()
    n24, tin24, tout24, err24 = recent[0] or 0, recent[1] or 0, recent[2] or 0, recent[3] or 0

    providers = (await session.execute(select(func.count(Provider.id)))).scalar() or 0
    keys = (
        (await session.execute(select(ApiKey).options(selectinload(ApiKey.provider))))
        .scalars().all()
    )
    now = datetime.now(timezone.utc)
    cooling = sum(
        1 for k in keys
        if k.cooldown_until and k.cooldown_until.replace(tzinfo=k.cooldown_until.tzinfo or timezone.utc) > now
    )
    healthy = sum(1 for k in keys if k.enabled) - cooling

    per_provider = (
        await session.execute(
            select(
                RequestLog.provider_name,
                func.count(RequestLog.id),
                func.coalesce(func.sum(RequestLog.tokens_in + RequestLog.tokens_out), 0),
            )
            .where(RequestLog.ts >= day_ago)
            .group_by(RequestLog.provider_name)
        )
    ).all()

    # Estimated daily token budget per provider: display-only `est_tpd`
    # figures (from providers.yaml) multiplied by enabled key count, against
    # actual 24h usage from request logs.
    used_by_provider = {r[0]: r[2] for r in per_provider}
    prov_rows = (
        (await session.execute(
            select(Provider).options(selectinload(Provider.keys))
            .where(Provider.enabled == True)))  # noqa: E712
        .scalars().all()
    )
    token_budget, est_total = [], 0
    for p in prov_rows:
        est = (p.limits or {}).get("est_tpd")
        n_keys = sum(1 for k in p.keys if k.enabled)
        used = used_by_provider.get(p.name, 0)
        if not n_keys and not used:
            continue
        est_daily = est * n_keys if est else None
        est_total += est_daily or 0
        token_budget.append({
            "provider": p.name,
            "est_daily": est_daily,
            "keys": n_keys,
            "used_24h": used,
        })
    token_budget.sort(key=lambda r: -(r["est_daily"] or 0))

    return StatsOut(
        total_requests=total,
        requests_24h=n24,
        error_rate_24h=(err24 / n24) if n24 else 0.0,
        tokens_in_24h=tin24,
        tokens_out_24h=tout24,
        providers=providers,
        keys_total=len(keys),
        keys_healthy=max(healthy, 0),
        keys_in_cooldown=cooling,
        per_provider=[
            {"provider": r[0], "requests": r[1], "tokens": r[2]}
            for r in per_provider
        ],
        token_budget=token_budget,
        est_tokens_total=est_total or None,
    )


@user_router.get("/requests")
async def recent_requests(
    limit: int = 50, session: AsyncSession = Depends(get_session)
) -> list[dict]:
    rows = (
        await session.execute(
            select(RequestLog).order_by(RequestLog.id.desc()).limit(min(limit, 500))
        )
    ).scalars().all()
    return [
        {
            "request_id": r.request_id, "ts": _utc(r.ts).isoformat(),
            "model_requested": r.model_requested, "model_served": r.model_served,
            "provider": r.provider_name, "key_label": r.key_label,
            "status": r.status, "http_status": r.http_status,
            "latency_ms": r.latency_ms, "tokens_in": r.tokens_in,
            "tokens_out": r.tokens_out, "error": r.error,
            "request_input": r.request_input, "response_text": r.response_text,
        }
        for r in rows
    ]


# ---------- user management ----------

class UserUpdateIn(BaseModel):
    """Admin user-management payload - plan and/or access toggle."""
    plan: str | None = None
    disabled: bool | None = None


def _user_out(u: User) -> dict[str, Any]:
    return {
        "id": u.id, "username": u.username, "email": u.email,
        "display_name": u.display_name, "role": u.role, "plan": u.plan,
        "disabled": u.disabled,
        "deleted_at": _utc(u.deleted_at).isoformat() if u.deleted_at else None,
        "created_at": _utc(u.created_at).isoformat() if u.created_at else None,
    }


@user_router.get("/users")
async def list_users(
        session: AsyncSession = Depends(get_session)) -> list[dict[str, Any]]:
    """Every registered account - the dashboard's user-management table."""
    rows = (await session.execute(
        select(User).order_by(User.id))).scalars().all()
    return [_user_out(u) for u in rows]


@router.patch("/users/{uid}")
async def update_user(
        uid: int, body: UserUpdateIn,
        request: Request,
        session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Upgrade/downgrade a user's plan or toggle their access.

    Admin-only (router dependency). A plan change takes effect on the
    user's next request - entitlements read ``user.plan`` live."""
    from app.services import payments
    u = await session.get(User, uid)
    if u is None:
        raise HTTPException(404, "user not found")
    if body.plan is not None:
        if body.plan not in payments.PLANS:
            raise HTTPException(400, f"unknown plan '{body.plan}'")
        u.plan = body.plan
    if body.disabled is not None:
        caller = await optional_user(request)
        if caller is not None and caller.id == uid and body.disabled:
            raise HTTPException(400, "cannot disable your own account")
        u.disabled = body.disabled
        if not body.disabled:
            u.deleted_at = None  # re-enabling restores a soft-delete too
    await session.commit()
    return _user_out(u)


@router.delete("/users/{uid}")
async def delete_user(
        uid: int, request: Request, mode: str = "soft",
        session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Delete a user - ``mode=soft`` (default) disables the account, marks
    it deleted and revokes every session token (recoverable via PATCH
    ``disabled:false``); ``mode=hard`` removes the row permanently.
    Tokens cascade-delete; owned resources are left with NULL owners."""
    if mode not in ("soft", "hard"):
        raise HTTPException(400, "mode must be 'soft' or 'hard'")
    u = await session.get(User, uid)
    if u is None:
        raise HTTPException(404, "user not found")
    caller = await optional_user(request)
    if caller is not None and caller.id == uid:
        raise HTTPException(400, "cannot delete your own account")
    out = _user_out(u)
    if mode == "soft":
        u.disabled = True
        u.deleted_at = datetime.now(timezone.utc)
        await session.execute(
            delete(AuthToken).where(AuthToken.user_id == uid))
    else:
        await session.delete(u)
    await session.commit()
    return {"deleted": mode, "user": out}
