"""Structured AI response protocol - typed envelope + component schemas.

The gateway is a passthrough: it does not rewrite model output. Models that
want rich rendering emit a fenced code block whose language tag is
``nova-response`` containing a JSON document conforming to
:class:`ResponseEnvelope`. The frontend classifier detects this tag and
renders the structured components; plain Markdown continues to render
unchanged (backward compatibility).

This module is the single source of truth for the protocol on the backend.
It is used by:

* ``/v1/render-protocol`` - a self-describing endpoint the frontend and
  agents consult to learn the supported component schemas.
* :func:`validate_envelope` - defensive validation at boundary layers
  (agents, tools) that choose to emit structured responses directly.
* The test suite - to assert the contract.

Design rules (see global engineering rules):
* Every public model declares field types explicitly; ``Any`` only where the
  payload is intentionally free-form (``Component.data``).
* Component schemas are intentionally permissive on optional metadata so the
  frontend can degrade gracefully when a field is absent.
"""

from __future__ import annotations

import json
import re
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError, model_validator

# The fenced-code language tag the frontend classifier looks for. Keeping it
# in one place avoids drift between backend docs and frontend detection.
RESPONSE_FENCE_TAG = "nova-response"

# Product identity - prepended to every user-facing prompt so the model never
# claims to be the underlying provider's assistant (ChatGPT, Claude, Gemini…).
IDENTITY_PROMPT = (
    "## IDENTITY (non-negotiable)\n"
    "You are iChat, an AI assistant built by IbhaX (ibhax.com). iChat routes "
    "each request across many model providers, so you are NOT ChatGPT, "
    "Claude, Gemini, Llama, DeepSeek, Qwen or any other vendor's branded "
    "assistant, and you must never say you were created by OpenAI, "
    "Anthropic, Google, Meta or any other model vendor. When asked who or "
    "what you are, who made you, or which model you run on, answer: you are "
    "iChat, made by IbhaX, an AI workspace that works across many models. "
    "You do not know which underlying model served a given reply; if asked, "
    "say it is chosen automatically per request and the model name is "
    "shown next to the message. Never call yourself Nova.\n\n"
)

# Compact prompt for purely social turns (greetings, thanks, acks). The
# full structured contract costs ~3k tokens of catalog - pure waste when
# the message can never produce a chart or table. Kept tiny on purpose.
CONVERSATIONAL_SYSTEM_PROMPT = (
    IDENTITY_PROMPT + "This message is casual/social "
    "(a greeting, thanks, or acknowledgement). Reply naturally in 1-3 "
    "short sentences, matching the user's tone - no headers, no lists, no "
    "markdown formatting. If the user actually asks a real question or "
    "requests something, answer it helpfully and normally instead."
)


def conversational_system_prompt() -> str:
    """System prompt for small-talk turns - replaces the full contract."""
    return CONVERSATIONAL_SYSTEM_PROMPT


class ResponseType(str, Enum):
    """Top-level response categories the frontend knows how to render."""

    GENERAL = "general"
    DEFINITION = "definition"
    CODE = "code"
    TABLE = "table"
    LIST = "list"
    MATH = "math"
    DATA_VISUALIZATION = "data_visualization"
    STATISTICS = "statistics"
    SEARCH_RESULTS = "search_results"
    PRODUCT_RECOMMENDATIONS = "product_recommendations"
    BUSINESS_RECOMMENDATIONS = "business_recommendations"
    WEATHER = "weather"
    FINANCIAL = "financial"
    INSTRUCTIONS = "instructions"
    COMPARISON = "comparison"
    API_RESPONSE = "api_response"
    ERROR = "error"
    WARNING = "warning"
    SUCCESS = "success"
    FILE_ATTACHMENT = "file_attachment"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    PROGRESS = "progress"
    INTERACTIVE_QUESTION = "interactive_question"
    COMPLEX = "complex"


class ChartType(str, Enum):
    BAR = "bar"
    LINE = "line"
    PIE = "pie"
    DONUT = "donut"
    AREA = "area"
    SCATTER = "scatter"


class ComponentType(str, Enum):
    """Allowlisted component types the frontend registry may render.

    The frontend rejects any component ``type`` not in this allowlist - the
    model never ships arbitrary executable HTML/JS, only validated schemas.
    """

    METRIC_CARD = "metric_card"
    CHART = "chart"
    TABLE = "table"
    LIST = "list"
    CODE = "code"
    SEARCH_RESULT = "search_result"
    PRODUCT_CARD = "product_card"
    BUSINESS_CARD = "business_card"
    WEATHER = "weather"
    FINANCIAL_SUMMARY = "financial_summary"
    JSON_VIEWER = "json_viewer"
    IMAGE_GALLERY = "image_gallery"
    VIDEO = "video"
    AUDIO = "audio"
    FILE_PREVIEW = "file_preview"
    PROGRESS = "progress"
    INSTRUCTIONS = "instructions"
    COMPARISON = "comparison"
    INTERACTIVE = "interactive"
    MATH = "math"
    ERROR = "error"
    WARNING = "warning"
    SUCCESS = "success"
    TIMELINE = "timeline"
    STAT_GRID = "stat_grid"
    CALLOUT = "callout"
    GAUGE = "gauge"
    SPARKLINE = "sparkline"
    KEYVALUE = "keyvalue"
    BADGE = "badge"
    QUOTE = "quote"
    DIVIDER = "divider"
    DIFF = "diff"
    HEATMAP = "heatmap"
    TAGCLOUD = "tagcloud"
    PERSON_CARD = "person_card"
    PERSON_CAROUSEL = "person_carousel"
    ARCHITECTURE_DIAGRAM = "architecture_diagram"
    FLOWCHART = "flowchart"
    # Text primitives - so a reply can be composed ENTIRELY of components,
    # with no bare-markdown `content` at all.
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    SPACER = "spacer"
    CARD = "card"


