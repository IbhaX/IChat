"""Reliability layer — bounded retries, graceful degradation, last resort.

The mission-critical guarantee: every request terminates in a controlled,
user-readable state. ``reliable_call`` wraps a gateway call with bounded
retries and exponential backoff; ``last_resort_answer`` builds an honest
partial response when everything else failed. Neither fabricates results.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass
class CallResult:
    """Outcome of a reliable gateway call."""

    text: str
    model: str = ""
    provider: str = ""
    attempts: int = 0
    degraded: bool = False
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.text.strip()) and self.error is None


def text_of(content: Any) -> str:
    """Extract text from an OpenAI message content field (str or parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict) and p.get("type") in ("text", "output_text"):
                out.append(str(p.get("text") or ""))
            elif isinstance(p, str):
                out.append(p)
        return "".join(out)
    return ""


def completion_text(result: dict[str, Any]) -> str:
    """Concatenate text across choices of a chat completion result."""
    out = []
    for c in (result or {}).get("choices") or []:
        out.append(text_of((c.get("message") or {}).get("content")))
    return "".join(out)


async def reliable_call(
    call: Callable[[], Awaitable[dict[str, Any]]],
    *,
    retries: int = 1,
    backoff_base_s: float = 1.5,
    emit: Callable[[dict[str, Any]], None] | None = None,
    label: str = "call",
) -> CallResult:
    """Run ``call()`` with bounded retries + exponential backoff.

    ``call`` is a zero-arg coroutine returning an OpenAI-style completion
    dict (the caller closes over gateway/session/payload). Retries happen
    only on exceptions or empty completions — a valid answer returns
    immediately. Never raises.
    """
    emit = emit or (lambda ev: None)
    last_err: str | None = None
    for attempt in range(1, retries + 2):
        try:
            result = await call()
            text = completion_text(result)
            if text.strip():
                return CallResult(
                    text=text,
                    model=str(result.get("model") or ""),
                    attempts=attempt,
                    usage=result.get("usage") or {},
                )
            last_err = "empty completion"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            last_err = str(e)[:200]
        if attempt <= retries:
            wait = backoff_base_s * (2 ** (attempt - 1))
            emit({"event": "retry",
                  "text": f"{label} attempt {attempt} failed "
                          f"({last_err or 'empty'}) — retrying in {wait:.0f}s"})
            await asyncio.sleep(wait)
    emit({"event": "fail",
          "text": f"{label} failed after {retries + 1} attempt(s)"
                  + (f" — {last_err}" if last_err else "")})
    return CallResult(text="", attempts=retries + 1,
                      degraded=True, error=last_err)


_INTERNAL_ERROR_MARKERS: tuple[tuple[str, str], ...] = (
    ("database is locked", "The server was busy saving another request. Please try again."),
    ("sqlalchemy", "A temporary storage error interrupted the request. Please try again."),
    ("sqlite3", "A temporary storage error interrupted the request. Please try again."),
    ("traceback", "An internal error interrupted the request. Please try again."),
)


def user_facing_error(err: object) -> str:
    """Plain-language failure text: never leak SQL, stack traces or
    internals to end users (they are logged server-side instead)."""
    text = str(err or "").strip()
    low = text.lower()
    for marker, friendly in _INTERNAL_ERROR_MARKERS:
        if marker in low:
            return friendly
    return text.splitlines()[0][:200] if text else "Unknown error."


def last_resort_answer(
    question: str,
    *,
    failures: list[str] | None = None,
    partials: list[str] | None = None,
    missing: list[str] | None = None,
) -> str:
    """An honest terminal answer when execution could not complete.

    States what was completed, what failed, and what remains unavailable —
    never fabricates content to satisfy the response guarantee.
    """
    parts = [
        "I wasn't able to produce a complete answer to this request.",
        "",
    ]
    if partials:
        parts.append("**What I could determine:**")
        for p in partials[:5]:
            parts.append(f"- {p.strip()[:400]}")
        parts.append("")
    if failures:
        parts.append("**What went wrong:**")
        for f in dict.fromkeys(user_facing_error(f) for f in failures[:5]):
            parts.append(f"- {f}")
        parts.append("")
    if missing:
        parts.append("**What remains unavailable:**")
        for m in missing[:5]:
            parts.append(f"- {m}")
        parts.append("")
    parts.append(
        "**To retry effectively:** rephrase the question, pick a specific "
        "model from the picker instead of `auto`, or try again shortly — "
        "transient provider limits usually clear within a minute."
    )
    return "\n".join(parts)


