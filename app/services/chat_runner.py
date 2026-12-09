"""The chat pipeline that used to live inside ``POST /v1/chat/completions``.

Everything that touches a model happens here: @mention / skill resolution,
memory lookup, the orchestrator's routing probe, the provider calls
themselves, component enforcement and memory capture. The web route only
validates + bills the request; it hands this module a JSON spec:

    {"payload": {...chat request...}, "stream": bool, "conv_id": str|None,
     "user_id": int|None, "usage_ev_id": int|None, "persist": bool}

and either iterates ``stream_chat`` (SSE frames) or awaits ``complete_chat``
(one OpenAI completion). Both run inside the Celery worker via
``worker_runs`` (kinds ``chat`` / ``chat_json``) and in-process as a fallback
when the broker is unreachable - same code, same output.
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.worker_runs import register_runner

_log = logging.getLogger("nova.chat")

_REPLAY_DELAY_S = 0.012
_REPLAY_MAX_PIECES = 160
_SKILLS_REFRESH_S = 30.0
_skills_at = 0.0


def _stream_pieces(text: str) -> list[str]:
    """Split a finished reply into ~token-sized deltas, capped so a long
    answer replays in about two seconds."""
    if not text:
        return []
    size = max(8, -(-len(text) // _REPLAY_MAX_PIECES))
    return [text[i:i + size] for i in range(0, len(text), size)]


async def _settle_usage_tokens(usage_ev_id: int | None,
                               tokens_in: int, tokens_out: int) -> None:
    """Backfill real billed tokens onto the request's UsageEvent row."""
    from app.services import usage as _usage

    await _usage.settle_tokens(usage_ev_id, tokens_in, tokens_out)


def _remember(gateway, conv_id: str | None, user_text: str, reply: str,
              owner_id: int | None = None) -> None:
    """Fire-and-forget: store the turn in short-term memory, extract
    facts, and capture useful knowledge into the library."""

    from app.services import astra_memory, knowledge_capture
    from app.services.tools import _sanitize_final_text

    reply = _sanitize_final_text(reply) or ""

    knowledge_capture.schedule(
        owner_id, "chat", user_text, reply,
        title="Chat" + (f" · {conv_id}" if conv_id else ""))
    if not conv_id:
        return

    tenant = f"u{owner_id}" if owner_id is not None else astra_memory.ANON_TENANT

    async def _bg() -> None:
        await asyncio.to_thread(
            astra_memory.store_short, tenant, str(conv_id), "assistant", reply)
        await astra_memory.extract_and_store(gateway, tenant, user_text, reply)

    asyncio.create_task(_bg())


# ------------------------------------------------------------ preparation

@dataclass
class _Ctx:
    payload: dict[str, Any]
    last_user: str
    conv_id: str | None
    user: Any
    sel_ctx: dict[str, Any]
    mention_tool_runs: list[tuple[str, str, str]]
    depth: str
    small_talk: bool
    usage_ev_id: int | None
    mem_task: asyncio.Task | None = field(default=None)

    async def apply_memory(self) -> None:
        """Await the prefetched memory block and append it to the system
        prompt. Called right before generation - never replaces the
        component contract."""
        payload = self.payload
        if self.mem_task is None or not isinstance(payload.get("messages"), list):
            return
        try:
            mem = await self.mem_task
        except Exception:
            return
        if not mem:
            return
        _append_system(payload, str(mem))


def _sys_index(payload: dict[str, Any]) -> int | None:
    return next((i for i, m in enumerate(payload["messages"])
                 if m.get("role") == "system"), None)


def _append_system(payload: dict[str, Any], block: str) -> None:
    idx = _sys_index(payload)
    if idx is not None:
        payload["messages"][idx] = dict(
            payload["messages"][idx],
            content=f"{payload['messages'][idx].get('content', '')}\n\n{block}")
    else:
        payload["messages"].insert(0, {"role": "system", "content": block})


async def _refresh_skills(session: AsyncSession) -> None:
    """Custom skills are created in the web process; the worker's in-memory
    registry must follow (cheap, rate-limited)."""
    global _skills_at
    if time.monotonic() - _skills_at < _SKILLS_REFRESH_S:
        return
    _skills_at = time.monotonic()
    try:
        from app.services.skills import load_custom_skills

        await load_custom_skills(session)
    except Exception:
        _log.debug("skill refresh failed", exc_info=True)