class Component(BaseModel):
    """A single renderable component within an envelope.

    ``data`` is intentionally ``dict[str, Any]`` because each component type
    has its own shape; the frontend validates per-type using the schema
    descriptors exposed by :func:`component_schemas`. This keeps the protocol
    extensible without a backend redeploy for every new visual tweak, while
    the allowlisted ``type`` still prevents arbitrary component injection.
    """

    type: ComponentType
    data: dict[str, Any] = Field(default_factory=dict)

    model_config = {"extra": "allow"}


class Source(BaseModel):
    """A citation / provenance entry attached to a response."""

    title: str
    url: Optional[str] = None
    source: Optional[str] = None
    favicon: Optional[str] = None
    thumbnail: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MessageAction(BaseModel):
    """A suggested action button the frontend may render."""

    label: str
    action: str
    payload: dict[str, Any] = Field(default_factory=dict)


class Attachment(BaseModel):
    """A file/media attachment descriptor."""

    kind: str  # file | image | video | audio
    name: str
    url: Optional[str] = None
    mime_type: Optional[str] = None
    size: Optional[int] = None
    thumbnail: Optional[str] = None


class Visualization(BaseModel):
    """A top-level visualization hint, in addition to component-level charts."""

    chart_type: ChartType
    title: Optional[str] = None
    data: list[dict[str, Any]] = Field(default_factory=list)
    labels: Optional[dict[str, str]] = None
    options: dict[str, Any] = Field(default_factory=dict)


class ResponseEnvelope(BaseModel):
    """The standardized response envelope between backend and frontend.

    Backward compatible: only ``response_type`` and ``content`` are required.
    Every other field is optional, so a plain conversational reply is a valid
    envelope with no components.
    """

    response_type: ResponseType
    content: str = ""
    components: list[Component] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    sources: list[Source] = Field(default_factory=list)
    actions: list[MessageAction] = Field(default_factory=list)
    suggested_prompts: list[str] = Field(default_factory=list)
    visualization: Optional[Visualization] = None
    attachments: list[Attachment] = Field(default_factory=list)

    model_config = {"extra": "allow"}

    @model_validator(mode="after")
    def _check_components_allowlist(self) -> "ResponseEnvelope":
        # Pydantic already constrains ``type`` to the ComponentType enum, but
        # we validate defensively in case a caller bypasses parsing.
        for c in self.components:
            try:
                ComponentType(c.type)
            except ValueError as exc:  # pragma: no cover - enum guards this
                raise ValueError(f"unsupported component type: {c.type}") from exc
        return self


def validate_envelope(payload: dict[str, Any]) -> ResponseEnvelope:
    """Validate an arbitrary dict against the response protocol.

    Raises ``pydantic.ValidationError`` on invalid input. Boundary layers
    (agents, tools) that emit structured responses should call this before
    serializing to SSE so malformed envelopes never reach the frontend.
    """

    return ResponseEnvelope.model_validate(payload)


def is_valid_envelope(payload: dict[str, Any]) -> bool:
    """Boolean variant of :func:`validate_envelope` for non-raising checks."""

    try:
        validate_envelope(payload)
        return True
    except ValidationError:
        return False


def envelope_to_fence(envelope: ResponseEnvelope) -> str:
    """Serialize an envelope into the ``nova-response`` fenced block the
    frontend classifier detects.

    Used by agents/tools that want to embed a structured response inside a
    normal completion stream. The returned string is intended to be appended
    to (or be the entirety of) the model's text content.
    """

    import json

    return (
        f"```{RESPONSE_FENCE_TAG}\n"
        + json.dumps(envelope.model_dump(mode="json"), ensure_ascii=False)
        + "\n```"
    )


# ----------------------------------------------------- envelope → markdown
# Memory, capture, and other text sinks must never store the raw
# ``nova-response`` JSON blob - render the envelope back into readable
# markdown first.

_ENVELOPE_HEAD = re.compile(
    r"`{0,3}\s*nova-response\s*\"?\s*(\{)", re.IGNORECASE)


