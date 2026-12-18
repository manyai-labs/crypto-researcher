"""Authenticated real-time WebSocket broadcaster (`/ws/live`, CRUX-32).

Streams live Hyperliquid mark prices, open-journal live Decimal PnL summaries, and worker health
every 2 seconds directly to the cockpit UI with zero REST polling overhead.
"""

from __future__ import annotations

import asyncio
import hmac
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..auth import SESSION_COOKIE_NAME, is_auth_enabled, verify_session_token
from ..context import DashboardContext, build_journal_payload, resolve_live_marks_for_dashboard


def _is_ws_authorized(websocket: WebSocket) -> bool:
    if not is_auth_enabled():
        return True
    if verify_session_token(websocket.cookies.get(SESSION_COOKIE_NAME)):
        return True
    admin_token = os.getenv("CRUX_ADMIN_TOKEN", "").strip()
    if admin_token:
        auth_header = websocket.headers.get("authorization", "").strip()
        expected = f"Bearer {admin_token}"
        if hmac.compare_digest(auth_header.encode("utf-8"), expected.encode("utf-8")):
            return True
    return False


def build_ws_router(ctx: DashboardContext) -> APIRouter:
    router = APIRouter(tags=["realtime-ws"])

    @router.websocket("/ws/live")
    async def ws_live_stream(websocket: WebSocket) -> None:
        if not _is_ws_authorized(websocket):
            await websocket.close(code=4401, reason="Authentication required")
            return
        await websocket.accept()
        try:
            interval_sec = max(1.0, min(15.0, float(websocket.query_params.get("interval", "2"))))
        except ValueError:
            interval_sec = 2.0

        try:
            while True:
                store = ctx.get_store()
                marks = await resolve_live_marks_for_dashboard(store, use_rest_fallback=False)
                journal = await build_journal_payload(
                    store=store,
                    status="OPEN",
                    live_prices=True,
                    mark_overrides=marks,
                )
                worker = ctx.get_worker_health_snapshot()
                # Include marks for open positions + major benchmarks (BTC, ETH, SOL, HYPE)
                open_syms = {str(t["asset_symbol"]).upper() for t in journal["trades"]}
                featured_syms = open_syms | {"BTC", "ETH", "SOL", "HYPE", "TAO", "AAVE"}
                filtered_marks: dict[str, str] = {
                    sym: str(px) for sym, px in marks.items() if sym in featured_syms
                }
                payload: dict[str, Any] = {
                    "type": "tick",
                    "ts_utc": datetime.now(timezone.utc).isoformat(),
                    "marks": filtered_marks,
                    "marks_total": len(marks),
                    "journal_summary": journal["summary"],
                    "open_trades": journal["trades"],
                    "worker": {
                        "backend": worker["backend"],
                        "worker_alive": worker["worker_alive"],
                        "heartbeat_age_sec": worker["heartbeat_age_sec"],
                        "ws_connected": bool((worker.get("worker_detail") or {}).get("ws", {}).get("connected", False)),
                    },
                }
                await websocket.send_json(payload)
                # Wait up to interval_sec while reacting cleanly to client disconnect/ping frames
                try:
                    msg = await asyncio.wait_for(websocket.receive_text(), timeout=interval_sec)
                    if msg.strip().lower() == "ping":
                        await websocket.send_json({"type": "pong", "ts_utc": datetime.now(timezone.utc).isoformat()})
                except asyncio.TimeoutError:
                    continue
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            try:
                await websocket.close(code=1011)
            except Exception:
                pass

    return router
