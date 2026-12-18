"""Authenticated real-time WebSocket broadcaster (`/ws/live`, CRUX-32).

Security & Reliability Invariants:
- Re-verifies session cookie / Bearer `CRUX_ADMIN_TOKEN` BEFORE accept AND on every tick (`4401` on expiry).
- Enforces `CRUX_PUBLIC_READONLY=1` on WebSockets: omits private `journal_summary` & `open_trades` unless
  caller holds a valid `Authorization: Bearer <CRUX_ADMIN_TOKEN>`.
- Enforces a monotonic tick deadline so client text frames cannot bypass the minimum tick interval or DoS the DB.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..auth import SESSION_COOKIE_NAME, is_auth_enabled, verify_session_token
from ..context import DashboardContext, build_journal_payload, resolve_live_marks_for_dashboard

logger = logging.getLogger(__name__)
_MAX_WS_CONNECTIONS = 32


def _has_valid_admin_bearer(websocket: WebSocket) -> bool:
    admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
    if not admin_token:
        return False
    auth_header = websocket.headers.get("authorization", "").strip()
    expected = f"Bearer {admin_token}"
    return hmac.compare_digest(auth_header.encode("utf-8"), expected.encode("utf-8"))


def _is_ws_authorized(websocket: WebSocket) -> bool:
    if not is_auth_enabled():
        return True
    if verify_session_token(websocket.cookies.get(SESSION_COOKIE_NAME)):
        return True
    return _has_valid_admin_bearer(websocket)


def _can_read_private_journal(websocket: WebSocket) -> bool:
    if os.getenv("CRUX_PUBLIC_READONLY", "").strip() != "1":
        return True
    return _has_valid_admin_bearer(websocket)


def build_ws_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["realtime-ws"])
    active_conns = {"count": 0}

    @router.websocket("/ws/live")
    async def ws_live_stream(websocket: WebSocket) -> None:
        if not _is_ws_authorized(websocket):
            await websocket.close(code=4401, reason="Authentication required")
            return
        if active_conns["count"] >= _MAX_WS_CONNECTIONS:
            await websocket.close(code=1013, reason="Too many active live streams")
            return

        await websocket.accept()
        active_conns["count"] += 1
        try:
            interval_sec = max(1.0, min(15.0, float(websocket.query_params.get("interval", "2"))))
        except ValueError:
            interval_sec = 2.0

        try:
            while True:
                # Re-verify session/Bearer token before every tick so revoked/expired sessions disconnect cleanly (#17)
                if not _is_ws_authorized(websocket):
                    await websocket.close(code=4401, reason="Session expired")
                    return

                include_private_journal = _can_read_private_journal(websocket)
                store = ctx.get_store()
                worker = await asyncio.to_thread(ctx.get_worker_health_snapshot)
                open_syms: set[str] = set()
                if include_private_journal:
                    raw_open = await asyncio.to_thread(store.list_journal_trades, status="OPEN", limit=0)
                    open_syms = {str(t["asset_symbol"]).upper() for t in raw_open}

                # Use worker-populated live marks, merging bounded-timeout REST fallback if worker is idle or missing an open symbol
                try:
                    marks = await asyncio.wait_for(
                        resolve_live_marks_for_dashboard(
                            store,
                            use_rest_fallback=(not bool(worker.get("worker_alive"))) or bool(open_syms),
                            required_symbols=open_syms or None,
                        ),
                        timeout=4.0,
                    )
                except Exception:
                    marks = await asyncio.to_thread(store.get_live_mark_prices, max_age_sec=90)

                journal_summary: dict[str, Any] | None = None
                open_trades: list[dict[str, Any]] | None = None
                if include_private_journal:
                    journal = await build_journal_payload(
                        store=store,
                        status="OPEN",
                        live_prices=True,
                        mark_overrides=marks,
                    )
                    journal_summary = journal["summary"]
                    trades_list: list[dict[str, Any]] = list(journal["trades"])
                    open_trades = trades_list
                    open_syms = {str(t["asset_symbol"]).upper() for t in trades_list}

                featured_syms = open_syms | {"BTC", "ETH", "SOL", "HYPE", "TAO", "AAVE"}
                filtered_marks: dict[str, str] = {
                    sym: str(px) for sym, px in marks.items() if sym in featured_syms
                }
                payload: dict[str, Any] = {
                    "type": "tick",
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                    "marks": filtered_marks,
                    "marks_total": len(marks),
                    "private_journal_redacted": not include_private_journal,
                    "journal_summary": journal_summary,
                    "open_trades": open_trades,
                    "worker": {
                        "backend": worker["backend"],
                        "worker_alive": worker["worker_alive"],
                        "heartbeat_age_sec": worker["heartbeat_age_sec"],
                        "ws_connected": bool((worker.get("worker_detail") or {}).get("ws", {}).get("connected", False)),
                    },
                }
                await websocket.send_json(payload)

                # Monotonic deadline receive loop: answers pings without letting client frames flood ticks (#16)
                deadline = time.monotonic() + interval_sec
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        msg = await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
                        if msg.strip().lower() == "ping":
                            await websocket.send_json({"type": "pong", "ts_utc": datetime.now(timezone.utc).isoformat()})
                    except asyncio.TimeoutError:
                        break
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("ws_live_stream encountered an unexpected error")
            try:
                await websocket.close(code=1011)
            except Exception:
                pass
        finally:
            active_conns["count"] = max(0, active_conns["count"] - 1)

    return router