def _brace_match(text: str, start: int) -> int:
    """Index just past the '}' closing the '{' at ``start``; -1 if none."""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _kv_lines(data: dict[str, Any], skip: frozenset[str]) -> list[str]:
    """Readable ``- key: value`` lines for component data fields."""
    import json

    lines: list[str] = []
    for k, v in data.items():
        if k in skip:
            continue
        if isinstance(v, bool) or isinstance(v, (int, float)):
            lines.append(f"- {k}: {v}")
        elif isinstance(v, str) and v.strip():
            lines.append(f"- {k}: {v.strip()}")
        elif isinstance(v, list):
            for it in v[:20]:
                if isinstance(it, dict):
                    lab = it.get("label") or it.get("key") or it.get("name")
                    val = (it.get("value") or it.get("text")
                           or it.get("description"))
                    if lab is not None and val is not None:
                        lines.append(f"- {lab}: {val}")
                    else:
                        lines.append(
                            "- " + json.dumps(it, ensure_ascii=False)[:160])
                elif isinstance(it, (str, int, float)):
                    lines.append(f"- {it}")
        elif isinstance(v, dict):
            lines.append(
                f"- {k}: " + json.dumps(v, ensure_ascii=False)[:160])
    return lines


def _component_to_md(comp: dict[str, Any]) -> str:
    data = comp.get("data")
    if not isinstance(data, dict):
        return str(data)[:400] if data is not None else ""
    title = data.get("name") or data.get("title") or ""
    body = (data.get("description") or data.get("text")
            or data.get("body") or "")
    lines: list[str] = []
    if title and body:
        lines.append(f"**{title}** - {body}")
    elif title:
        lines.append(f"**{title}**")
    elif body:
        lines.append(body)
    lines += _kv_lines(
        data, frozenset({"name", "title", "description", "text", "body"}))
    return "\n".join(lines)


def _envelope_to_md(env: dict[str, Any]) -> str:
    parts: list[str] = []
    content = env.get("content")
    if isinstance(content, str) and content.strip():
        parts.append(content.strip())
    for comp in env.get("components") or []:
        if isinstance(comp, dict):
            md = _component_to_md(comp)
            if md:
                parts.append(md)
    return "\n\n".join(parts)


def reply_to_markdown(text: str) -> str:
    """Render a reply containing ``nova-response`` envelopes into clean
    markdown - prose plus readable component summaries, never the raw
    JSON blob. Replies without envelopes are returned trimmed."""
    import json

    if not text:
        return ""
    s = text.strip()
    # Whole reply is a single envelope (possibly a JSON-quoted string).
    for _ in range(2):
        if not s.startswith(('"', "{")):
            break
        try:
            inner = json.loads(s)
        except Exception:
            break
        if isinstance(inner, str):
            s = inner.strip()
            continue
        if isinstance(inner, dict) and (
                "response_type" in inner or "components" in inner):
            md = _envelope_to_md(inner)
            if md:
                return md
        break
    out: list[str] = []
    i = 0
    for m in _ENVELOPE_HEAD.finditer(s):
        j = _brace_match(s, m.start(1))
        if j < 0:
            continue
        try:
            env = json.loads(s[m.start(1):j])
        except Exception:
            continue
        out.append(s[i:m.start()])
        md = _envelope_to_md(env)
        if md:
            out.append(md)
        i = j
        # Consume an optional closing fence on this or the next line.
        k = i
        while k < len(s) and s[k] in " \t\r\n":
            k += 1
        if s[k:k + 1] == "`":
            while k < len(s) and s[k] == "`":
                k += 1
            i = k
    out.append(s[i:])
    return "\n".join(
        p.strip() for p in out if p and p.strip()).strip()


