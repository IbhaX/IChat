"""OpenAI-compatible /v1 endpoints."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_user
from app.db import get_session
from app.gateway import Gateway
from app.logging_config import new_request_id
from app.models import ApiKey, Provider
from app.response_protocol import protocol_descriptor, structured_system_prompt
from app.schemas import ChatCompletionRequest

_log = logging.getLogger("nova.chat")
router = APIRouter(
    prefix="/v1",
    dependencies=[Depends(require_user)])


def _gateway(request: Request) -> Gateway:
    return request.app.state.gateway


def _model_pricing(provider: Any, model: str) -> dict[str, Any] | None:
    """Per-model pricing: provider.pricing base + optional model_overrides."""
    base = dict(provider.pricing or {})
    overrides = base.pop("model_overrides", None) or {}
    base.update(overrides.get(model) or {})
    return base or None


async def _keyless_provider_ids(session: AsyncSession) -> set[int]:
    """Providers that need no API key at all (``auth_style == 'none'``,
    e.g. a local Ollama server) — inherently keyed and servable."""
    rows = (
        await session.execute(
            select(Provider.id).where(
                Provider.enabled.is_(True), Provider.auth_style == "none"
            )
        )
    ).scalars().all()
    return set(rows)


async def _keyed_provider_ids(session: AsyncSession) -> set[int]:
    """Providers with ≥1 enabled key, plus keyless providers."""
    rows = (
        await session.execute(
            select(ApiKey.provider_id).where(ApiKey.enabled.is_(True)).distinct()
        )
    ).scalars().all()
    return set(rows) | await _keyless_provider_ids(session)


async def _servable_provider_ids(session: AsyncSession) -> set[int]:
    """Providers that can serve a request right now: ≥1 enabled key not on
    cooldown, or no key required at all (``auth_style == 'none'``)."""
    now = datetime.now(timezone.utc)
    rows = (
        await session.execute(
            select(ApiKey.provider_id, ApiKey.cooldown_until).where(
                ApiKey.enabled.is_(True)
            )
        )
    ).all()
    out: set[int] = set()
    for provider_id, cooldown in rows:
        if cooldown is None:
            out.add(provider_id)
            continue
        cd = cooldown.replace(tzinfo=cooldown.tzinfo or timezone.utc)
        if cd <= now:
            out.add(provider_id)
    return out | await _keyless_provider_ids(session)


def _truthy(v: Any) -> bool:
    return str(v or "").lower() in ("1", "true", "yes", "on")


@router.get("/models")
async def list_models(
    request: Request, session: AsyncSession = Depends(get_session),
    usable: str | None = None,
) -> dict:
    """Model catalog. ``usable=1`` keeps only models whose provider can serve
    right now (≥1 enabled key, not on cooldown), plus the gateway aliases."""
    gateway = _gateway(request)
    catalog = await gateway.provider_catalog(session)
    keyed_ids = await _keyed_provider_ids(session)
    servable_ids = await _servable_provider_ids(session)
    only_usable = _truthy(usable)
    data = []
    for pname, (p, models) in catalog.items():
        servable = p.id in servable_ids
        if only_usable and not servable:
            continue
        for m in models:
            data.append({
                "id": f"{pname}/{m}", "object": "model", "created": 0,
                "owned_by": pname, "usable": servable,
                "keyed": p.id in keyed_ids,
                "pricing": _model_pricing(p, m),
            })
    data += [
        {"id": alias, "object": "model", "created": 0, "owned_by": "gateway",
         "usable": True, "keyed": True, "pricing": None}
        for alias in ("auto", "auto:free", "auto:coding", "auto:fast")
    ]
    return {"object": "list", "data": data}


@router.get("/render-protocol")
async def render_protocol() -> dict:
    """Self-describing structured response protocol contract."""

    return protocol_descriptor()


@router.get("/render-protocol/prompt")
async def render_protocol_prompt() -> dict:
    """The structured-output system prompt the frontend injects by default.

    Exposed so the chat UI can fetch it once at load and append it to every
    request, ensuring responses are always structured envelopes.
    """

    return {"prompt": structured_system_prompt()}


@router.get("/models/{model_id:path}")
async def get_model(
    model_id: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    gateway = _gateway(request)
    catalog = await gateway.provider_catalog(session)
    keyed_ids = await _keyed_provider_ids(session)
    servable_ids = await _servable_provider_ids(session)
    mid = model_id.lstrip("/")
    if mid in ("auto", "auto:free", "auto:coding", "auto:fast"):
        return {"id": mid, "object": "model", "created": 0, "owned_by": "gateway",
                "usable": True, "keyed": True, "pricing": None}
    for pname, (p, models) in catalog.items():
        for m in models:
            if f"{pname}/{m}" == mid or m == mid:
                return {"id": f"{pname}/{m}", "object": "model", "created": 0,
                        "owned_by": pname, "usable": p.id in servable_ids,
                        "keyed": p.id in keyed_ids,
                        "pricing": _model_pricing(p, m)}
    return JSONResponse(
        status_code=404,
        content={"error": {"message": f"model '{mid}' not found", "type": "not_found"}},
    )


@router.post("/embeddings")
async def embeddings(
    body: dict, request: Request, session: AsyncSession = Depends(get_session)
):
    """Passthrough to a provider that serves the embedding model."""
    from app.crypto import decrypt_key
    from app.providers.registry import build_adapter

    gateway = _gateway(request)
    model = body.get("model", "")
    candidates = await gateway._attempts(session, model)
    for provider, pmodel in candidates:
        key = await gateway.rotator.pick(session, provider)
        if key is None:
            continue
        adapter = build_adapter(provider)
        try:
            raw = decrypt_key(key.encrypted_key)
            payload = dict(body)
            payload["model"] = pmodel
            result = await adapter.post_json(
                gateway.client, raw, "/embeddings", payload
            )
            return JSONResponse(
                content=result,
                headers={"X-Gateway-Provider": provider.name},
            )
        except Exception:
            continue
    return JSONResponse(
        status_code=503,
        content={"error": {"message": "no provider serves this embedding model",
                           "type": "gateway_exhausted"}},
    )


@router.get("/experts")
async def list_experts():
    """Expert agent registry — the specialists the orchestrator delegates to."""
    from app.services.experts import all_experts

    return {
        "experts": [
            {
                "name": e.name,
                "title": e.title,
                "domain": e.domain,
                "summary": e.summary,
                "capabilities": list(e.capabilities),
                "tools": list(e.tools),
                "skills": list(e.skills),
                "model_hint": e.model_hint,
            }
            for e in all_experts()
        ]
    }


@router.get("/skills")
async def list_skills():
    """Skill registry — reusable capability modules agents can attach."""
    from app.services.skills import _DYNAMIC, _BY_NAME, all_skills

    return {
        "skills": [
            {
                "name": s.name,
                "version": s.version,
                "description": s.description,
                "requires_tools": list(s.requires_tools),
                "instructions": s.instructions,
                "domains": list(s.domains),
                "custom": s.name in _DYNAMIC,
                "overrides_builtin": s.name in _DYNAMIC and s.name in _BY_NAME,
            }
            for s in all_skills()
        ]
    }


class OrchestrateRequest(BaseModel):
    message: str
    history: list[dict[str, Any]] | None = None
    model: str = "auto"


@router.post("/orchestrate")
async def orchestrate_endpoint(
    body: OrchestrateRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Run the multi-agent orchestrator for a message. Non-streaming.

    Returns the final answer plus the execution trace, step results and
    degradation flags — always a controlled terminal state, never 5xx
    for pipeline failures.
    """
    from app.services.orchestrator import run_orchestrated

    gateway = _gateway(request)
    events: list[dict] = []
    res = await run_orchestrated(
        gateway, session, body.message,
        history=body.history or [],
        emit=events.append,
    )
    return {
        "answer": res.answer,
        "intent": res.intent,
        "strategy": res.strategy,
        "degraded": res.degraded,
        "model": res.model,
        "steps": [
            {"step_id": s.step_id, "expert": s.expert, "ok": s.ok,
             "duration_ms": s.duration_ms, "attempts": s.attempts,
             "error": s.error}
            for s in res.steps
        ],
        "trace": res.trace,
        "meta": res.meta,
    }


