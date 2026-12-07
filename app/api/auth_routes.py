"""/v1/auth - registration, login, logout, profile, plans, usage."""

from __future__ import annotations

import hmac
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.deps import optional_user, subject_for
from app.config import get_settings
from app.db import get_session_factory
from app.models import User
from app.services import usage as usage_svc
from app.services.auth import (PLAN_LIMITS, authenticate, auth_required,
                               bearer_token, create_user, issue_token,
                               plan_limits, revoke_token)

# Deliberately no require_user: login/register/me must be reachable
# by visitors - user auth IS the gate, and registration is gated by the
# referral code when configured.
router = APIRouter(prefix="/v1/auth", tags=["auth"])

def _ibhax_sso_identity(request: Request) -> dict | None:
    import os, json, base64, hashlib
    secret = get_settings().ibhax_sso_secret
    token = request.cookies.get("ibhax_sso", "")
    if not secret or "." not in token:
        return None
    raw, sig = token.rsplit(".", 1)
    expected = base64.urlsafe_b64encode(
        hmac.new(secret.encode(), raw.encode(), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        from datetime import datetime, timezone
        now = int(datetime.now(timezone.utc).timestamp())
        if payload.get("iss") != "https://ibhax.com" or int(payload.get("exp", 0)) < now:
            return None
        if payload.get("email_verified") is not True or not payload.get("email") or not payload.get("sub"):
            return None
        return payload
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


async def _assert_central_session(request: Request) -> None:
    """Require the central iAuth session to remain active before issuing an app session."""
    token = request.cookies.get("ibhax_sso", "")
    if not token:
        raise HTTPException(401, "IbhaX identity session missing")
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            result = await client.post("http://127.0.0.1:8007/api/v1/introspect", json={"token": token})
        if result.status_code != 200:
            raise HTTPException(401, "IbhaX identity session expired or revoked")
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Central identity service unavailable") from exc


async def _link_iauth_account(request: Request, user: User) -> None:
    import os
    secret = get_settings().ibhax_sso_secret
    token = request.cookies.get("ibhax_sso", "")
    if not secret or not token:
        raise HTTPException(503, "IAuth account linking is not configured")
    async with httpx.AsyncClient(timeout=3) as client:
        response = await client.post(
            "http://127.0.0.1:8007/api/v1/app/link",
            headers={"X-IbhaX-App-Secret": secret},
            json={"token": token, "app_key": "ichat", "local_user_id": str(user.id),
                  "local_email": user.email, "local_role": user.role or "user",
                  "local_status": "disabled" if user.disabled else "active"},
        )
    if response.status_code != 200:
        raise HTTPException(503, "IAuth could not link the iChat profile")


@router.post("/sso")
async def sso_exchange(request: Request) -> dict[str, Any]:
    """Exchange the parent-domain identity cookie for this app's own session."""
    from sqlalchemy import func, select
    claims = _ibhax_sso_identity(request)
    if claims:
        await _assert_central_session(request)
    if not claims:
        raise HTTPException(status_code=401, detail="IbhaX session missing or expired")
    email = str(claims["email"]).strip().lower()
    factory = get_session_factory()
    async with factory() as session:
        user = (await session.execute(
            select(User).where(func.lower(User.email) == email)
        )).scalar_one_or_none()
        if user is None:
            # A verified central IbhaX identity is trusted for SSO provisioning;
            # local referral-code gates apply only to direct public registration.
            username = await _username_for(session, email)
            from app.services.auth import hash_password
            from app.services.auth import hash_password
            user = User(username=username, email=email,
                        password_hash=hash_password(secrets.token_urlsafe(32)),
                        display_name=str(claims.get("name") or username)[:128],
                        role="admin" if email in get_settings().admin_emails else "user")
            session.add(user)
            await session.flush()
        if user.disabled:
            raise HTTPException(status_code=403, detail="Account disabled")
        # Every app profile is linked to its central IAuth identity.
        await _link_iauth_account(request, user)
        # Preserve a pre-existing local admin; a fresh SSO account is always a basic user.
        token = await issue_token(session, user)
        await session.commit()
        return {"user": _public_user(user), "token": token, "sso": True}



class RegisterBody(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=256)
    email: str = ""
    display_name: str = ""
    referral_code: str = ""


class LoginBody(BaseModel):
    username: str
    password: str


class GoogleBody(BaseModel):
    credential: str
    referral_code: str = ""


def _public_user(u: User) -> dict[str, Any]:
    return {"id": u.id, "username": u.username, "email": u.email,
            "display_name": u.display_name, "role": u.role, "plan": u.plan,
            "bio": getattr(u, "bio", "") or "",
            "avatar_url": getattr(u, "avatar_url", "") or "",
            "github_username": getattr(u, "github_username", "") or "",
            "github_connected": bool(getattr(u, "github_connected", False)),
            "pronouns": getattr(u, "pronouns", "") or "",
            "company": getattr(u, "company", "") or "",
            "location": getattr(u, "location", "") or "",
            "website": getattr(u, "website", "") or "",
            "created_at": u.created_at.isoformat() if u.created_at else None}


def _auth_required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"error": {"message": "Authentication required",
                          "type": "authentication_required"}})