async def _prepare(spec: dict[str, Any], session: AsyncSession) -> _Ctx:
    from app.logging_config import new_request_id
    from app.models import User
    from app.services import artifacts as _artifacts

    new_request_id()
    payload: dict[str, Any] = spec["payload"]
    user = None
    if spec.get("user_id") is not None:
        user = await session.get(User, spec["user_id"])
    last_user = next(
        (m.get("content", "") for m in reversed(payload.get("messages") or [])
         if m.get("role") == "user" and isinstance(m.get("content"), str)),
        "",
    )
    # Stamp request context EARLY: mention-executed tools (@tool:db_query)
    # resolve per-user connector credentials from this contextvar, so it
    # must exist before the mention block runs them.
    _artifacts.set_context(
        source="chat", owner_id=user.id if user else None,
        conversation_id=payload.get("conversation_id"))
    await _refresh_skills(session)
    # @mentions in the last user message: @agent adopts that agent's persona
    # and model, @skill grafts the skill's instruction block, and
    # @tool <text> runs immediately with its result injected as context.
    # These prepend to messages BEFORE the structured contract is merged -
    # the contract stays first.
    sel_ctx: dict[str, Any] = {"agent": [], "skills": [], "tools": [],
                               "auto": False}
    mention_tool_runs: list[tuple[str, str, str]] = []
    if isinstance(payload.get("messages"), list) and "@" in last_user:
        try:
            from app.services import mentions as _mentions

            mres = await _mentions.resolve(session, last_user)
            prepend: list[dict[str, str]] = []
            if mres.agents:
                a = mres.agents[0]
                if a.model and str(payload.get("model") or "auto") in ("", "auto"):
                    payload["model"] = a.model
                if a.temperature is not None:
                    payload.setdefault("temperature", a.temperature)
                if a.max_tokens is not None:
                    payload.setdefault("max_tokens", a.max_tokens)
                if a.system_prompt:
                    prepend.append({"role": "system", "content":
                        f"## AGENT PERSONA: {a.name}\n{a.system_prompt}"})
                sel_ctx["agent"].append(a.name)
            if mres.skills:
                from app.services import skills as _skills_mod

                prepend.append({"role": "system", "content":
                    _skills_mod.attach_instructions("", mres.skills)})
                sel_ctx["skills"] += mres.skills
            for tname, arg in mres.tools:
                out = await _mentions.run_tool_for(tname, arg)
                prepend.append({"role": "system", "content":
                    f"## TOOL RESULT - @{tname}\n{out}\n"
                    "Use this tool output to answer the user's request."})
                sel_ctx["tools"].append(tname)
                mention_tool_runs.append((tname, arg, out))
            if prepend:
                payload["messages"] = prepend + payload["messages"]
        except Exception:
            pass  # mention failures never block the message itself
    # No explicit @mention - auto-load skills/tools that clearly match the
    # query (the model still chooses whether to invoke the suggested tools).
    if isinstance(payload.get("messages"), list) \
            and not sel_ctx["agent"] and not sel_ctx["skills"] \
            and not sel_ctx["tools"]:
        try:
            from app.services import mentions as _mentions
            from app.services import skills as _skills_mod

            auto = _mentions.auto_select(last_user)
            if auto["skills"]:
                payload["messages"] = [{
                    "role": "system",
                    "content": _skills_mod.attach_instructions(
                        "", auto["skills"]),
                }] + payload["messages"]
                sel_ctx["skills"] += auto["skills"]
            sel_ctx["tools"] += auto["tools"]
            sel_ctx["auto"] = True
        except Exception:
            pass
    # Small talk ("hi", "thanks") can never produce components - skip the
    # ~3k-token catalog entirely and use a compact conversational prompt.
    from app.services.intent import is_small_talk

    from app.services.component_enforce import ALWAYS_COMPONENTS

    small_talk = (bool(payload.get("nova_structured", True)) and not ALWAYS_COMPONENTS
                  and is_small_talk(last_user))
    # Requested depth/effort (Devin-style): quick → concise + skip the
    # tool-gate probe, deep → thorough. Never forwarded upstream.
    depth = str(payload.pop("depth", "auto") or "auto").lower()
    if depth not in ("auto", "quick", "standard", "deep"):
        depth = "auto"
    # Inject the structured-output system prompt so responses are always
    # structured envelopes (unless the caller explicitly opts out via the
    # `nova_structured: false` extra field).
    if payload.get("nova_structured", True) and isinstance(payload.get("messages"), list):
        if small_talk:
            from app.response_protocol import conversational_system_prompt

            struct_prompt = conversational_system_prompt()
        else:
            from app.response_protocol import structured_system_prompt

            struct_prompt = structured_system_prompt()
        sys_idx = _sys_index(payload)
        if sys_idx is not None:
            # Component contract goes FIRST so provider-agnostic output rules
            # are not diluted by persona/agent instructions.
            payload["messages"][sys_idx] = dict(
                payload["messages"][sys_idx],
                content=f"{struct_prompt}\n\n{payload['messages'][sys_idx].get('content', '')}",
            )
        else:
            payload["messages"].insert(0, {"role": "system", "content": struct_prompt})
    conv_id = payload.pop("conversation_id", None)
    conv_id = str(conv_id) if conv_id else None
    ctx = _Ctx(payload=payload, last_user=last_user, conv_id=conv_id,
               user=user, sel_ctx=sel_ctx, mention_tool_runs=mention_tool_runs,
               depth=depth, small_talk=small_talk,
               usage_ev_id=spec.get("usage_ev_id"))
    # The request's reads are done: end the transaction so this run does not
    # pin a pooled DB connection for the whole generation.
    await session.commit()
    try:
        from app.services import astra_memory
        from app.services.agents import get_memory_text

        # astrapy calls are synchronous HTTP - fire them off-thread so a
        # slow Astra round-trip never blocks the event loop.
        asyncio.ensure_future(
            asyncio.to_thread(astra_memory.ensure_collections))
        tenant = astra_memory.tenant_key(user)
        if last_user and conv_id:
            asyncio.ensure_future(asyncio.to_thread(
                astra_memory.store_short, tenant, conv_id, "user", last_user))
        # Memory retrieval overlaps the routing probe + prompt building.
        ctx.mem_task = asyncio.ensure_future(
            get_memory_text(last_user, conv_id, user=user))
    except Exception:
        ctx.mem_task = None
    # User-defined custom instructions (Settings page) - appended to the
    # system prompt so they shape every chat answer. Never replaces the
    # component contract; failure to load leaves chat unaffected.
    try:
        from app.models import Setting

        row = (
            await session.execute(
                select(Setting).where(Setting.key == "custom_instructions")
            )
        ).scalar_one_or_none()
        custom = (row.value if row else "").strip()
        if custom and isinstance(payload.get("messages"), list):
            _append_system(payload, f"## USER CUSTOM INSTRUCTIONS\n{custom}")
        await session.commit()
    except Exception:
        pass
    # Depth directive appended to the system prompt so every path (direct,
    # tools, research) honors the chosen effort level.
    if depth != "auto" and not small_talk and isinstance(payload.get("messages"), list):
        note = (
            "## DEPTH\nThe user chose QUICK depth: answer concisely and "
            "directly - no preamble, minimal elaboration."
            if depth == "quick" else
            "## DEPTH\nThe user chose DEEP depth: be thorough - cover "
            "nuances, trade-offs, edge cases and sources; use rich components."
            if depth == "deep" else
            "## DEPTH\nThe user chose STANDARD depth: a clear, complete but "
            "not exhaustive answer."
        )
        _append_system(payload, note)
    # One-line reminder as the LAST message for weaker models (the full
    # contract is at the start of the system prompt; this keeps components
    # salient at the point of generation).
    if (payload.get("nova_structured", True) and not small_talk
            and isinstance(payload.get("messages"), list)):
        from app.services.component_enforce import COMPONENT_REMINDER

        payload["messages"] = list(payload["messages"]) + [
            {"role": "system", "content": COMPONENT_REMINDER}
        ]
    return ctx


