"""Authentication, landing page, static assets, and public showcase router (CRUX-32)."""

from __future__ import annotations

import mimetypes
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from ..auth import (
    LOGIN_PAGE_HTML,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    create_session_token,
    is_auth_enabled,
    sanitize_next_url,
    verify_credentials,
    verify_session_token,
)
from ..context import (
    _LANDING_FALLBACK_HTML,
    _LANDING_MIME_TYPES,
    _SHOWCASE_CACHE_TTL_SEC,
    STATIC_DIR,
    DashboardContext,
    LoginRequest,
    _resolve_landing_asset_path,
    _resolve_static_asset_path,
)


def build_auth_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["auth-and-static"])

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, next: str | None = Query(None)) -> Any:
        safe_next = sanitize_next_url(next, default="/app")
        if not is_auth_enabled():
            return RedirectResponse(url=safe_next, status_code=303)
        if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
            return RedirectResponse(url=safe_next, status_code=303)
        return HTMLResponse(LOGIN_PAGE_HTML)

    @router.post("/api/auth/login")
    async def api_auth_login(req: LoginRequest, request: Request) -> JSONResponse:
        if not is_auth_enabled():
            return JSONResponse({"status": "ok", "auth_enabled": False})
        xff_parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        client_ip = xff_parts[-1] if xff_parts else (request.client.host if request.client else "unknown")
        account_key = f"acct:{req.username.strip().lower()}"
        if ctx.login_limiter.is_blocked(client_ip) or ctx.login_limiter.is_blocked(account_key):
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many failed sign-in attempts. Please wait 15 minutes and try again."},
            )
        if not verify_credentials(req.username, req.password):
            ctx.login_limiter.record_failure(client_ip)
            ctx.login_limiter.record_failure(account_key)
            return JSONResponse(status_code=401, content={"detail": "Invalid username or password."})
        ctx.login_limiter.record_success(client_ip)
        ctx.login_limiter.record_success(account_key)
        token = create_session_token(req.username.strip())
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").strip().lower() == "https"
        )
        resp = JSONResponse({"status": "ok", "username": req.username.strip()})
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_SEC,
            httponly=True,
            secure=is_https,
            samesite="lax",
            path="/",
        )
        return resp

    @router.post("/api/auth/logout")
    async def api_auth_logout() -> JSONResponse:
        resp = JSONResponse({"status": "ok"})
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @router.get("/", response_class=HTMLResponse)
    def landing_index() -> HTMLResponse:
        landing_html = ctx.landing_dir / "index.html"
        if landing_html.is_file():
            return HTMLResponse(landing_html.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
        return HTMLResponse(_LANDING_FALLBACK_HTML, headers={"Cache-Control": "no-cache"})

    @router.get("/app", response_class=HTMLResponse)
    def cockpit_app() -> HTMLResponse:
        # Serve React 19 Vite cockpit bundle when compiled; fallback cleanly to legacy index.html
        cockpit_html = ctx.cockpit_dir / "index.html"
        if cockpit_html.is_file():
            return HTMLResponse(cockpit_html.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @router.get("/cockpit-assets/{asset_path:path}")
    def cockpit_assets(asset_path: str) -> FileResponse:
        target = _resolve_static_asset_path(ctx.cockpit_dir, asset_path)
        ext = target.suffix.lower()
        media_type = _LANDING_MIME_TYPES.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        cache_control = (
            "public, max-age=31536000, immutable"
            if asset_path.startswith("assets/")
            else ("no-cache" if ext == ".html" else "public, max-age=3600")
        )
        return FileResponse(path=target, media_type=media_type, headers={"Cache-Control": cache_control})

    @router.get("/dashboard")
    async def dashboard_redirect() -> RedirectResponse:
        return RedirectResponse(url="/app", status_code=302)

    @router.get("/landing-assets/{asset_path:path}")
    def landing_assets(asset_path: str) -> FileResponse:
        target = _resolve_landing_asset_path(ctx.landing_dir, asset_path)
        ext = target.suffix.lower()
        media_type = _LANDING_MIME_TYPES.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        cache_control = (
            "public, max-age=31536000, immutable"
            if asset_path.startswith("assets/")
            else ("no-cache" if ext == ".html" else "public, max-age=3600")
        )
        return FileResponse(path=target, media_type=media_type, headers={"Cache-Control": cache_control})

    @router.get("/api/public/showcase")
    def api_public_showcase() -> JSONResponse:
        def _current_cache_key() -> tuple[int | None, int | None, int | None, int | None]:
            reg_path = ctx.vault_dir / "registry.yaml"
            reg_st = reg_path.stat() if reg_path.is_file() else None
            led_st = ctx.ledger_path.stat() if ctx.ledger_path.is_file() else None
            return (
                reg_st.st_mtime_ns if reg_st else None,
                reg_st.st_size if reg_st else None,
                led_st.st_mtime_ns if led_st else None,
                led_st.st_size if led_st else None,
            )

        def _get_cached_payload(
            key: tuple[int | None, int | None, int | None, int | None],
        ) -> dict[str, Any] | None:
            now_mono = time.monotonic()
            with ctx.showcase_cache_lock:
                cached_payload = ctx.showcase_cache["payload"]
                if (
                    cached_payload is not None
                    and ctx.showcase_cache["key"] == key
                    and now_mono < float(ctx.showcase_cache["expires_at"])
                ):
                    return cached_payload
            return None

        cache_key = _current_cache_key()
        cached = _get_cached_payload(cache_key)
        if cached is not None:
            return JSONResponse(cached, headers={"Cache-Control": "public, max-age=15"})

        with ctx.showcase_build_lock:
            cache_key = _current_cache_key()
            cached = _get_cached_payload(cache_key)
            if cached is not None:
                return JSONResponse(cached, headers={"Cache-Control": "public, max-age=15"})
            from .. import app as _dash_app

            payload = _dash_app._build_public_showcase_payload(vault_dir=ctx.vault_dir, ledger_path=ctx.ledger_path)
            with ctx.showcase_cache_lock:
                ctx.showcase_cache["key"] = cache_key
                ctx.showcase_cache["expires_at"] = time.monotonic() + _SHOWCASE_CACHE_TTL_SEC
                ctx.showcase_cache["payload"] = payload
        return JSONResponse(payload, headers={"Cache-Control": "public, max-age=15"})

    @router.get("/static/vendor/lightweight-charts.standalone.production.js")
    async def static_vendor_lightweight_charts() -> FileResponse:
        asset_path = STATIC_DIR / "vendor" / "lightweight-charts.standalone.production.js"
        if not asset_path.is_file():
            raise HTTPException(status_code=404, detail="Vendored Lightweight Charts bundle not found")
        return FileResponse(
            path=asset_path,
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    return router