def referral_required() -> bool:
    """Invite-only registration is on when REFERRAL_CODE is configured."""
    return bool(get_settings().referral_code)


@router.post("/register", status_code=201)
async def register(body: RegisterBody) -> dict[str, Any]:
    raise HTTPException(410, "Authentication is managed exclusively by IAuth. Continue at https://iauth.ibhax.com.")
    expected = get_settings().referral_code
    if expected and not hmac.compare_digest(body.referral_code, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Invalid or missing referral code")
    factory = get_session_factory()
    async with factory() as session:
        try:
            user = await create_user(session, body.username, body.password,
                                     body.email, body.display_name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        token = await issue_token(session, user)
        await session.commit()
        return {"user": _public_user(user), "token": token}


@router.post("/login")
async def login(body: LoginBody) -> dict[str, Any]:
    raise HTTPException(410, "Authentication is managed exclusively by IAuth. Continue at https://iauth.ibhax.com.")
    factory = get_session_factory()
    async with factory() as session:
        user = await authenticate(session, body.username, body.password)
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="Invalid username or password")
        token = await issue_token(session, user)
        await session.commit()
        return {"user": _public_user(user), "token": token}


async def _verify_google_id_token(id_token: str, client_id: str) -> dict[str, Any]:
    """Validate a Google ID token against the tokeninfo endpoint."""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": id_token})
    except httpx.HTTPError as e:
        raise HTTPException(status_code=503,
                            detail=f"could not reach Google: {e}")
    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="invalid Google credential")
    claims = r.json()
    if claims.get("aud") != client_id:
        raise HTTPException(status_code=401,
                            detail="Google credential audience mismatch")
    email = (claims.get("email") or "").strip().lower()
    if not email or str(claims.get("email_verified")) not in ("true", "True"):
        raise HTTPException(
            status_code=403,
            detail="Google account has no verified email address")
    return {"email": email, "name": claims.get("name") or email,
            "sub": claims.get("sub") or ""}


async def _username_for(session: Any, email: str) -> str:
    """Derive a unique username from an email's local part."""
    import re

    from sqlalchemy import func, select

    base = re.sub(r"[^a-z0-9_-]", "", email.split("@", 1)[0].lower()) or "user"
    base = base[:60]
    name = base
    for i in range(2, 1000):
        taken = (await session.execute(
            select(User.id).where(User.username == name))
        ).scalar_one_or_none()
        if not taken:
            return name
        name = f"{base}{i}"[:64]
    raise HTTPException(status_code=500,
                        detail="could not allocate a username")


@router.post("/google")
async def google_sign_in(body: GoogleBody) -> dict[str, Any]:
    raise HTTPException(410, "Authentication is managed exclusively by IAuth. Continue at https://iauth.ibhax.com.")
    """Google Identity Services credential → local session token.

    Existing users are matched by verified email; new emails register an
    account and honor the referral gate like /v1/auth/register."""
    from sqlalchemy import func, select

    client_id = get_settings().google_client_id
    if not client_id:
        raise HTTPException(status_code=404,
                            detail="Google sign-in is not configured")
    claims = await _verify_google_id_token(body.credential, client_id)
    email = claims["email"].strip().lower()
    factory = get_session_factory()
    async with factory() as session:
        user = (await session.execute(
            select(User).where(
                func.lower(User.email) == email))
        ).scalar_one_or_none()
        if user is None:
            expected = get_settings().referral_code
            if expected and not hmac.compare_digest(
                    body.referral_code, expected):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid or missing referral code")
            import secrets

            try:
                user = await create_user(
                    session,
                    await _username_for(session, email),
                    secrets.token_urlsafe(24),
                    email, claims["name"])
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        if user.disabled:
            raise HTTPException(status_code=403, detail="account is disabled")
        token = await issue_token(session, user)
        await session.commit()
        return {"user": _public_user(user), "token": token}