# ------------------------------------------------------------ non-stream

async def complete_chat(spec: dict[str, Any], gateway: Any) -> dict[str, Any]:
    """Non-streaming completion. Returns ``{"status", "body", "headers"}``."""
    from app.db import get_session_factory
    from app.gateway import GatewayExhausted
    from app.services.model_policy import chat_or_auto

    async with get_session_factory()() as session:
        ctx = await _prepare(spec, session)
        payload = ctx.payload
        try:
            await ctx.apply_memory()
            result, provider, key, model = await chat_or_auto(
                gateway, session, payload)
            if payload.get("nova_structured", True):
                from app.services.component_enforce import enforce_components

                result, _comp_metrics = await enforce_components(
                    gateway, session, payload, result,
                    provider=provider.name, model=model,
                )
            if ctx.last_user:
                reply = ""
                for c in (result or {}).get("choices", []):
                    reply += ((c.get("message") or {}).get("content")) or ""
                _remember(gateway, ctx.conv_id, ctx.last_user, reply,
                          owner_id=ctx.user.id if ctx.user else None)
        except GatewayExhausted as e:
            return {"status": e.last_status or 503,
                    "body": {"error": {"message": str(e),
                                       "type": "gateway_exhausted",
                                       "code": e.last_status or 503}},
                    "headers": {}}
        finally:
            if ctx.mem_task is not None and not ctx.mem_task.done():
                ctx.mem_task.cancel()
        u = (result or {}).get("usage") or {}
        await _settle_usage_tokens(
            ctx.usage_ev_id,
            int(u.get("prompt_tokens") or 0),
            int(u.get("completion_tokens") or 0))
        return {"status": 200, "body": result,
                "headers": {"X-Gateway-Provider": provider.name,
                            "X-Gateway-Key-Label": key.label,
                            "X-Gateway-Model": model}}