# ---------------------------------------------------------------- rescue

_RESCUE_MODELS: tuple[str, ...] = ("auto:paid", "auto")


def _plain_messages(messages: list[dict[str, Any]] | None,
                    question: str = "") -> list[dict[str, Any]]:
    """Tool-free copy of a conversation: first system prompt plus the last
    turns as plain text. Tool calls/results are dropped so any provider —
    including ones without tool support — can answer."""
    out: list[dict[str, Any]] = []
    system = ""
    turns: list[dict[str, Any]] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        text = text_of(m.get("content")).strip()
        if role == "system":
            if not system and text:
                system = text[:6000]
        elif role in ("user", "assistant") and text:
            turns.append({"role": role, "content": text[:8000]})
    if system:
        out.append({"role": "system", "content": system})
    out.extend(turns[-10:])
    if question and not any(t["role"] == "user" for t in out):
        out.append({"role": "user", "content": question[:8000]})
    while out and out[-1]["role"] == "assistant":
        out.pop()                     # must end on the user's turn
    return out


async def rescue_answer(
    gateway: Any,
    messages: list[dict[str, Any]] | None,
    *,
    question: str = "",
    emit: Callable[[dict[str, Any]], None] | None = None,
    session: Any | None = None,
) -> str:
    """Last-chance plain completion so the user still gets an answer.

    Tries paid providers, then the full auto sweep (free tiers), then the
    full sweep again with every key cooldown released. Uses its own DB
    session unless one is given — the caller's may be in a failed state.
    Returns the answer text, or "" when truly nothing could respond.
    Never raises (except cancellation).
    """
    emit = emit or (lambda ev: None)
    plain = _plain_messages(messages, question)
    if not plain:
        return ""
    emit({"event": "retry",
          "text": "No answer yet — trying every available model directly"})

    async def _run(s: Any) -> str:
        for rnd in range(2):
            for model in _RESCUE_MODELS:
                if rnd and model != "auto":
                    continue
                try:
                    resp, *_ = await gateway.chat(
                        s, {"model": model, "messages": plain,
                            "stream": False, "max_tokens": 2048},
                        on_event=emit)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # exhausted / no paid route / error
                    emit({"event": "note",
                          "text": f"Fallback {model}: {user_facing_error(e)[:120]}"})
                    try:
                        await s.rollback()
                    except Exception:
                        pass
                    continue
                text = completion_text(resp).strip()
                if text:
                    return text
            if rnd == 0:
                release = getattr(gateway, "_release_cooldowns", None)
                if release is not None:
                    try:
                        await release(s)
                    except Exception:
                        pass
                await asyncio.sleep(2)
        return ""

    try:
        if session is not None:
            return await _run(session)
        from app.db import get_session_factory
        async with get_session_factory()() as s:
            return await _run(s)
    except asyncio.CancelledError:
        raise
    except Exception:
        return ""


async def answer_or_last_resort(
    gateway: Any,
    messages: list[dict[str, Any]] | None,
    question: str,
    *,
    emit: Callable[[dict[str, Any]], None] | None = None,
    session: Any | None = None,
    **last_resort_kw: Any,
) -> tuple[str, bool]:
    """(answer, rescued). Rescue via :func:`rescue_answer`; only when every
    model failed fall back to the honest :func:`last_resort_answer`."""
    text = await rescue_answer(gateway, messages, question=question,
                               emit=emit, session=session)
    if text:
        return text, True
    return last_resort_answer(question, **last_resort_kw), False