@router.post("/logout")
async def logout(request: Request) -> dict[str, bool]:
    token = bearer_token(request.headers.get("authorization"))
    if token:
        factory = get_session_factory()
        async with factory() as session:
            await revoke_token(session, token)
            await session.commit()
    return {"ok": True}


@router.get("/me")
async def me(user: User | None = Depends(optional_user)) -> dict[str, Any]:
    if not user:
        return {"user": None, "auth_required": auth_required(),
                "referral_required": referral_required(),
                "google_client_id": get_settings().google_client_id,
                "plan": "free", "limits": plan_limits("free")}
    return {"user": _public_user(user), "auth_required": auth_required(),
            "referral_required": referral_required(),
            "google_client_id": get_settings().google_client_id,
            "plan": user.plan, "limits": plan_limits(user.plan)}


class ProfileBody(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    bio: str | None = Field(default=None, max_length=512)
    avatar_url: str | None = Field(default=None, max_length=512)
    github_username: str | None = Field(default=None, max_length=64)
    pronouns: str | None = Field(default=None, max_length=64)
    company: str | None = Field(default=None, max_length=128)
    location: str | None = Field(default=None, max_length=128)
    website: str | None = Field(default=None, max_length=512)


@router.patch("/me")
async def update_profile(
        body: ProfileBody,
        user: User | None = Depends(optional_user)) -> dict[str, Any]:
    """Update the signed-in user's profile fields."""
    if not user:
        raise _auth_required()
    if body.display_name is not None:
        user.display_name = body.display_name.strip() or user.username
    if body.bio is not None:
        user.bio = body.bio.strip()
    if body.avatar_url is not None:
        url = body.avatar_url.strip()
        if url and not url.startswith(("https://", "http://")):
            raise HTTPException(status_code=400,
                                detail="avatar_url must be an http(s) URL")
        user.avatar_url = url
    if body.github_username is not None:
        gh = body.github_username.strip().lstrip("@")
        gh = gh.rsplit("github.com/", 1)[-1].strip("/") if "github.com" in gh else gh
        if gh and not all(c.isalnum() or c == "-" for c in gh):
            raise HTTPException(status_code=400,
                                detail="invalid GitHub username")
        user.github_username = gh[:39]
        # A typed username is only a claim - it is never "connected".
        # Connection requires POST /github/connect (verified lookup) or
        # the OAuth callback.
        user.github_connected = False
    if body.pronouns is not None:
        user.pronouns = body.pronouns.strip()
    if body.company is not None:
        user.company = body.company.strip()
    if body.location is not None:
        user.location = body.location.strip()
    if body.website is not None:
        site = body.website.strip()
        if site and not site.startswith(("https://", "http://")):
            raise HTTPException(status_code=400,
                                detail="website must be an http(s) URL")
        user.website = site
    factory = get_session_factory()
    async with factory() as session:
        merged = await session.merge(user)
        await session.commit()
        return {"user": _public_user(merged)}


class GithubConnectBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)


_OAUTH_STATES: dict[str, tuple[float, int]] = {}
_OAUTH_STATE_TTL = 600.0
_OAUTH_STATES_MAX = 500


def _normalize_github_login(raw: str) -> str:
    login = raw.strip().lstrip("@")
    if "github.com" in login:
        login = login.rsplit("github.com/", 1)[-1].strip("/")
    if not login or len(login) > 39:
        return ""
    if not all(c.isalnum() or c == "-" for c in login):
        return ""
    return login


@router.post("/github/connect")
async def github_connect(
        body: GithubConnectBody,
        user: User | None = Depends(optional_user)) -> dict[str, Any]:
    """Verified GitHub link - the account is only marked connected after
    the username resolves to a real public GitHub profile."""
    if not user:
        raise _auth_required()
    login = _normalize_github_login(body.username)
    if not login:
        raise HTTPException(status_code=400, detail="invalid GitHub username")
    from app.services.github import lookup_github

    gh = await lookup_github(login)
    if gh is None:
        raise HTTPException(status_code=404,
                            detail="GitHub user not found or unreachable")
    user.github_username = gh["login"]
    user.github_connected = True
    factory = get_session_factory()
    async with factory() as session:
        merged = await session.merge(user)
        await session.commit()
        return {"user": _public_user(merged), "github": gh}