# ---------------------------------------------------------------- stream

async def stream_chat(spec: dict[str, Any], gateway: Any) -> AsyncIterator[bytes]:
    """Yield the SSE frames of one chat generation."""
    from app.db import get_session_factory

    async with get_session_factory()() as session:
        ctx = await _prepare(spec, session)
        try:
            async for frame in _stream(ctx, session, gateway):
                yield frame
        finally:
            if ctx.mem_task is not None and not ctx.mem_task.done():
                ctx.mem_task.cancel()


async def _stream(ctx: _Ctx, session: AsyncSession,
                  gateway: Any) -> AsyncIterator[bytes]:
    from app.services.model_policy import chat_or_auto, chat_stream_or_auto
    from app.services.reliable import answer_or_last_resort

    payload = ctx.payload
    last_user = ctx.last_user
    conv_id = ctx.conv_id
    sel_ctx = ctx.sel_ctx
    owner_id = ctx.user.id if ctx.user else None
    usage_ev_id = ctx.usage_ev_id
    depth = ctx.depth

    events: asyncio.Queue[dict] = asyncio.Queue()
    # Token metering: the gateway emits {"event": "usage", tokens_in/out}
    # per upstream call - accumulate them here and settle the UsageEvent
    # row when the run finishes so credits/requests actually decrement.
    _tokens = {"in": 0, "out": 0}

    def metered_emit(ev: dict) -> None:
        if isinstance(ev, dict) and ev.get("event") == "usage":
            _tokens["in"] += int(ev.get("tokens_in") or 0)
            _tokens["out"] += int(ev.get("tokens_out") or 0)
        events.put_nowait(ev)

    # Announce the resolved/auto-selected agent, skills and tools in the
    # activity panel before the run starts.
    if sel_ctx["agent"] or sel_ctx["skills"] or sel_ctx["tools"]:
        bits = []
        if sel_ctx["agent"]:
            bits.append("@" + sel_ctx["agent"][0])
        if sel_ctx["skills"]:
            bits.append("skills: " + ", ".join(sel_ctx["skills"]))
        if sel_ctx["tools"]:
            bits.append("tools: " + ", ".join(sel_ctx["tools"]))
        events.put_nowait({
            "event": "route", "kind": "decide", "status": "done",
            "level": "normal", "actor": "auto-select",
            "title": ("Auto-selected - " if sel_ctx["auto"] else "Using ")
                     + " · ".join(bits)})
    # Mention-executed tools ran before the queue existed - log them as
    # real tool steps so the run's tool counter and timeline stay honest.
    for _tn, _arg, _out in ctx.mention_tool_runs:
        events.put_nowait({
            "event": "tool", "tool": _tn, "args": _arg[:120],
            "ok": not _out.lower().startswith("error"),
            "result": _out[:200]})
    # `builtin_tools` (extra field): run the server-side tool-call loop
    # over the gateway's built-in tools instead of plain streaming.
    builtin = payload.pop("builtin_tools", None)
    # Orchestrator: one routing step decides direct / tool-loop /
    # deep-research. Greetings skip tools; deep multi-source questions
    # fan out to the research pipeline.
    route = "direct"
    if builtin:
        try:
            from app.services.orchestrator import route_message

            route = await route_message(
                gateway, session,
                {**payload, "builtin_tools": True, "depth": depth},
                last_user=last_user,
                history=payload.get("messages") or [],
            )
        except Exception:
            route = "tools"

    # Routing decision is done - fold the prefetched memory into the
    # payload before whichever generation path runs.
    await ctx.apply_memory()

    async def _open():
        try:
            return await chat_stream_or_auto(
                gateway, session, payload, metered_emit
            )
        except Exception as e:  # surfaced as an SSE error below
            return e

    async def _tool_run():
        """Builtin tools via a native pydantic-ai agent run.

        Pinned → auto failover + the failover note live inside
        ``chat_or_auto`` in the model adapter; the result is wrapped
        back into the OpenAI completion shape the route consumes.
        """
        from app.agents.deps import AgentDeps
        from app.agents.factory import build_simple_agent
        from app.services.agents import _to_model_history
        from app.services.tools import _with_tool_policy

        try:
            msgs = _with_tool_policy(
                list(payload.get("messages") or []))
            system = ""
            rest: list[dict[str, Any]] = []
            for m in msgs:
                if m.get("role") == "system":
                    system += ("\n\n" if system else "") \
                        + str(m.get("content") or "")
                else:
                    rest.append(m)
            prompt = ""
            for i in range(len(rest) - 1, -1, -1):
                if rest[i].get("role") == "user":
                    prompt = str(rest[i].get("content") or "")
                    del rest[i]
                    break
            deps = AgentDeps(gateway, emit=metered_emit,
                             max_tool_calls=12)
            # The UI's boolean builtin_tools flag requests the platform's
            # native toolset, not every user-specific connector. In
            # particular, never expose Tavily/GitHub/Slack/etc. unless the
            # caller explicitly selected a connector tool by name.
            names = builtin if isinstance(builtin, list) else [
                "web_search", "exa_search", "http_get", "calculator",
                "get_datetime", "python_exec", "wikipedia", "weather",
                "currency_convert", "rss_feed", "text_transform",
                "generate_image", "generate_audio", "qr_code",
            ]
            agent = build_simple_agent(
                str(payload.get("model") or "auto"), system, deps,
                tools=names,
                temperature=payload.get("temperature"))
            result = await agent.run(
                prompt, deps=deps,
                message_history=_to_model_history(rest))
            text = result.output if isinstance(result.output, str) \
                else ""
            return {"choices": [{"message": {
                "role": "assistant", "content": text}}]}
        except Exception as e:
            if "output retries" in str(e).lower():
                # pydantic-ai rejected an empty reply after its native
                # retries - surface an empty completion so the route's
                # "asking again without tools" fallback still engages.
                return {"choices": [{"message": {
                    "role": "assistant", "content": ""}}]}
            return e

    async def _research_run():
        from app.services.research import run_research

        try:
            return await run_research(
                gateway, session, payload.get("messages") or [],
                model=str(payload.get("model") or "auto"),
                conversation_id=conv_id,
                on_event=metered_emit,
            )
        except Exception as e:
            return e

    async def _orch_run():
        from app.services.orchestrator import run_orchestrated

        try:
            return await run_orchestrated(
                gateway, session, last_user or "",
                payload=payload,
                history=payload.get("messages") or [],
                emit=metered_emit,
            )
        except Exception as e:
            return e

    if route == "research":
        task = asyncio.create_task(_research_run())
    elif route == "orchestrate":
        task = asyncio.create_task(_orch_run())
    elif route == "tools":
        task = asyncio.create_task(_tool_run())
    else:
        task = asyncio.create_task(_open())

    def _meta(ev: dict) -> bytes:
        chunk = {
            "id": "nova-activity",
            "object": "chat.completion.chunk",
            "choices": [],
            "nova": ev,
        }
        return f"data: {_json.dumps(chunk)}\n\n".encode()

    async def _awaiting(coro, box: dict):
        """Run ``coro`` while forwarding activity events and SSE
        heartbeats, so proxies (Cloudflare cuts idle streams at ~100s)
        keep the connection open during a long fallback sweep."""
        t = asyncio.create_task(coro)
        idle = 0.0
        while not (t.done() and events.empty()):
            try:
                ev = await asyncio.wait_for(events.get(), timeout=0.25)
            except (asyncio.TimeoutError, TimeoutError):
                idle += 0.25
                if idle >= 10:
                    idle = 0.0
                    yield b": keepalive\n\n"
                continue
            idle = 0.0
            yield _meta(ev)
        box["v"] = t.result()

    async def _gen() -> AsyncIterator[bytes]:
        while not (task.done() and events.empty()):
            try:
                ev = await asyncio.wait_for(events.get(), timeout=0.1)
            except (asyncio.TimeoutError, TimeoutError):
                continue
            yield _meta(ev)
        res = task.result()
        if route == "orchestrate":
            if isinstance(res, Exception) or res is None:
                failures = [str(res)[:200]] if isinstance(res, Exception) \
                    else ["No orchestration result was returned"]
                degraded = True
                _box: dict = {}
                async for _c in _awaiting(answer_or_last_resort(
                        gateway, payload.get("messages") or [], last_user,
                        emit=metered_emit, failures=failures), _box):
                    yield _c
                answer, _rescued = _box["v"]
                if _rescued:
                    failures = []
                trace: list[dict] = []
            else:
                meta = getattr(res, "meta", {}) or {}
                answer = getattr(res, "answer", "")
                if not answer:
                    _box = {}
                    async for _c in _awaiting(answer_or_last_resort(
                            gateway, payload.get("messages") or [], last_user,
                            emit=metered_emit,
                            failures=[str(f) for f in meta.get("failures", [])]),
                            _box):
                        yield _c
                    answer, _r = _box["v"]
                trace = getattr(res, "trace", [])
                failures = [str(f)[:200] for f in meta.get("failures", []) if f]
                degraded = bool(getattr(res, "degraded", False) or failures)
            if payload.get("nova_structured", True) and answer:
                from app.services.component_enforce import enforce_components
                from app.services.tools import _sanitize_final_text

                clean = _sanitize_final_text(answer) or answer
                fake = {"choices": [{"message": {
                    "role": "assistant", "content": clean}}]}
                fake, _m = await enforce_components(
                    gateway, session, payload, fake)
                answer = fake["choices"][0]["message"]["content"]
            event = "degraded" if degraded else "orchestration_done"
            text = ("Orchestration completed with partial results"
                    if degraded else "Orchestration complete")
            yield _meta({"event": event,
                         "text": f"{text} ({getattr(res, 'intent', '?')})",
                         "degraded": degraded,
                         "detail": "; ".join(failures[:5]),
                         "failures": failures[:5],
                         "trace": trace,
                         "steps": [{"expert": s.expert, "ok": s.ok}
                                   for s in getattr(res, "steps", [])]})
            if last_user:
                _remember(gateway, conv_id, last_user, answer,
                          owner_id=owner_id)
            for piece in _stream_pieces(answer):
                chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                yield f"data: {_json.dumps(chunk)}\n\n".encode()
                await asyncio.sleep(_REPLAY_DELAY_S)
            chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return
        if route == "research":
            if isinstance(res, Exception) or res is None:
                _box = {}
                async for _c in _awaiting(answer_or_last_resort(
                        gateway, payload.get("messages") or [], last_user,
                        emit=metered_emit, failures=[str(res)[:200]]), _box):
                    yield _c
                answer, _rescued = _box["v"]
                while not events.empty():
                    yield _meta(events.get_nowait())
                yield _meta({"event": "research_done",
                             "text": ("Research unavailable - answered directly"
                                      if _rescued else
                                      "Research failed - partial answer")})
                for piece in _stream_pieces(answer):
                    chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                    yield f"data: {_json.dumps(chunk)}\n\n".encode()
                    await asyncio.sleep(_REPLAY_DELAY_S)
                chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                return
            answer = getattr(res, "answer", None) or ""
            if payload.get("nova_structured", True) and answer:
                from app.services.component_enforce import enforce_components
                from app.services.tools import _sanitize_final_text

                clean = _sanitize_final_text(answer) or answer
                fake = {"choices": [{"message": {"role": "assistant", "content": clean}}]}
                fake, _m = await enforce_components(
                    gateway, session, payload, fake,
                    model=str(getattr(res, "model", "") or ""),
                )
                answer = fake["choices"][0]["message"]["content"]
            if last_user:
                _remember(gateway, conv_id, last_user, answer,
                          owner_id=owner_id)
            yield _meta({"event": "research_done",
                         "text": f"Research complete ({getattr(res, 'depth', '?')})"})
            for piece in _stream_pieces(answer):
                chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                yield f"data: {_json.dumps(chunk)}\n\n".encode()
                await asyncio.sleep(_REPLAY_DELAY_S)
            chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return
        if route == "tools":
            if isinstance(res, Exception) or not isinstance(res, dict):
                _box = {}
                async for _c in _awaiting(answer_or_last_resort(
                        gateway, payload.get("messages") or [], last_user,
                        emit=metered_emit, failures=[str(res)[:200]]), _box):
                    yield _c
                answer, _rescued = _box["v"]
                while not events.empty():
                    yield _meta(events.get_nowait())
                yield _meta({"event": "warn",
                             "text": ("Tools unavailable - answered directly"
                                      if _rescued else
                                      "Tool run failed - partial answer")})
                for piece in _stream_pieces(answer):
                    chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                    yield f"data: {_json.dumps(chunk)}\n\n".encode()
                    await asyncio.sleep(_REPLAY_DELAY_S)
                chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                return
            if payload.get("nova_structured", True):
                from app.services.component_enforce import enforce_components

                res, _comp_metrics = await enforce_components(
                    gateway, session, payload, res,
                    model=str(res.get("model") or ""),
                )
            text = ""
            for c in res.get("choices", []):
                text += (c.get("message") or {}).get("content") or ""
            from app.services.tools import _sanitize_final_text as _sft
            if not (_sft(text) or "").strip():
                # Free models sometimes end a tool loop with no content
                # (only tool calls). One plain, tool-free completion is
                # far better than an empty bubble.
                yield _meta({"event": "retry",
                             "text": "Model returned no answer - asking again without tools"})
                try:
                    plain, *_ = await chat_or_auto(
                        gateway, session, {**payload, "stream": False},
                        metered_emit)
                    text = "".join(
                        (c.get("message") or {}).get("content") or ""
                        for c in plain.get("choices", []))
                except Exception as e:
                    yield _meta({"event": "error",
                                 "text": f"Retry failed: {str(e)[:120]}"})
                if not (_sft(text) or "").strip():
                    _box = {}
                    async for _c in _awaiting(answer_or_last_resort(
                            gateway, payload.get("messages") or [], last_user,
                            emit=metered_emit,
                            failures=["Every model returned an empty answer"]),
                            _box):
                        yield _c
                    text, _r = _box["v"]
                while not events.empty():
                    yield _meta(events.get_nowait())
            if last_user:
                _remember(gateway, conv_id, last_user, text,
                          owner_id=owner_id)
            # The tool loop returns the answer in one piece; replay it in
            # small deltas so the UI can render progressively.
            for piece in _stream_pieces(text):
                chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                yield f"data: {_json.dumps(chunk)}\n\n".encode()
                await asyncio.sleep(_REPLAY_DELAY_S)
            chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return
        if not isinstance(res, tuple):
            _log.warning("chat stream failed to open conv=%s: %s",
                         conv_id, type(res).__name__, exc_info=res
                         if isinstance(res, BaseException) else None)
            _box = {}
            async for _c in _awaiting(answer_or_last_resort(
                    gateway, payload.get("messages") or [], last_user or "",
                    emit=metered_emit, failures=[str(res)[:200]]), _box):
                yield _c
            answer, _rescued = _box["v"]
            while not events.empty():
                yield _meta(events.get_nowait())
            if _rescued and last_user:
                _remember(gateway, conv_id, last_user, answer,
                          owner_id=owner_id)
            for piece in _stream_pieces(answer):
                chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                yield f"data: {_json.dumps(chunk)}\n\n".encode()
                await asyncio.sleep(_REPLAY_DELAY_S)
            chunk = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {_json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return
        stream, provider, key, model = res
        yield _meta({
            "event": "connected",
            "text": f"Connected via {provider.name} · {key.label} · {model}",
            "provider": provider.name,
            "key_label": key.label,
            "model": model,
        })
        reply = ""
        structured = payload.get("nova_structured", True)
        async for chunk in stream:
            try:
                for part in chunk.split(b"data: "):
                    part = part.strip()
                    if not part or part == b"[DONE]":
                        continue
                    for ch in _json.loads(part).get("choices", []):
                        reply += (ch.get("delta") or {}).get("content") or ""
            except Exception:
                pass
            if structured:
                # Hold [DONE] back: enforcement may replace the reply.
                chunk = chunk.replace(b"data: [DONE]\n\n", b"").replace(b"data: [DONE]", b"")
                if not chunk.strip():
                    continue
            yield chunk
            # Meta events (e.g. per-call usage) emitted while streaming -
            # the main drain loop above already exited once `task` was done.
            while not events.empty():
                yield _meta(events.get_nowait())
        while not events.empty():
            yield _meta(events.get_nowait())
        from app.services.tools import _sanitize_final_text as _sft
        if not (_sft(reply) or "").strip():
            # The stream finished without any visible text (e.g. a thinking
            # model that only produced hidden reasoning). Never leave an
            # empty bubble: answer through the fallback chain instead.
            yield _meta({"event": "retry",
                         "text": f"{model} returned an empty answer - "
                                 "trying other models"})
            _box = {}
            async for _c in _awaiting(answer_or_last_resort(
                    gateway, payload.get("messages") or [], last_user or "",
                    emit=metered_emit,
                    failures=[f"{model} returned an empty answer"]), _box):
                yield _c
            reply, _rescued = _box["v"]
            while not events.empty():
                yield _meta(events.get_nowait())
            if structured:
                yield _meta({"event": "replace_content", "content": reply})
            else:
                for piece in _stream_pieces(reply):
                    chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
                    yield f"data: {_json.dumps(chunk)}\n\n".encode()
                    await asyncio.sleep(_REPLAY_DELAY_S)
            if last_user and _rescued:
                _remember(gateway, conv_id, last_user, reply,
                          owner_id=owner_id)
            yield b"data: [DONE]\n\n"
            return
        if structured:
            # Tokens were already shown, so enforcement here swaps the
            # finished message via a replace_content event.
            from app.services.component_enforce import enforce_components
            from app.services.tools import _sanitize_final_text

            clean = _sanitize_final_text(reply) or reply
            fake = {"choices": [{"message": {"role": "assistant", "content": clean}}]}
            fake, _m = await enforce_components(
                gateway, session, payload, fake,
                provider=provider.name, model=model,
            )
            fixed = fake["choices"][0]["message"]["content"]
            if fixed != reply:
                reply = fixed
                yield _meta({"event": "replace_content", "content": fixed})
            yield b"data: [DONE]\n\n"
        if last_user:
            _remember(gateway, conv_id, last_user, reply,
                      owner_id=owner_id)

    try:
        async for chunk in _gen():
            yield chunk
    finally:
        if not task.done():
            task.cancel()
        await _settle_usage_tokens(
            usage_ev_id, _tokens["in"], _tokens["out"])


# ---------------------------------------------------------- worker kinds

_gateway_override: Any = None


def set_gateway(gw: Any) -> None:
    """Tests / embedding: force the gateway the worker kinds use."""
    global _gateway_override
    _gateway_override = gw


def _worker_gateway() -> Any:
    if _gateway_override is not None:
        return _gateway_override
    from app.celery_app import get_gateway

    return get_gateway()


@register_runner("chat")
async def _run_chat(spec: dict[str, Any]) -> AsyncIterator[bytes]:
    async for frame in stream_chat(spec, _worker_gateway()):
        yield frame


@register_runner("chat_json")
async def _run_chat_json(spec: dict[str, Any]) -> AsyncIterator[bytes]:
    out = await complete_chat(spec, _worker_gateway())
    yield _json.dumps(out).encode()