# The chat pipeline (and its helpers) live in app.services.chat_runner so the
# Celery worker and the in-process fallback run the exact same code.
from app.services.chat_runner import (  # noqa: E402,F401  (re-exports)
    _REPLAY_DELAY_S,
    _REPLAY_MAX_PIECES,
    _remember,
    _settle_usage_tokens,
    _stream_pieces,
)

_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


async def _attached(run_id: str):
    """Tail a worker run for a request with no conversation to re-attach to:
    if the client goes away nobody can resume it, so stop the worker too."""
    from app.services import worker_runs

    try:
        async for frame in worker_runs.tail(run_id):
            yield frame
    except asyncio.CancelledError:
        await worker_runs.request_cancel_run(run_id)
        raise


async def _json_from_run(run_id: str) -> JSONResponse:
    """Non-streaming completion produced by the worker."""
    import json as _json

    from app.services import worker_runs

    try:
        frames = await worker_runs.collect(run_id, timeout=300.0)
    except (asyncio.TimeoutError, TimeoutError):
        return JSONResponse(status_code=504, content={"error": {
            "message": "generation timed out", "type": "timeout"}})
    first = frames[0] if frames else b""
    if not first or first.startswith(b"data:"):
        text = "generation failed"
        try:
            text = _json.loads(first[5:].strip())["nova"]["text"]
        except Exception:
            pass
        return JSONResponse(status_code=502, content={"error": {
            "message": text, "type": "worker_error"}})
    out = _json.loads(first)
    return JSONResponse(status_code=out["status"], content=out["body"],
                        headers=out.get("headers") or {})


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Validate + bill, then run the generation in the Celery worker.

    Everything that talks to a model (routing probe, memory, providers,
    enforcement) lives in ``app.services.chat_runner`` and executes in the
    ``chat`` worker via ``worker_runs`` - the web process only tails the
    resulting frames, so output no longer depends on this process staying
    up. Falls back to running the same pipeline in-process when the broker
    is unreachable (or ``CHAT_WORKER_ENABLED=false``).
    """
    from app.api.deps import optional_user, subject_for
    from app.services import chat_jobs, chat_runner, worker_runs
    from app.services import usage as _usage

    new_request_id()
    gateway = _gateway(request)
    payload = body.model_dump(exclude_none=True)
    # Cap conversation history: keep all system messages plus the most
    # recent turns — unbounded histories grow input tokens every call.
    msgs = payload.get("messages")
    if isinstance(msgs, list):
        system_msgs = [m for m in msgs if m.get("role") == "system"]
        turns = [m for m in msgs if m.get("role") != "system"]
        if len(turns) > 20:
            payload["messages"] = system_msgs + turns[-20:]
    conv_id = payload.get("conversation_id")
    conv_key = str(conv_id) if conv_id else None
    # A generation may already be answering this conversation (the client
    # refreshed or resent) — re-attach instead of duplicating work.
    if body.stream and conv_key:
        rid = await worker_runs.get_running(conv_key)
        if rid is not None:
            return StreamingResponse(
                worker_runs.tail(rid), media_type="text/event-stream",
                headers=_SSE_HEADERS)
        running = chat_jobs.get_running(conv_key)
        if running is not None:
            return StreamingResponse(
                running.stream(), media_type="text/event-stream",
                headers=_SSE_HEADERS)
    # Usage metering + plan quota (single-tenant mode => 'anon'/free).
    _user = await optional_user(request)
    # Quotas/metrics are per-user billing; anonymous local traffic is
    # unlimited so single-tenant installs aren't throttled by shared
    # 'anon' counters.
    usage_ev_id: int | None = None
    if _user is not None:
        ok, reason = await _usage.check_quota(
            session, subject_for(_user), "chat", _user.plan)
        if not ok:
            raise HTTPException(status_code=429, detail=reason)
        _ev = await _usage.record(session, subject_for(_user), "chat",
                                  model=str(payload.get("model") or ""))
        usage_ev_id = _ev.id if _ev is not None else None
    # Commit now: the flush holds SQLite's single write lock, and the worker
    # opens its own sessions.
    await session.commit()

    spec = {
        "payload": payload,
        "stream": bool(body.stream),
        "conv_id": conv_key,
        "user_id": _user.id if _user is not None else None,
        "usage_ev_id": usage_ev_id,
        "persist": bool(body.stream and conv_key),
    }
    if worker_runs.enabled():
        try:
            run_id = await worker_runs.submit(
                "chat" if body.stream else "chat_json", spec,
                conv_key=conv_key if body.stream else None)
        except worker_runs.WorkerUnavailable:
            _log.warning("chat worker unreachable - running in-process")
        else:
            if not body.stream:
                return await _json_from_run(run_id)
            return StreamingResponse(
                worker_runs.tail(run_id) if conv_key else _attached(run_id),
                media_type="text/event-stream", headers=_SSE_HEADERS)

    # In-process fallback: identical pipeline, run inside this process.
    if body.stream:
        agen = chat_runner.stream_chat(spec, gateway)
        if conv_key:
            job = chat_jobs.start(conv_key, agen)
            return StreamingResponse(
                job.stream(), media_type="text/event-stream",
                headers=_SSE_HEADERS)
        return StreamingResponse(
            agen, media_type="text/event-stream", headers=_SSE_HEADERS)
    out = await chat_runner.complete_chat(spec, gateway)
    return JSONResponse(status_code=out["status"], content=out["body"],
                        headers=out["headers"])


# ---------- detached generation (refresh-resilient chat) ----------

@router.get("/conversations/{client_id}/live")
async def conversation_live(
    client_id: str, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Job status for a conversation's detached generation.

    When no in-memory job exists but the last stored turn is unanswered
    (a server restart wiped the job registry mid-run), report the run as
    interrupted so the client can tell the user instead of going silent."""
    from app.models import Conversation
    from app.services import chat_jobs, worker_runs

    wst = await worker_runs.status(client_id)
    if wst is not None:
        return wst
    job = chat_jobs.get(client_id)
    if job is not None:
        return chat_jobs.status(job)
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.client_id == client_id)
        )
    ).scalar_one_or_none()
    msgs = (conv.messages or []) if conv else []
    last = msgs[-1] if msgs else {}
    unanswered = (
        last.get("role") == "user"
        or (last.get("role") == "assistant"
            and not str(last.get("text") or last.get("content") or "").strip())
    )
    out = chat_jobs.status(None)
    if unanswered:
        out["interrupted"] = True
    return out


