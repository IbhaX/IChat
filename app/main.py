"""iChat Gateway application entrypoint."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from app.api.admin_routes import router as admin_router
from app.api.artifact_routes import router as artifact_router
from app.api.connector_routes import router as connector_router
from app.api.admin_routes import user_router as admin_user_router
from app.api.agent_routes import admin_router as agent_admin_router
from app.api.agent_routes import admin_read_router as agent_admin_read_router
from app.api.agent_routes import chat_router as agent_chat_router
from app.api.auth_routes import router as auth_router
from app.api.character_routes import router as character_router
from app.api.group_routes import public_router as share_public_router
from app.api.group_routes import router as group_router
from app.api.knowledge_routes import router as knowledge_router
from app.api.openai_routes import router as openai_router
from app.api.payment_routes import router as payment_router
from app.api.person_routes import router as person_router
from app.api.research_routes import router as research_router
from app.api.research_v2_routes import router as research_v2_router
from app.api.roleplay_routes import router as roleplay_router
from app.api.skill_routes import router as skill_router
from app.config import BASE_DIR, get_settings
from app.db import close_db, get_session_factory, init_db
from app.gateway import Gateway
from app.logging_config import setup_logging
from app.providers.registry import seed_providers
from app.web.pages import VersionedStaticFiles, render_page
from app.web.seo import SITEMAP_PAGES, public_origin, web_manifest


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.admin_token == "admin-change-me":
        import logging

        logging.getLogger("nova").warning(
            "ADMIN_TOKEN is the default 'admin-change-me' - set a real token in .env"
        )
    await init_db()
    async with get_session_factory()() as session:
        # Runs left 'running' by a previous process can never finish -
        # their tasks died with it. Mark them interrupted so the ledger
        # doesn't show phantom live runs.
        from sqlalchemy import update as _upd

        from app.models import AgentRun
        await session.execute(
            _upd(AgentRun)
            .where(AgentRun.status == "running")
            .values(status="interrupted")
        )
        await session.commit()
        await seed_providers(session)
        from app.services.characters import seed_if_empty
        from app.services.ollama import auto_scan_ollama

        await seed_if_empty(session)
        await auto_scan_ollama(session)
        from app.services.experts import seed_experts

        seeded = await seed_experts(session)
        if seeded:
            import logging as _log

            _log.getLogger("nova").info(
                "Seeded/refreshed %d built-in expert agents", seeded
            )
        from app.services.agency_agents import seed_agency_agents

        try:
            n_agency = await seed_agency_agents(session)
            if n_agency:
                _log.getLogger("nova").info(
                    "Seeded/refreshed %d agency-agents catalog entries",
                    n_agency,
                )
        except Exception:
            _log.getLogger("nova").exception("agency-agents seed failed")
        from app.services.skills import load_custom_skills, \
            load_packaged_skills

        try:
            n_packaged = load_packaged_skills()
            if n_packaged:
                _log.getLogger("nova").info(
                    "Loaded %d packaged skills (anthropics/skills)",
                    n_packaged,
                )
        except Exception:
            _log.getLogger("nova").exception("packaged skill load failed")
        await load_custom_skills(session)
    app.state.gateway = Gateway()
    # iChat v2: durable research runner + evidence vector index.
    from app.services import evidence_store as _ev
    from app.services import research_v2 as _rv2
    from app.services.jobqueue import JobRunner

    _ev.ensure_vector_collection()
    _rv2.configure(app.state.gateway)
    runner = JobRunner(get_session_factory())
    runner_task = None
    if settings.research_worker_enabled:
        runner_task = asyncio.ensure_future(runner.run_forever())
    yield
    runner.stop()
    if runner_task is not None:
        runner_task.cancel()
        try:
            await runner_task
        except (asyncio.CancelledError, Exception):
            pass
    await app.state.gateway.close()
    await close_db()


app = FastAPI(
    title="iChat Gateway",
    version="0.1.0",
    description="Unified OpenAI-compatible gateway over free-tier LLM providers.",
    lifespan=lifespan,
)

# Browser-facing missing pages use the common single-file IbhaX dossier.
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import FileResponse as DossierFileResponse

@app.exception_handler(StarletteHTTPException)
async def _dossier_http_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and request.method in ("GET", "HEAD") and not request.url.path.startswith(("/api/", "/v1/", "/media/", "/static/")) and "text/html" in request.headers.get("accept", ""):
        return DossierFileResponse("/var/www/ibhax-404/index.html", status_code=404, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
    from fastapi.exception_handlers import http_exception_handler
    return await http_exception_handler(request, exc)

class PageGZipMiddleware:
    """Gzip HTML pages, static assets and SEO files only.

    API routes (including SSE chat streams) are passed through untouched so
    streaming is never buffered by compression.
    """

    _PREFIXES = ("/static/", "/sitemap.xml", "/robots.txt", "/site.webmanifest")

    def __init__(self, app, minimum_size: int = 1024) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") in ("GET", "HEAD"):
            path = scope.get("path", "")
            is_page = "." not in path.rsplit("/", 1)[-1] and not path.startswith(
                ("/v1", "/admin", "/api", "/media", "/healthz", "/docs", "/openapi"))
            if path.startswith(self._PREFIXES) or is_page:
                await self.gzip(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(PageGZipMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_html(request, call_next):
    """HTML pages must revalidate - heuristic caching serves stale UI
    after deploys. Static assets keep normal caching."""
    resp = await call_next(request)
    if "text/html" in resp.headers.get("content-type", ""):
        resp.headers["Cache-Control"] = "no-cache"
    return resp

app.include_router(openai_router)
app.include_router(payment_router)
app.include_router(admin_router)
app.include_router(admin_user_router)
app.include_router(auth_router)
app.include_router(character_router)
app.include_router(person_router)
app.include_router(agent_admin_router)
app.include_router(agent_admin_read_router)
app.include_router(agent_chat_router)
app.include_router(group_router)
app.include_router(research_router)
app.include_router(research_v2_router)
app.include_router(roleplay_router)
app.include_router(knowledge_router)
app.include_router(skill_router)
app.include_router(share_public_router)
app.include_router(artifact_router)
app.include_router(connector_router)


# Inbound rate limiting - per client key/IP, generous defaults.
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address,
                  default_limits=["300/minute"], enabled=True)
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def _rate_limited(request, exc):
    return JSONResponse(status_code=429, content={
        "error": {"message": "Rate limit exceeded - slow down and retry",
                  "type": "rate_limit_error"}})

static_dir = BASE_DIR / "app" / "static"
static_dir.mkdir(parents=True, exist_ok=True)


class RevalidatingStaticFiles(VersionedStaticFiles):
    """Static files that browsers must revalidate on every load.

    ETag/Last-Modified still yield cheap 304s, but edits to JS/CSS are picked
    up immediately instead of being masked by heuristic browser caching.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatingStaticFiles(directory=static_dir), name="static")


