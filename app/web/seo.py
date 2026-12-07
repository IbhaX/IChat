"""Search-engine and social metadata for every server-rendered page.

`render_page` calls :func:`seo_head` and injects the result into `<head>`,
so each page gets a consistent title, description, robots directive,
canonical URL, Open Graph / Twitter card tags and, for the landing page,
JSON-LD structured data. Only pages marked ``indexable`` are offered to
search engines; everything behind sign-in is ``noindex``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from html import escape

from starlette.requests import Request

SITE_NAME = "iChat"
DEFAULT_DESCRIPTION = (
    "iChat is one AI workspace for every model: automatic failover across "
    "providers, rich structured answers, deep research, agents and roleplay."
)
OG_IMAGE = "/static/img/logo.png"          # 1200x800
OG_IMAGE_WIDTH, OG_IMAGE_HEIGHT = 1200, 800
THEME_COLOR = "#080b14"


@dataclass(frozen=True)
class PageSEO:
    title: str
    description: str = DEFAULT_DESCRIPTION
    indexable: bool = False


PAGES: dict[str, PageSEO] = {
    "landing.html": PageSEO(
        "iChat | Every AI model in one workspace",
        "Chat with every leading AI model in one workspace. iChat routes "
        "across providers with automatic failover, renders rich structured "
        "answers, and runs deep research, agents and roleplay.",
        indexable=True,
    ),
    "login.html": PageSEO(
        "Sign in | iChat",
        "Sign in or create your iChat account to chat with every AI model, "
        "run deep research and build agents in one workspace.",
        indexable=True,
    ),
    "chat.html": PageSEO("Chat | iChat"),
    "dashboard.html": PageSEO("Dashboard | iChat"),
    "keys.html": PageSEO("API Keys | iChat"),
    "settings.html": PageSEO("Settings | iChat"),
    "profile.html": PageSEO("Profile | iChat"),
    "research.html": PageSEO("Research | iChat"),
    "worlds.html": PageSEO("Worlds | iChat"),
    "roleplay.html": PageSEO("The Stage | iChat"),
    "agents.html": PageSEO("Agents | iChat"),
    "skills.html": PageSEO("Skills | iChat"),
    "library.html": PageSEO("Library | iChat"),
    "memory.html": PageSEO("Memory | iChat"),
    "artifacts.html": PageSEO("Artifactory | iChat"),
    "connectors.html": PageSEO("Connectors | iChat"),
    "pay.html": PageSEO("Billing | iChat"),
    "textbook.html": PageSEO("Textbook | iChat Research"),
    "share.html": PageSEO(
        "Shared conversation | iChat",
        "A conversation shared from iChat, the AI workspace for every model.",
    ),
}

# Public paths listed in sitemap.xml: (path, template, changefreq, priority).
SITEMAP_PAGES: tuple[tuple[str, str, str, str], ...] = (
    ("/", "landing.html", "weekly", "1.0"),
    ("/login", "login.html", "monthly", "0.5"),
    ("/privacy", "landing.html", "yearly", "0.3"),
    ("/terms", "landing.html", "yearly", "0.3"),
    ("/acceptable-use", "landing.html", "yearly", "0.3"),
    ("/cookies", "landing.html", "yearly", "0.3"),
    ("/refunds", "landing.html", "yearly", "0.3"),
    ("/security", "landing.html", "yearly", "0.3"),
    ("/data-rights", "landing.html", "yearly", "0.3"),
)


def page_seo(name: str) -> PageSEO:
    return PAGES.get(name) or PageSEO(SITE_NAME)


def public_origin(request: Request | None) -> str:
    """Canonical origin: PUBLIC_BASE_URL, else the (proxied) request host."""
    from app.config import get_settings

    configured = get_settings().public_base_url
    if configured:
        return configured.rstrip("/")
    if request is None:
        return ""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get(
        "host", request.url.netloc)
    return f"{proto.split(',')[0].strip()}://{host.split(',')[0].strip()}"


def robots_header(name: str) -> str | None:
    """Value for the X-Robots-Tag header, or None for indexable pages."""
    return None if page_seo(name).indexable else "noindex, nofollow"


def _structured_data(origin: str, seo: PageSEO) -> str:
    graph = [
        {
            "@type": "Organization",
            "@id": f"{origin}/#org",
            "name": SITE_NAME,
            "url": f"{origin}/",
            "logo": f"{origin}/static/img/ichat-mark-v4-512.png?v=c1",
        },
        {
            "@type": "WebSite",
            "@id": f"{origin}/#website",
            "name": SITE_NAME,
            "url": f"{origin}/",
            "publisher": {"@id": f"{origin}/#org"},
        },
        {
            "@type": "SoftwareApplication",
            "name": SITE_NAME,
            "url": f"{origin}/",
            "applicationCategory": "BusinessApplication",
            "operatingSystem": "Web",
            "description": seo.description,
            "publisher": {"@id": f"{origin}/#org"},
        },
    ]
    payload = json.dumps({"@context": "https://schema.org", "@graph": graph},
                         separators=(",", ":"))
    # Keep the JSON from closing the script element.
    payload = payload.replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def seo_head(name: str, request: Request | None = None) -> str:
    """Build the metadata block for page `name` (without <title>)."""
    seo = page_seo(name)
    origin = public_origin(request)
    path = request.url.path if request is not None else "/"
    url = f"{origin}{path}" if origin else path
    image = f"{origin}{OG_IMAGE}" if origin else OG_IMAGE
    e = lambda value: escape(value, quote=True)  # noqa: E731

    tags = [
        f'<meta name="description" content="{e(seo.description)}">',
        '<meta name="robots" content="'
        + ("index, follow, max-image-preview:large" if seo.indexable
           else "noindex, nofollow") + '">',
        f'<meta name="theme-color" content="{THEME_COLOR}">',
        f'<meta name="application-name" content="{SITE_NAME}">',
        f'<meta name="apple-mobile-web-app-title" content="{SITE_NAME}">',
        '<meta name="mobile-web-app-capable" content="yes">',
        '<link rel="apple-touch-icon" sizes="180x180" href="/static/img/ichat-mark-v4-apple.png?v=c1">',
        '<link rel="manifest" href="/site.webmanifest?v=ichat-install-v5">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        f'<meta property="og:title" content="{e(seo.title)}">',
        f'<meta property="og:description" content="{e(seo.description)}">',
        f'<meta property="og:url" content="{e(url)}">',
        f'<meta property="og:image" content="{e(image)}">',
        f'<meta property="og:image:width" content="{OG_IMAGE_WIDTH}">',
        f'<meta property="og:image:height" content="{OG_IMAGE_HEIGHT}">',
        f'<meta property="og:image:alt" content="{SITE_NAME} logo">',
        '<meta property="og:locale" content="en_US">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{e(seo.title)}">',
        f'<meta name="twitter:description" content="{e(seo.description)}">',
        f'<meta name="twitter:image" content="{e(image)}">',
    ]
    tags.append(
        '<script>'
        'if("serviceWorker"in navigator)'
        'navigator.serviceWorker.register("/sw.js",{scope:"/"});'
        '</script>'
    )
    if seo.indexable:
        tags.append(f'<link rel="canonical" href="{e(url)}">')
    if name == "landing.html" and origin:
        tags.append(_structured_data(origin, seo))
    return "".join(tags)


def web_manifest() -> dict:
    return {
        "name": "iChat",
        "short_name": "iChat",
        "description": DEFAULT_DESCRIPTION,
        "id": "/ichat-pwa-v5",
        "start_url": "/chat?utm_source=pwa&app=ichat-v5",
        "scope": "/",
        "display": "standalone",
        "background_color": THEME_COLOR,
        "theme_color": THEME_COLOR,
        "orientation": "portrait-primary",
        "categories": ["productivity", "utilities"],
        "prefer_related_applications": False,
        "icons": [
            {"src": "/static/img/ichat-mark-v4-192.png?v=c1", "sizes": "192x192",
             "type": "image/png", "purpose": "any"},
            {"src": "/static/img/ichat-mark-v4-512.png?v=c1", "sizes": "512x512",
             "type": "image/png", "purpose": "any"},
            {"src": "/static/img/ichat-mark-v4-512.png?v=c1", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
    }