@router.get("/conversations/{client_id}/live/stream")
async def conversation_live_stream(client_id: str) -> StreamingResponse:
    """Re-attach to a detached generation: replays buffered SSE frames
    then tails live, ending with [DONE]."""
    from app.services import chat_jobs, worker_runs

    rid = await worker_runs.latest(client_id)
    job = chat_jobs.get(client_id)

    async def _empty() -> Any:
        yield b"data: [DONE]\n\n"

    return StreamingResponse(
        worker_runs.tail(rid) if rid else (job.stream() if job else _empty()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


@router.delete("/conversations/{client_id}/live")
async def conversation_live_cancel(client_id: str) -> dict[str, bool]:
    """Cancel the running detached job (Stop button / user abort)."""
    from app.services import chat_jobs, worker_runs

    await worker_runs.cancel(client_id)
    job = chat_jobs.get(client_id)
    if job is not None:
        job.cancel()
    return {"ok": True}


# ---------- conversation transcripts (per-user chat persistence) ----------
# Same CRUD as /admin/conversations but behind the gateway key so every
# chat session can sync its transcripts — not just admin-token holders.

@router.get("/conversations")
async def v1_list_conversations(
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    from app.services import conversations as convs

    return await convs.list_summaries(session)


@router.put("/conversations/{client_id}")
async def v1_upsert_conversation(
    client_id: str, body: dict[str, Any],
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    from app.services import conversations as convs

    msgs = body.get("messages") or []
    if not isinstance(msgs, list):
        raise HTTPException(400, "messages must be a list")
    await convs.upsert(session, client_id, body.get("name") or "",
                       [m for m in msgs if isinstance(m, dict)])
    return {"ok": True}


@router.get("/conversations/{client_id}")
async def v1_get_conversation(
    client_id: str, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    from app.services import conversations as convs

    conv = await convs.get(session, client_id)
    if conv is None:
        raise HTTPException(404, "conversation not found")
    return {"client_id": conv.client_id, "name": conv.name,
            "messages": conv.messages or []}


@router.delete("/conversations/{client_id}", status_code=204)
async def v1_delete_conversation(
    client_id: str, session: AsyncSession = Depends(get_session),
) -> None:
    from app.services import conversations as convs

    await convs.remove(session, client_id)