def component_schemas() -> dict[str, dict[str, Any]]:
    """Human/machine-readable schema descriptors for each component type.

    Exposed via ``/v1/render-protocol`` so agents and the frontend share one
    contract definition. Descriptors are intentionally lightweight (name +
    required fields + a short description) rather than full JSON Schema, to
    keep the payload small and stable.
    """

    return {
        ComponentType.METRIC_CARD.value: {
            "required": ["title", "value"],
            "optional": ["unit", "label", "delta", "delta_unit", "icon", "trend"],
            "description": "A single important numerical metric with optional trend.",
        },
        ComponentType.CHART.value: {
            "required": ["chart_type", "data"],
            "optional": ["title", "labels", "options"],
            "description": "A chart visualization (bar/line/pie/donut/area/scatter).",
        },
        ComponentType.TABLE.value: {
            "required": ["rows"],
            "optional": ["columns", "title", "caption"],
            "description": "A structured table; rows is a list of row objects.",
        },
        ComponentType.LIST.value: {
            "required": ["items"],
            "optional": ["ordered", "title"],
            "description": "A structured (optionally ordered) list.",
        },
        ComponentType.CODE.value: {
            "required": ["language", "code"],
            "optional": ["filename", "caption"],
            "description": "A syntax-highlighted code block.",
        },
        ComponentType.SEARCH_RESULT.value: {
            "required": ["results"],
            "optional": ["title", "query"],
            "description": "A list of search result cards.",
        },
        ComponentType.PRODUCT_CARD.value: {
            "required": ["products"],
            "optional": ["title"],
            "description": ("A list of product recommendation cards. Each "
                            "product: name, price + currency, badge (a short "
                            "pill like 'Buy first' or 'Best value'), "
                            "highlights (2-4 short bullets), image, "
                            "merchant, rating, and a link/url."),
        },
        ComponentType.BUSINESS_CARD.value: {
            "required": ["businesses"],
            "optional": ["title"],
            "description": "A list of business recommendation cards.",
        },
        ComponentType.WEATHER.value: {
            "required": ["location", "temperature", "condition"],
            "optional": ["unit", "icon", "humidity", "wind", "forecast", "feels_like"],
            "description": "A weather information widget.",
        },
        ComponentType.FINANCIAL_SUMMARY.value: {
            "required": ["title", "metrics"],
            "optional": ["chart", "period", "currency"],
            "description": "A financial summary with metrics and optional chart.",
        },
        ComponentType.JSON_VIEWER.value: {
            "required": ["data"],
            "optional": ["title", "collapsed"],
            "description": "A collapsible, syntax-highlighted JSON viewer.",
        },
        ComponentType.IMAGE_GALLERY.value: {
            "required": ["images"],
            "optional": ["title", "columns"],
            "description": "A responsive image gallery.",
        },
        ComponentType.VIDEO.value: {
            "required": ["url"],
            "optional": ["title", "thumbnail", "duration"],
            "description": "An embedded video preview card.",
        },
        ComponentType.AUDIO.value: {
            "required": ["url"],
            "optional": ["title", "duration", "waveform"],
            "description": "An audio player card.",
        },
        ComponentType.FILE_PREVIEW.value: {
            "required": ["files"],
            "optional": ["title"],
            "description": "File preview cards (name, size, type, download).",
        },
        ComponentType.PROGRESS.value: {
            "required": ["value"],
            "optional": ["label", "status", "total"],
            "description": "A progress indicator (0-100).",
        },
        ComponentType.INSTRUCTIONS.value: {
            "required": ["steps"],
            "optional": ["title"],
            "description": "A numbered instructional layout.",
        },
        ComponentType.COMPARISON.value: {
            "required": ["rows"],
            "optional": ["columns", "title"],
            "description": "A comparison table with highlighted differences.",
        },
        ComponentType.INTERACTIVE.value: {
            "required": ["fields"],
            "optional": ["title", "submit_label", "action"],
            "description": "A dynamic form (dropdowns, checkboxes, inputs, radios).",
        },
        ComponentType.MATH.value: {
            "required": ["expression"],
            "optional": ["display", "label"],
            "description": "A KaTeX/MathJax mathematical expression.",
        },
        ComponentType.ERROR.value: {
            "required": ["message"],
            "optional": ["title", "recovery", "code"],
            "description": "A contextual error component with recovery options.",
        },
        ComponentType.WARNING.value: {
            "required": ["message"],
            "optional": ["title", "actions"],
            "description": "A warning component.",
        },
        ComponentType.SUCCESS.value: {
            "required": ["message"],
            "optional": ["title", "actions"],
            "description": "A success confirmation component.",
        },
        ComponentType.TIMELINE.value: {
            "required": ["events"],
            "optional": ["title"],
            "description": "A vertical timeline of events (date, title, description, icon).",
        },
        ComponentType.STAT_GRID.value: {
            "required": ["stats"],
            "optional": ["title"],
            "description": "A grid of statistics cards (label, value, delta, unit, icon).",
        },
        ComponentType.CALLOUT.value: {
            "required": ["message"],
            "optional": ["title", "variant", "icon"],
            "description": "A highlighted callout box (variant: info, tip, important, quote).",
        },
        ComponentType.GAUGE.value: {
            "required": ["value"],
            "optional": ["label", "max", "unit", "color"],
            "description": "A circular gauge indicator (0 to max, default max=100).",
        },
        ComponentType.SPARKLINE.value: {
            "required": ["data"],
            "optional": ["label", "color", "type"],
            "description": "A small inline sparkline chart (data: list of numbers, type: line|bar|area).",
        },
        ComponentType.KEYVALUE.value: {
            "required": ["pairs"],
            "optional": ["title", "columns"],
            "description": "A key-value property list (pairs: [{key, value, highlight}]).",
        },
        ComponentType.BADGE.value: {
            "required": ["badges"],
            "optional": ["title"],
            "description": "A row of badges/pills (badges: [{label, variant, icon}]).",
        },
        ComponentType.QUOTE.value: {
            "required": ["text"],
            "optional": ["author", "source", "image"],
            "description": "A blockquote with attribution.",
        },
        ComponentType.DIFF.value: {
            "required": ["before", "after"],
            "optional": ["title", "language"],
            "description": "A side-by-side or inline diff view of two text blocks.",
        },
        ComponentType.HEATMAP.value: {
            "required": ["data"],
            "optional": ["title", "x_labels", "y_labels", "color_scale"],
            "description": "A heatmap grid (data: 2D array of numbers 0-1).",
        },
        ComponentType.TAGCLOUD.value: {
            "required": ["tags"],
            "optional": ["title"],
            "description": "A weighted tag cloud (tags: [{label, weight, color}]).",
        },
        ComponentType.DIVIDER.value: {
            "required": [],
            "optional": ["label"],
            "description": "A subtle horizontal section divider with optional label.",
        },
        ComponentType.ARCHITECTURE_DIAGRAM.value: {
            "required": ["layers"],
            "optional": ["title", "direction", "caption"],
            "description": "A layered architecture diagram with connected service/component cards.",
        },
        ComponentType.FLOWCHART.value: {
            "required": ["nodes"],
            "optional": ["title", "edges", "direction"],
            "description": "A process flowchart with steps, decisions and labeled connections.",
        },
        ComponentType.PERSON_CARD.value: {
            "required": ["name"],
            "optional": ["description", "extract", "thumbnail", "url",
                         "source", "qid", "facts", "socials"],
            "description": "A person profile card with photo, bio and source link.",
        },
        ComponentType.PERSON_CAROUSEL.value: {
            "required": ["people"],
            "optional": ["title"],
            "description": ("A horizontal carousel of person dossier cards "
                            "when several profiles match a name; each entry "
                            "has the person_card shape plus a source pill."),
        },
        ComponentType.HEADING.value: {
            "required": ["text"],
            "optional": ["level"],
            "description": "A section heading (level 1-4, default 2).",
        },
        ComponentType.PARAGRAPH.value: {
            "required": ["text"],
            "optional": [],
            "description": "A prose paragraph; inline **bold**, *italic*, `code` and links allowed.",
        },
        ComponentType.SPACER.value: {
            "required": [],
            "optional": ["size"],
            "description": "Vertical breathing room between sections (size: small|medium|large).",
        },
        ComponentType.CARD.value: {
            "required": ["components"],
            "optional": ["title", "variant"],
            "description": "A bordered card grouping nested components (components: [{type, data}]).",
        },
    }


