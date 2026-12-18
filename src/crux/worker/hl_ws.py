"""Read-only Hyperliquid WebSocket `allMids` live Decimal mark-price stream (CRUX-32).

Hard Invariants:
- 100% read-only public market data (`wss://api.hyperliquid.xyz/ws`); zero wallet signing or private keys.
- All prices parsed strictly into `decimal.Decimal` (zero float conversion; non-finite/non-positive skipped).
- Automatic exponential reconnect backoff (1s -> 30s) with clean asyncio cancellation.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

HYPERLIQUID_WS_URL = "wss://api.hyperliquid.xyz/ws"
_SUBSCRIBE_ALL_MIDS = json.dumps({"method": "subscribe", "subscription": {"type": "allMids"}})
_PING_PAYLOAD = json.dumps({"method": "ping"})


def parse_all_mids_message(raw_message: str | bytes) -> dict[str, Decimal]:
    """Parse a Hyperliquid WebSocket `allMids` JSON frame into exact positive `Decimal` mark prices."""
    try:
        text = raw_message.decode("utf-8") if isinstance(raw_message, bytes) else str(raw_message)
        doc = json.loads(text)
    except Exception:
        return {}
    if not isinstance(doc, dict) or doc.get("channel") != "allMids":
        return {}
    data = doc.get("data")
    if not isinstance(data, dict):
        return {}
    mids = data.get("mids")
    if not isinstance(mids, dict):
        return {}
    out: dict[str, Decimal] = {}
    for raw_sym, raw_px in mids.items():
        sym = str(raw_sym or "").strip().upper()
        if not sym or sym.startswith("@"):
            continue
        try:
            px = Decimal(str(raw_px))
        except (InvalidOperation, ValueError):
            continue
        if px.is_finite() and px > Decimal("0"):
            out[sym] = px
    return out


class HyperliquidMarkStream:
    """Persistent async WebSocket client streaming live Hyperliquid mid/mark prices with throttled callbacks."""

    def __init__(
        self,
        *,
        ws_url: str = HYPERLIQUID_WS_URL,
        on_ticks: Callable[[dict[str, Decimal], datetime], Awaitable[None]] | None = None,
        callback_min_interval_sec: float = 2.0,
        ping_interval_sec: float = 25.0,
        stale_timeout_sec: float = 60.0,
        max_backoff_sec: float = 30.0,
    ) -> None:
        self.ws_url = ws_url
        self.on_ticks = on_ticks
        self.callback_min_interval_sec = max(0.2, float(callback_min_interval_sec))
        self.ping_interval_sec = max(5.0, float(ping_interval_sec))
        self.stale_timeout_sec = max(10.0, float(stale_timeout_sec))
        self.max_backoff_sec = max(2.0, float(max_backoff_sec))

        self.latest_mids: dict[str, Decimal] = {}
        self.connected: bool = False
        self.messages_received: int = 0
        self.reconnects: int = 0
        self.last_tick_utc: datetime | None = None
        self.last_error: str | None = None
        self._stop_event = asyncio.Event()
        self._last_callback_mono: float | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def snapshot_status(self) -> dict[str, Any]:
        return {
            "ws_url": self.ws_url,
            "connected": self.connected,
            "symbols_tracked": len(self.latest_mids),
            "messages_received": self.messages_received,
            "reconnects": self.reconnects,
            "last_tick_utc": self.last_tick_utc.isoformat() if self.last_tick_utc else None,
            "last_error": self.last_error,
        }

    async def _dispatch_ticks(self, parsed: dict[str, Decimal], now: datetime) -> None:
        if not parsed:
            return
        self.latest_mids.update(parsed)
        self.messages_received += 1
        self.last_tick_utc = now
        if self.on_ticks is None:
            return
        mono = time.monotonic()
        if self._last_callback_mono is None or (mono - self._last_callback_mono) >= self.callback_min_interval_sec:
            self._last_callback_mono = mono
            try:
                await self.on_ticks(dict(self.latest_mids), now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"on_ticks: {type(exc).__name__}: {str(exc)[:140]}"

    async def run_forever(self) -> None:
        """Maintain persistent Hyperliquid WS connection with exponential backoff until `stop()` or cancel."""
        import websockets

        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=self.ping_interval_sec,
                    ping_timeout=15.0,
                    close_timeout=5.0,
                    max_size=4 * 1024 * 1024,
                ) as ws:
                    self.connected = True
                    self.last_error = None
                    backoff = 1.0
                    await ws.send(_SUBSCRIBE_ALL_MIDS)

                    last_ping = time.monotonic()
                    last_parsed_mono = time.monotonic()
                    while not self._stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                        except asyncio.TimeoutError:
                            now_m = time.monotonic()
                            if (now_m - last_parsed_mono) >= self.stale_timeout_sec:
                                raise TimeoutError(
                                    f"Hyperliquid WS feed stale for {int(now_m - last_parsed_mono)}s without allMids ticks"
                                ) from None
                            if (now_m - last_ping) >= self.ping_interval_sec:
                                await ws.send(_PING_PAYLOAD)
                                last_ping = now_m
                            continue
                        parsed = parse_all_mids_message(raw)
                        if parsed:
                            last_parsed_mono = time.monotonic()
                            await self._dispatch_ticks(parsed, datetime.now(timezone.utc))
                        elif (time.monotonic() - last_parsed_mono) >= self.stale_timeout_sec:
                            raise TimeoutError("Hyperliquid WS frames received without valid allMids ticks")
            except asyncio.CancelledError:
                self.connected = False
                raise
            except Exception as exc:
                self.connected = False
                self.reconnects += 1
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(self.max_backoff_sec, backoff * 2.0)
        self.connected = False