@app.get("/media/{fname}", include_in_schema=False)
async def media_file(fname: str):
    """Generated media (TTS audio etc.) stored under data/media."""
    from app.config import get_settings

    if "/" in fname or "\\" in fname or fname.startswith("."):
        return JSONResponse({"error": "bad name"}, status_code=400)
    media_dir = get_settings().data_path / "media"
    path = media_dir / fname
    if not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(path)


def react_page() -> Response:
    """Serve the Vite-built React application for every browser page route."""
    index = static_dir / "react" / "index.html"
    if index.is_file():
        return HTMLResponse(index.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
    return render_page(static_dir=static_dir, name="landing.html")


@app.get("/", include_in_schema=False)
async def landing(request: Request) -> Response:
    return react_page()


@app.get("/dashboard", include_in_schema=False)
async def dashboard(request: Request) -> Response:
    return react_page()


@app.get("/chat", include_in_schema=False)
async def chat(request: Request) -> Response:
    return react_page()

@app.get("/keys", include_in_schema=False)
async def keys_page(request: Request) -> Response:
    return react_page()


@app.get("/settings", include_in_schema=False)
async def settings_page(request: Request) -> Response:
    return react_page()


@app.get("/profile", include_in_schema=False)
async def profile_page(request: Request) -> Response:
    return react_page()


@app.get("/research", include_in_schema=False)
async def research_page(request: Request) -> Response:
    return react_page()


@app.get("/roleplay", include_in_schema=False)
async def roleplay_page(request: Request) -> Response:
    return react_page()


@app.get("/roleplay/scene", include_in_schema=False)
async def roleplay_scene_page(request: Request) -> Response:
    return react_page()


@app.get("/agents", include_in_schema=False)
async def agents_page(request: Request) -> Response:
    return react_page()


@app.get("/skills", include_in_schema=False)
async def skills_page(request: Request) -> Response:
    return react_page()


@app.get("/library", include_in_schema=False)
async def library_page(request: Request) -> Response:
    return react_page()


@app.get("/memory", include_in_schema=False)
async def memory_page(request: Request) -> Response:
    return react_page()


@app.get("/artifacts", include_in_schema=False)
async def artifacts_page(request: Request) -> Response:
    return react_page()


@app.get("/connectors", include_in_schema=False)
async def connectors_page(request: Request) -> Response:
    return react_page()


@app.get("/pay", include_in_schema=False)
async def pay_page(request: Request) -> Response:
    return react_page()


@app.get("/textbook/{run_id}", include_in_schema=False)
async def textbook_page(run_id: int, request: Request) -> Response:
    return react_page()


@app.get("/share/{share_id}", include_in_schema=False)
async def share_page(share_id: str, request: Request) -> Response:
    return react_page()


@app.get("/login", include_in_schema=False)
async def login_page(request: Request) -> Response:
    from urllib.parse import quote
    target = request.query_params.get("next", "/chat")
    if not target.startswith("/") or target.startswith("//"):
        target = "/chat"
    destination = "https://ichat.ibhax.com" + target
    page = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Continue with IAuth</title><p>Redirecting to IAuth…</p>
<script src="/static/js/iauth-handoff.js" data-app="ichat" data-storage-key="ui-theme" data-default-theme="ember" data-aliases='{"dark":"ember","light":"daylight"}' data-next="NEXT"></script>""".replace("NEXT", quote(destination, safe=""))
    return HTMLResponse(page, headers={"Cache-Control":"no-store"})

# App pages and APIs crawlers should skip.
ROBOTS_DISALLOW: tuple[str, ...] = (
    "/v1/", "/admin", "/api/", "/media/", "/share/", "/textbook/",
    "/dashboard", "/chat", "/keys", "/settings", "/profile", "/research",
    "/roleplay", "/agents", "/skills", "/library", "/memory", "/artifacts",
    "/connectors", "/pay",
)


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap(request: Request) -> Response:
    from datetime import datetime, timezone
    from xml.sax.saxutils import escape

    origin = public_origin(request)
    entries = []
    for path, template, changefreq, priority in SITEMAP_PAGES:
        source = static_dir / template
        lastmod = ""
        if source.is_file():
            stamp = datetime.fromtimestamp(source.stat().st_mtime, tz=timezone.utc)
            lastmod = f"<lastmod>{stamp.date().isoformat()}</lastmod>"
        entries.append(
            f"<url><loc>{escape(origin + path)}</loc>{lastmod}"
            f"<changefreq>{changefreq}</changefreq>"
            f"<priority>{priority}</priority></url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(entries) + "</urlset>\n"
    )
    return Response(body, media_type="application/xml",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/robots.txt", include_in_schema=False)
async def robots(request: Request) -> Response:
    lines = ["User-agent: *", "Allow: /$", "Allow: /login", "Allow: /static/"]
    lines += [f"Disallow: {path}" for path in ROBOTS_DISALLOW]
    lines += ["", f"Sitemap: {public_origin(request)}/sitemap.xml", ""]
    return Response("\n".join(lines), media_type="text/plain",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/llms.txt", include_in_schema=False)
@app.get("/llm.txt", include_in_schema=False)
async def llms_txt() -> Response:
    return Response((static_dir / "llms.txt").read_text(encoding="utf-8"), media_type="text/plain",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/site.webmanifest", include_in_schema=False)
async def site_manifest() -> Response:
    return JSONResponse(web_manifest(), media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/sw.js", include_in_schema=False)
async def service_worker() -> Response:
    return FileResponse(static_dir / "sw.js", media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/",
                                 "Cache-Control": "no-cache"})


@app.get("/apple-touch-icon.png", include_in_schema=False)
async def apple_touch_icon() -> Response:
    return FileResponse(static_dir / "img" / "ichat-apple-touch-v3.png",
                        media_type="image/png",
                        headers={"Cache-Control": "no-cache, must-revalidate"})


_LEGAL_PAGES = {
    "privacy": ("Privacy", "How iChat handles account details, conversations, prompts, files, provider requests and service diagnostics.", "We use information to provide and secure the iChat workspace. Account details and authentication data support sign-in; conversations, prompts, uploaded material and generated results are processed to provide requested features. Requests may be routed to the AI provider selected for a task. Review that provider's terms and privacy information before sending sensitive information. We do not sell personal information. Use account settings or contact support to request access, correction or deletion where available and legally permitted."),
    "terms": ("Terms", "The terms governing access to and use of iChat.", "Use iChat lawfully and keep your account credentials secure. You are responsible for the prompts, files and other content you submit, and for reviewing generated outputs before relying on them. AI outputs can be inaccurate, incomplete or unsuitable for a particular purpose. Do not misuse the service, interfere with its operation, bypass access controls or infringe another person's rights. Features and availability may change as the service evolves."),
    "acceptable-use": ("Acceptable Use", "Rules for safe, lawful and respectful use of iChat.", "Do not use iChat to facilitate violence, exploitation, harassment, fraud, malware, unauthorized access, privacy violations or infringement of intellectual-property rights. Do not upload content you do not have permission to use. Do not attempt to disrupt the service, evade usage limits, probe systems without authorization or misuse AI providers. We may restrict access or remove content when needed to protect users, the service or comply with law."),
    "cookies": ("Cookies", "How iChat uses cookies and browser storage.", "iChat uses browser storage and cookies where needed for authentication, session continuity, security and user preferences. Blocking essential cookies or clearing browser storage may sign you out or affect features. Optional analytics or measurement technologies, if enabled, should be disclosed before use. You can manage cookies through your browser settings."),
    "refunds": ("Refund Policy", "Cancellation and refund information for iChat purchases.", "Where paid plans or purchases are offered, cancellation and refund eligibility depend on the plan terms shown at checkout, the payment provider's rules and applicable consumer law. Cancel recurring billing through the billing controls presented in your account or the payment provider's portal. A cancellation normally prevents the next renewal; it does not by itself imply a refund for a period already started. Contact support with the transaction reference for a review. Mandatory statutory rights are not limited by this policy."),
    "security": ("Security", "Security practices and vulnerability reporting for iChat.", "iChat uses access controls, authenticated sessions and transport security to protect the service. Secrets and provider credentials should be kept private and must not be placed in prompts or shared conversations. Access to operational data is restricted to authorized administration and support needs. No online service can guarantee absolute security. To report a suspected vulnerability, contact the service operator with a clear description and steps to reproduce; do not access, alter or disclose other users' data."),
    "data-rights": ("GDPR & Data Rights", "How to exercise privacy and data-protection rights in relation to iChat.", "Depending on your location and applicable law, you may have rights to request access, correction, deletion, restriction, portability or objection to certain processing, and to withdraw consent where processing relies on consent. You may exercise available account controls or contact the service operator with your request. We may need to verify your identity and may retain information where required by law or needed to establish, exercise or defend legal claims. You may also complain to your relevant data-protection authority."),
}


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/{policy}", include_in_schema=False)
async def legal_page(policy: str, request: Request) -> Response:
    from html import escape
    from fastapi import HTTPException
    if policy not in _LEGAL_PAGES:
        raise HTTPException(status_code=404)
    label, description, body = _LEGAL_PAGES[policy]
    links = [("privacy", "Privacy"), ("terms", "Terms"), ("acceptable-use", "Acceptable Use"), ("cookies", "Cookies"), ("refunds", "Refund Policy"), ("security", "Security"), ("data-rights", "GDPR & Data Rights")]
    nav = "".join('<a href="/{0}"{1}>{2}</a>'.format(slug, ' aria-current="page"' if slug == policy else '', name) for slug, name in links)
    markup = """<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{label} | iChat</title><meta name="description" content="{description}"><link rel="stylesheet" href="https://icdn.ibhax.com/latest/ichat-themes.css?v=scrollbars-20261207"><link rel="stylesheet" href="https://icdn.ibhax.com/latest/ichat-ui.css?v=scrollbars-20261207"><style>body{{min-height:100vh;background:var(--bg-0);color:var(--text-1);font-family:Inter,system-ui,sans-serif}}.legal-wrap{{max-width:920px;margin:0 auto;padding:clamp(24px,5vw,64px) 20px}}.legal-brand{{display:inline-block;font-size:1.1rem;font-weight:750;text-decoration:none;margin-bottom:32px}}.legal-nav{{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 28px}}.legal-nav a{{padding:10px 16px;border-radius:12px;background:var(--surface-2);color:var(--text-2);text-decoration:none}}.legal-nav a[aria-current=page]{{background:var(--accent);color:#07110e}}.legal-card{{border:1px solid var(--line);border-radius:22px;padding:clamp(24px,5vw,48px);background:var(--surface-1)}}.legal-card h1{{font-size:clamp(30px,5vw,46px);margin:0 0 12px}}.legal-card p{{line-height:1.8;color:var(--text-2);font-size:1rem}}.legal-foot{{margin-top:28px;color:var(--text-3);font-size:.85rem}}@media(max-width:600px){{.legal-nav a{{font-size:.85rem;padding:9px 12px}}}}</style></head><body><main class="legal-wrap"><a class="legal-brand" href="/">iChat</a><nav class="legal-nav" aria-label="Legal documents">{nav}</nav><article class="legal-card"><h1>{label}</h1><p>{description}</p><p>{body}</p><p>Last reviewed: December 6, 2026.</p></article><p class="legal-foot">iChat · <a href="/">Home</a></p></main></body></html>""".format(label=escape(label), description=escape(description), body=escape(body), nav=nav)
    return Response(markup, media_type="text/html", headers={"Cache-Control": "no-cache"})



@app.get("/sso/logout-frame", include_in_schema=False)
async def sso_logout_frame():
    from fastapi.responses import HTMLResponse
    return HTMLResponse("""<!doctype html><script>
    (async function(){
      var t=localStorage.getItem('nova_user_token')||'';
      try{await fetch('/v1/auth/logout',{method:'POST',headers:t?{'Authorization':'Bearer '+t}:{}})}catch(e){}
      localStorage.removeItem('nova_user_token');localStorage.removeItem('nova_user');
      parent.postMessage({type:'ibhax-logout-complete',service:'ichat'},'https://ibhax.com');
    })();</script>""",headers={"Cache-Control":"no-store"})
