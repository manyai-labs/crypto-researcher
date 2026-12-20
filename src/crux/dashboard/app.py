"""FastAPI Backend serving the Crux Intelligence Console — Modular Router Composition (CRUX-32)."""

from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..llm import load_local_env
from ..opportunities.charts import fetch_live_hl_mark_prices
from .auth import (
    SESSION_COOKIE_NAME,
    is_auth_enabled,
    sanitize_next_url,
    verify_session_token,
)
from .context import (
    COCKPIT_DIR,
    LANDING_DIR,
    STATIC_DIR,
    AddProtocolRequest,
    DashboardContext,
    JournalCloseRequest,
    JournalOpenRequest,
    LoginRequest,
    PortfolioItemRequest,
    RatchetProposeRequest,
    WatchdogLoopController,
    WatchdogToggleRequest,
    _build_public_showcase_payload,
    _dossier_eval_timestamp,
    _resolve_landing_asset_path,
)
from .routes import (
    build_arena_router,
    build_auth_router,
    build_backtest_router,
    build_journal_router,
    build_opportunities_router,
    build_portfolio_router,
    build_system_router,
    build_vault_router,
    build_ws_router,
)

__all__ = [
    "AddProtocolRequest",
    "COCKPIT_DIR",
    "DashboardContext",
    "JournalCloseRequest",
    "JournalOpenRequest",
    "LANDING_DIR",
    "LoginRequest",
    "PortfolioItemRequest",
    "RatchetProposeRequest",
    "STATIC_DIR",
    "WatchdogLoopController",
    "WatchdogToggleRequest",
    "_build_public_showcase_payload",
    "_dossier_eval_timestamp",
    "_resolve_landing_asset_path",
    "create_dashboard_app",
    "fetch_live_hl_mark_prices",
]


def create_dashboard_app(
    *,
    vault_dir: Path = Path("crux-vault"),
    ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
    db_path: Path = Path(".crux-runtime/crux.db"),
    shadow_db_path: Path = Path(".crux-runtime/shadow_ratchet.db"),
    landing_dir: Path | None = None,
    cockpit_dir: Path | None = None,
    database_url: str | None = None,
) -> FastAPI:
    """Create the modular stateless FastAPI application with auth guards and `/ws/live` support."""
    load_local_env()
    resolved_landing_dir = landing_dir if landing_dir is not None else LANDING_DIR
    resolved_cockpit_dir = cockpit_dir if cockpit_dir is not None else COCKPIT_DIR
    watchdog_ctrl = WatchdogLoopController(
        vault_dir=vault_dir,
        db_path=db_path,
        ledger_path=ledger_path,
        shadow_db_path=shadow_db_path,
        database_url=database_url,
    )
    ctx = DashboardContext(
        vault_dir=vault_dir,
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=shadow_db_path,
        landing_dir=resolved_landing_dir,
        cockpit_dir=resolved_cockpit_dir,
        watchdog_ctrl=watchdog_ctrl,
        database_url=database_url,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # When CRUX_EXTERNAL_WORKER=1 (dedicated crux-worker service), keep dashboard API purely stateless!
        external_worker = os.getenv("CRUX_EXTERNAL_WORKER", "").strip() == "1"
        if not external_worker and os.getenv("CRUX_AUTOSTART_WATCHDOG", "").strip() == "1":
            raw_scope = os.getenv("CRUX_WATCHDOG_SCOPE", "portfolio").strip().lower()
            scope = raw_scope if raw_scope in {"portfolio", "selected", "all"} else "portfolio"
            try:
                interval_sec = max(30, min(86400, int(os.getenv("CRUX_WATCHDOG_INTERVAL_SEC", "300").strip())))
            except ValueError:
                interval_sec = 300
            notify = os.getenv("CRUX_WATCHDOG_NOTIFY", "1").strip() != "0"
            await watchdog_ctrl.start(interval_sec=interval_sec, scope=scope, notify=notify)
        yield
        await watchdog_ctrl.stop()

    app = FastAPI(title="Crux v3 Intelligence Console", version="0.3.0", lifespan=lifespan)
    app.state.crux_ctx = ctx

    app.include_router(build_auth_router(ctx))
    app.include_router(build_vault_router(ctx))
    app.include_router(build_portfolio_router(ctx))
    app.include_router(build_opportunities_router(ctx))
    app.include_router(build_journal_router(ctx))
    app.include_router(build_backtest_router(ctx))
    app.include_router(build_arena_router(ctx))
    app.include_router(build_system_router(ctx))
    app.include_router(build_ws_router(ctx))

    # --- Public Read-Only Middleware (`CRUX_PUBLIC_READONLY=1`, Slice 5) ---
    @app.middleware("http")
    async def public_readonly_guard(request: Request, call_next: Any) -> Any:
        is_readonly = os.getenv("CRUX_PUBLIC_READONLY", "").strip() == "1"
        path = request.url.path
        method = request.method.upper()
        if path in {"/api/auth/login", "/api/auth/logout", "/api/telegram/webhook"}:
            return await call_next(request)
        if path == "/api/public/showcase" and method in {"GET", "HEAD", "OPTIONS"}:
            return await call_next(request)
        is_private_data = (
            path == "/api/journal"
            or path.startswith("/api/journal/")
            or path == "/api/wallets"
            or path.startswith("/api/wallets/")
            or path == "/api/backtest"
            or path.startswith("/api/backtest/")
        )
        is_mutating = method not in {"GET", "HEAD", "OPTIONS"}
        if is_readonly and (is_mutating or is_private_data):
            admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
            auth_header = request.headers.get("authorization", "").strip()
            expected = f"Bearer {admin_token}"
            if not admin_token or not hmac.compare_digest(
                auth_header.encode("utf-8"), expected.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Dashboard is running in CRUX_PUBLIC_READONLY=1 mode. Mutating endpoints and private Trade Journal require Authorization: Bearer <CRUX_ADMIN_TOKEN>."
                    },
                )
        return await call_next(request)

    # --- Session Cookie Auth Guard (Registered after readonly so it executes outermost first) ---
    @app.middleware("http")
    async def session_auth_guard(request: Request, call_next: Any) -> Any:
        if not is_auth_enabled():
            return await call_next(request)
        path = request.url.path
        method = request.method.upper()
        if (
            path in {
                "/",
                "/healthz",
                "/login",
                "/api/auth/login",
                "/api/auth/logout",
                "/api/telegram/webhook",
                "/favicon.ico",
                "/static/vendor/lightweight-charts.standalone.production.js",
            }
            or (path == "/api/public/showcase" and method in {"GET", "HEAD", "OPTIONS"})
            or path.startswith("/landing-assets/")
        ):
            return await call_next(request)

        if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
            return await call_next(request)

        admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
        if admin_token:
            auth_header = request.headers.get("authorization", "").strip()
            expected = f"Bearer {admin_token}"
            if hmac.compare_digest(auth_header.encode("utf-8"), expected.encode("utf-8")):
                return await call_next(request)

        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"detail": "Authentication required."})
        target_path = path if not request.url.query else f"{path}?{request.url.query}"
        safe_next = sanitize_next_url(target_path, default="/app")
        login_url = f"/login?next={quote(safe_next, safe='/')}"
        return RedirectResponse(url=login_url, status_code=303)

    return app