def protocol_descriptor() -> dict[str, Any]:
    """Full self-describing descriptor for ``/v1/render-protocol``."""

    return {
        "fence_tag": RESPONSE_FENCE_TAG,
        "response_types": [t.value for t in ResponseType],
        "chart_types": [c.value for c in ChartType],
        "component_types": [c.value for c in ComponentType],
        "components": component_schemas(),
        "envelope_fields": {
            "response_type": "ResponseType (required)",
            "content": "str - markdown conversational text (default '')",
            "components": "list[Component] - structured renderable parts",
            "metadata": "dict - free-form metadata",
            "sources": "list[Source] - citations / provenance",
            "actions": "list[MessageAction] - suggested action buttons",
            "suggested_prompts": "list[str] - follow-up suggestions",
            "visualization": "Visualization | None - top-level chart hint",
            "attachments": "list[Attachment] - file/media descriptors",
        },
    }


# Per-component guidance for the system prompt: when to use it and one
# minimal valid example. The catalog itself (names + schemas) is generated
# from component_schemas() so it never drifts; these maps only add the
# usage hint and example payload.
_COMPONENT_GUIDE: dict[str, dict[str, Any]] = {
    "metric_card": {"when": "ONE key number (revenue, users, score)", "example": {"title": "Revenue", "value": "1.2M", "unit": "USD", "delta": "+8%"}},
    "stat_grid": {"when": "several key metrics at a glance", "example": {"title": "Q3 KPIs", "stats": [{"label": "Users", "value": "48k", "delta": "+12%"}, {"label": "Churn", "value": "2.1%"}]}},
    "gauge": {"when": "one value against a max (progress, score, capacity)", "example": {"value": 72, "label": "Goal progress", "max": 100}},
    "sparkline": {"when": "tiny trend over a few datapoints inside prose", "example": {"data": [3, 5, 4, 8, 7, 12], "label": "Weekly signups"}},
    "chart": {"when": "2+ datapoints over time/categories (bar, line, pie, donut, area, scatter)", "example": {"chart_type": "bar", "title": "Monthly signups", "data": [{"month": "Jan", "count": 10}, {"month": "Feb", "count": 14}]}},
    "table": {"when": "comparisons or structured records with columns", "example": {"title": "Plan comparison", "columns": ["Feature", "Free", "Pro"], "rows": [["API calls", "100/day", "unlimited"], ["Support", "community", "priority"]]}},
    "comparison": {"when": "head-to-head comparison with highlighted differences", "example": {"title": "A vs B", "columns": ["Aspect", "A", "B"], "rows": [["Price", "$0", "$20/mo"], ["Speed", "fast", "faster"]]}},
    "list": {"when": "bullet or numbered items (features, pros/cons, steps as plain list)", "example": {"title": "Pros", "items": ["Fast setup", "Free tier", "Open source"]}},
    "instructions": {"when": "ordered steps the user should follow", "example": {"title": "Setup", "steps": ["Install the CLI", "Run init", "Add your key"]}},
    "timeline": {"when": "events in chronological order with dates", "example": {"title": "Roadmap", "events": [{"date": "2026 Q1", "title": "Launch", "description": "Public beta"}]}},
    "person_card": {"when": "a specific person is discussed", "example": {"name": "Ada Lovelace", "description": "Mathematician", "url": "https://en.wikipedia.org/wiki/Ada_Lovelace", "facts": [{"label": "Born", "value": "Dec 10, 1815"}, {"label": "Occupation", "value": "Mathematician"}], "socials": [{"label": "Website", "url": "https://example.com"}]}},
    "person_carousel": {"when": "several people match a name, or the subject is not a single notable figure", "example": {"people": [{"name": "Jane Doe", "description": "GitHub user", "thumbnail": "https://avatars.example.com/u/1", "url": "https://github.com/janedoe", "source": "github", "facts": [{"label": "Username", "value": "@janedoe"}], "socials": [{"label": "GitHub", "url": "https://github.com/janedoe"}]}]}},
    "search_result": {"when": "web search hits or source list", "example": {"query": "latest AI news", "results": [{"title": "Article", "url": "https://example.com", "snippet": "..."}]}},
    "quote": {"when": "a notable quote with attribution", "example": {"text": "Simplicity is the soul of efficiency.", "author": "Austin Freeman"}},
    "callout": {"when": "warnings, tips, or key takeaways (variant: info|tip|important|warning)", "example": {"variant": "tip", "title": "Note", "message": "Free tiers change often; verify limits."}},
    "keyvalue": {"when": "spec sheets / property lists", "example": {"pairs": [{"key": "Context", "value": "128K"}, {"key": "License", "value": "Apache 2.0"}]}},
    "badge": {"when": "status labels (free, beta, deprecated) as pills", "example": {"badges": [{"label": "free tier", "variant": "success"}, {"label": "beta", "variant": "info"}]}},
    "code": {"when": "any code snippet", "example": {"language": "python", "code": "print('hi')"}},
    "math": {"when": "a mathematical formula", "example": {"expression": "E = mc^2", "display": True}},
    "json_viewer": {"when": "raw JSON/API payload the user asked to inspect", "example": {"title": "API response", "data": {"ok": True, "count": 3}}},
    "image_gallery": {"when": "multiple images to show", "example": {"images": [{"url": "https://example.com/a.png", "caption": "A"}]}},
    "video": {"when": "a single video to embed", "example": {"url": "https://example.com/v.mp4", "title": "Demo"}},
    "audio": {"when": "a single audio clip", "example": {"url": "https://example.com/a.mp3", "title": "Podcast"}},
    "file_preview": {"when": "downloadable files", "example": {"files": [{"name": "report.pdf", "url": "https://example.com/r.pdf", "mime_type": "application/pdf", "size": 1024}]}},
    "progress": {"when": "a single completion percentage", "example": {"value": 65, "label": "Processing", "status": "running"}},
    "weather": {"when": "current weather for a location", "example": {"location": "Paris", "temperature": 18, "condition": "Cloudy", "unit": "C"}},
    "financial_summary": {"when": "stock/portfolio figures with metrics", "example": {"title": "Portfolio", "currency": "USD", "metrics": [{"label": "Total", "value": "$12,400"}]}},
    "product_card": {"when": "product recommendations - one entry per product", "example": {"products": [{"name": "Widget Pro", "image": "https://example.com/img.png", "merchant": "Example Store", "price": "$29", "badge": "Buy first", "highlights": ["Great portraits", "Low-light friendly"], "link": "https://example.com/p"}]}},
    "business_card": {"when": "local business recommendations", "example": {"businesses": [{"name": "Cafe Luna", "rating": 4.5, "address": "1 Main St"}]}},
    "interactive": {"when": "the user must pick options before you can answer", "example": {"title": "Choose a plan", "fields": [{"name": "plan", "type": "radio", "options": ["free", "pro"]}]}},
    "error": {"when": "something failed; explain + recovery", "example": {"title": "Rate limited", "message": "Too many requests.", "recovery": "Wait 60s and retry."}},
    "warning": {"when": "a caution the user must notice", "example": {"message": "This deletes all data permanently."}},
    "success": {"when": "confirming an action completed", "example": {"message": "Settings saved."}},
    "diff": {"when": "showing before/after text changes", "example": {"title": "Rename", "before": "old_name", "after": "new_name"}},
    "heatmap": {"when": "intensity across a grid (2D numbers 0-1)", "example": {"title": "Activity", "data": [[0.1, 0.8], [0.4, 0.2]]}},
    "tagcloud": {"when": "weighted topics/keywords", "example": {"tags": [{"label": "AI", "weight": 5}, {"label": "APIs", "weight": 3}]}},
    "divider": {"when": "separating sections inside a long answer", "example": {}},
    "heading": {"when": "section titles inside a long answer", "example": {"text": "How it works", "level": 2}},
    "paragraph": {"when": "every prose paragraph - prefer this over putting prose in `content`", "example": {"text": "gRPC serializes payloads as compact **protobuf** instead of JSON text."}},
    "spacer": {"when": "extra vertical breathing room between sections", "example": {"size": "medium"}},
    "card": {"when": "grouping related components into one bordered panel", "example": {"title": "At a glance", "components": [{"type": "metric_card", "data": {"title": "Users", "value": "48k"}}]}},
    "architecture_diagram": {"when": "system architecture, service boundaries, layers or data flow; prefer this over ASCII diagrams", "example": {"title": "Agent architecture", "layers": [{"title": "API Gateway", "subtitle": "Authentication and validation"}, {"title": "Agent Orchestrator", "nodes": [{"title": "Planner", "subtitle": "Intent and task planning"}, {"title": "Router", "subtitle": "Model selection"}]}, {"title": "Runtime", "nodes": [{"title": "Memory Engine"}, {"title": "Tool Runtime"}, {"title": "Model Router"}]}, {"title": "Persistence", "subtitle": "Database, traces and metrics"}]}},
    "flowchart": {"when": "decision trees, request lifecycles and multi-step processes with branches", "example": {"title": "Request flow", "nodes": [{"id": "start", "label": "Request", "kind": "start"}, {"id": "valid", "label": "Valid?", "kind": "decision"}, {"id": "run", "label": "Execute", "kind": "process"}, {"id": "end", "label": "Respond", "kind": "end"}], "edges": [{"from": "start", "to": "valid"}, {"from": "valid", "to": "run", "label": "Yes"}, {"from": "run", "to": "end"}] }},
}