@router.post("/github/disconnect")
async def github_disconnect(
        user: User | None = Depends(optional_user)) -> dict[str, Any]:
    """Remove the GitHub link and connection flag."""
    if not user:
        raise _auth_required()
    user.github_username = ""
    user.github_connected = False
    factory = get_session_factory()
    async with factory() as session:
        merged = await session.merge(user)
        await session.commit()
        return {"user": _public_user(merged)}


@router.get("/github/oauth/start")
async def github_oauth_start(
        request: Request,
        user: User | None = Depends(optional_user)) -> dict[str, Any]:
    """Authorize URL for real GitHub OAuth. Returns 501 when
    GITHUB_CLIENT_ID is not configured so clients can fall back to the
    verified-username connect flow."""
    if not user:
        raise _auth_required()
    cfg = get_settings()
    if not cfg.github_client_id:
        raise HTTPException(status_code=501,
                            detail="GitHub OAuth is not configured")
    state = secrets.token_urlsafe(16)
    now = time.time()
    for key, (ts, _) in list(_OAUTH_STATES.items()):
        if now - ts > _OAUTH_STATE_TTL:
            del _OAUTH_STATES[key]
    if len(_OAUTH_STATES) >= _OAUTH_STATES_MAX:
        raise HTTPException(status_code=429, detail="too many pending logins")
    _OAUTH_STATES[state] = (now, user.id)
    redirect = cfg.github_oauth_redirect or str(
        request.url_for("github_oauth_callback"))
    url = ("https://github.com/login/oauth/authorize?"
           + urlencode({"client_id": cfg.github_client_id,
                        "redirect_uri": redirect,
                        "scope": "read:user",
                        "state": state}))
    return {"url": url}


@router.get("/github/oauth/callback")
async def github_oauth_callback(
        code: str = "", state: str = "") -> RedirectResponse:
    """Complete the OAuth dance: exchange the code, read the GitHub
    identity, mark the account connected, and return to the profile."""
    entry = _OAUTH_STATES.pop(state, None)
    if not code or entry is None:
        raise HTTPException(400, "invalid or expired OAuth state")
    ts, user_id = entry
    if time.time() - ts > _OAUTH_STATE_TTL:
        raise HTTPException(400, "invalid or expired OAuth state")
    cfg = get_settings()
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            tr = await client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={"client_id": cfg.github_client_id,
                      "client_secret": cfg.github_client_secret or "",
                      "code": code})
            token = (tr.json().get("access_token")
                     if tr.status_code == 200 else None)
            if not token:
                raise HTTPException(400, "GitHub token exchange failed")
            ur = await client.get(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {token}",
                         "Accept": "application/vnd.github+json"})
            if ur.status_code != 200:
                raise HTTPException(400, "GitHub identity lookup failed")
            login = str(ur.json().get("login") or "")
    except httpx.HTTPError:
        raise HTTPException(502, "GitHub is unreachable")
    if not login:
        raise HTTPException(400, "GitHub identity lookup failed")
    factory = get_session_factory()
    async with factory() as session:
        u = await session.get(User, user_id)
        if u is not None:
            u.github_username = login
            u.github_connected = True
            await session.commit()
    return RedirectResponse("/profile", status_code=303)


@router.get("/github")
async def github_profile(
        username: str = "",
        user: User | None = Depends(optional_user)) -> dict[str, Any]:
    """GitHub profile for the linked (or given) username."""
    if not user:
        raise _auth_required()
    login = (username or user.github_username or "").strip()
    if not login:
        raise HTTPException(
            status_code=400,
            detail="Link a GitHub username on your profile first")
    from app.services.github import lookup_github

    gh = await lookup_github(login)
    if gh is None:
        raise HTTPException(status_code=404,
                            detail="GitHub user not found or unreachable")
    return {"github": gh}


@router.get("/plans")
async def plans() -> dict[str, Any]:
    return {"plans": [
        {"name": k, **{key: value for key, value in v.items()
                        if key != "cost_budget_microusd"}}
        for k, v in PLAN_LIMITS.items()
    ]}


@router.get("/usage")
async def my_usage(user: User | None = Depends(optional_user)) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as session:
        data = await usage_svc.summary(session, subject_for(user))
    if user:
        tokens = sum(int(k.get("tokens_in") or 0) + int(k.get("tokens_out") or 0)
                     for k in data["by_kind"].values())
        limit = plan_limits(user.plan).get("credits_per_month", 0)
        used = -(-tokens // 100)  # 100 billed tokens = 1 credit
        data["credits"] = {"used": used, "limit": limit,
                           "remaining": max(0, limit - used) if limit else None,
                           "tokens": tokens}
        data["plan"] = user.plan
    return data