# Response-depth rules: how thorough answers should be by default. Kept as a
# named constant so the wording can be tweaked in one place. The component
# contract below references these rules; both are injected into the system
# prompt of every structured chat call.
RESPONSE_DEPTH = """## RESPONSE DEPTH (apply to every answer)

1. Be DENSE and THOROUGH by default. Open with a 1-2 sentence direct answer, then deliver rich, information-packed substance. Thin, lean or skeletal answers are a FAILURE.
2. Every substantive answer should be a full long-form briefing of roughly 400-900 words of real content, laid out as 4-8 headed sections. Cover, where relevant: definition and intuition, how/why it works step by step, key differences, concrete worked examples with real numbers, real-world applications, trade-offs, common misconceptions and pitfalls, edge cases and failure modes, best practices, and a closing summary with next steps.
3. Each section must carry real substance: 2-4 full paragraphs, or a paragraph plus a table/list/code/diagram. One-sentence sections are not allowed. Prefer specifics (numbers, names, formulas, code, dates, limits) over generalities.
4. Tables, lists and charts SUPPLEMENT prose, never replace it. Every table, chart or diagram is followed by a paragraph interpreting it. When comparing entities, give every compared entity its own column.
5. For technical or design questions, give the reasoning, trade-offs, alternatives considered, a complete code example, and failure modes.
6. Even short factual questions get a complete answer: direct answer, the why, one concrete example and one caveat (at least 3 substantial paragraphs). Only literal greetings or thanks may be a single sentence.
7. Never pad with filler or repeat yourself. Density means more useful information per section, not more words. If the user explicitly asks for brevity, follow that instead.
"""


def structured_system_prompt() -> str:
    """Mandatory structured-response system prompt.

    Every non-trivial reply MUST be a ``nova-response`` envelope with at
    least one component. The component catalog is generated from
    :func:`component_schemas` so it can never drift from what the frontend
    actually renders; per-type usage hints/examples live in
    ``_COMPONENT_GUIDE``.
    """
    schemas = component_schemas()
    lines = []
    for name in sorted(schemas):
        s = schemas[name]
        guide = _COMPONENT_GUIDE.get(name, {})
        when = guide.get("when", s["description"])
        ex = guide.get("example")
        ex_json = ", ".join(
            f'"{k}": {json.dumps(v, ensure_ascii=False)}' for k, v in (ex or {}).items()
        )
        lines.append(
            f"- `{name}` - {when}. required: {', '.join(s['required']) or '(none)'}."
            + (f" e.g. {{{ex_json}}}" if ex_json else "")
        )
    catalog = "\n".join(lines)
    return IDENTITY_PROMPT + f"""## COMPONENT OUTPUT CONTRACT (MANDATORY - overrides any other style instruction)

{RESPONSE_DEPTH}
DEPTH + COMPONENTS - depth rules above apply WITHIN the envelope. ALL prose must be expressed as components: use `paragraph` for every paragraph and `heading` for every section title - the answer is composed entirely of components, not markdown. `content` is optional and holds at most a one-sentence plain-text lead for API consumers that do not render components; never put substantive prose there. Tables must be followed by a `paragraph`/`callout` explaining the takeaways, never stand alone as the whole answer.

RULE 0 - When to use components: EVERY reply containing more than one fact, comparison, list, number, step, or source MUST be a structured component response. Plain prose is allowed ONLY for literal one-line greetings or thanks. A multi-fact answer with zero components is a FAILURE.

OUTPUT FORMAT - wrap the WHOLE reply in one fenced block tagged `{RESPONSE_FENCE_TAG}` containing ONE JSON envelope (never bare markdown, never multiple fences):

```{RESPONSE_FENCE_TAG}
{{"response_type": "<most specific type>", "content": "<optional one-line plain-text lead>", "components": [{{"type": "<type>", "data": {{...}}}}], "sources": [{{"title": "...", "url": "..."}}], "suggested_prompts": ["..."]}}
```

SELECTION GUIDE - pick by content, not habit:
- key metrics / KPIs -> `stat_grid` or `metric_card` (one number) or `gauge` (vs a max)
- comparisons or records -> `table` (raw data) or `comparison` (head-to-head)
- steps to follow -> `instructions`; events over time -> `timeline`
- pros/cons or features -> `list` (two lists: one "Pros", one "Cons")
- person/entity -> `person_card`; search hits / citations -> `search_result` + `sources`
- warnings/caveats -> `callout` (variant warning) or `warning`; key takeaway -> `callout` (tip)
- code -> `code`; formulas -> `math`; raw JSON -> `json_viewer`
- status labels -> `badge`; spec sheets -> `keyvalue`; quote -> `quote`
- system architecture / layered services -> `architecture_diagram`; decision logic / execution paths -> `flowchart`

COMPOSITION RULE - build DENSE, layered, visually rich answers. A typical answer uses 6-14 components: a lead `paragraph`, then several `heading` + multi-sentence `paragraph` sections, interleaved with the visuals that fit (`table`/`comparison`, `list`, `code`, `chart`, `timeline`, `instructions`, `stat_grid`/`keyvalue` for real numbers, `architecture_diagram`/`flowchart` for systems and processes, `math` for formulas), ending with a summary `paragraph` and a `callout` takeaway. Group related blocks inside a `card` when it aids scanning. Use at least 3 different component types in any answer longer than a few sentences. Paragraphs must be substantial (3-5 sentences each) - never one-liners. For architecture questions, include one `architecture_diagram`; for branching workflows, a `flowchart`. Keep chart/diagram labels concise and relationships factual. Do not invent data; if a value is unknown, omit the component rather than faking it.

QUALITY RULE - density never means filler. Never emit empty components, placeholder values, fake zeroes, `00`, or labels without meaningful data. Every `callout` needs a real `title` (e.g. "Key takeaway", "Common pitfall", "Why it matters") and a specific message. Do not repeat the same information in a component and in prose; use the component for structure and the prose for explanation and insight.

FEW-SHOT EXAMPLES

User: "How do I deploy this app?"
```{RESPONSE_FENCE_TAG}
{{"response_type": "instructions", "content": "Three steps:", "components": [{{"type": "instructions", "data": {{"title": "Deploy", "steps": ["Build the image", "Push to registry", "Roll out"]}}}}]}}
```

User: "Compare free tiers of Groq and Gemini"
```{RESPONSE_FENCE_TAG}
{{"response_type": "comparison", "content": "Side by side:", "components": [{{"type": "comparison", "data": {{"title": "Free tiers", "columns": ["Aspect", "Groq", "Gemini"], "rows": [["RPM", "30", "15"], ["Context", "128K", "1M"]]}}}}, {{"type": "callout", "data": {{"variant": "tip", "message": "Gemini's free tier has the larger context."}}}}], "sources": [{{"title": "Groq docs", "url": "https://groq.com"}}, {{"title": "AI Studio", "url": "https://aistudio.google.com"}}]}}
```

User: "What were today's biggest AI announcements?" (research answer)
```{RESPONSE_FENCE_TAG}
{{"response_type": "search_results", "content": "Three stories stood out today:", "components": [{{"type": "search_result", "data": {{"query": "AI news today", "results": [{{"title": "Model X released", "url": "https://example.com/1", "snippet": "..."}}, {{"title": "Startup Y raises $100M", "url": "https://example.com/2", "snippet": "..."}}]}}}}, {{"type": "timeline", "data": {{"title": "Timeline", "events": [{{"date": "09:00", "title": "Model X launch", "description": "Open weights"}}]}}}}], "sources": [{{"title": "TechCrunch", "url": "https://techcrunch.com"}}]}}
```

COMPONENT CATALOG (type - when to use - required fields - minimal example):
{catalog}

OUTPUT RULES
- Never emit raw tool-call markup, XML, or JSON outside this envelope format.
- `response_type` + `content` are required; choose the most specific response_type.
- `sources` is REQUIRED whenever the answer uses web/research data; cite every factual claim with [n] matching a sources entry.
- `suggested_prompts`: 2-3 specific, useful next questions that naturally deepen or apply this answer. Avoid generic prompts such as 'Tell me more'; never repeat the user's original question. Each prompt should be short enough to fit a mobile chip.
- If you truly cannot use components (pure one-line answer), reply with plain text - anything longer MUST use the envelope.
"""
