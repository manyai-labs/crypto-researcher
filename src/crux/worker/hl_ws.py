"""Read-only Hyperliquid WebSocket `allMids` + bounded `trades` live Decimal stream (CRUX-32 / Stage 3).

Hard Invariants:
- 100% read-only public market data (`wss://api.hyperliquid.xyz/ws`); zero wallet signing or private keys.
- All prices/sizes parsed strictly into `decimal.Decimal` (zero float conversion; non-finite/non-positive skipped).
- Bounded in-memory trade ring buffer (`max_coins <= 32`, `maxlen <= 300` trades/coin, 15m rolling window,
  zero raw tick Postgres writes) powering the MMHP wash-burst detector (`arXiv:2502.04027v1`).
- Automatic exponential reconnect backoff (1s -> 30s) with clean asyncio cancellation.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from ..arena.models import compute_mmhp_washburst_score

HYPERLIQUID_WS_URL = "wss://api.hyperliquid.xyz/ws"
_SUBSCRIBE_ALL_MIDS = json.dumps({"method": "subscribe", "subscription": {"type": "allMids"}})
_PING_PAYLOAD = json.dumps({"method": "ping"})


def _subscribe_trades_payload(coin: str) -> str:
    return json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": coin}})


def _unsubscribe_trades_payload(coin: str) -> str:
    return json.dumps({"method": "unsubscribe", "subscription": {"type": "trades", "coin": coin}})


def parse_trades_message(raw_message: str | bytes) -> list[dict[str, Any]]:
    """Parse a Hyperliquid WebSocket `trades` JSON frame into normalized positive-Decimal trade records."""
    try:
        text = raw_message.decode("utf-8") if isinstance(raw_message, bytes) else str(raw_message)
        doc = json.loads(text)
    except Exception:
        return []
    if not isinstance(doc, dict) or doc.get("channel") != "trades":
        return []
    data = doc.get("data")
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        coin = str(item.get("coin") or "").strip().upper()
        if not coin or coin.startswith("@"):
            continue
        try:
            px = Decimal(str(item.get("px")))
            sz = Decimal(str(item.get("sz")))
            ts_ms = int(item.get("time") or 0)
        except (InvalidOperation, ValueError, TypeError):
            continue
        if not (px.is_finite() and px > Decimal("0") and sz.is_finite() and sz > Decimal("0") and ts_ms > 0):
            continue
        side = str(item.get("side") or "").strip().upper()
        tid_raw = item.get("tid")
        try:
            tid = int(tid_raw) if tid_raw is not None else None
        except (ValueError, TypeError):
            tid = None
        out.append({"coin": coin, "side": side, "px": px, "sz": sz, "ts_ms": ts_ms, "tid": tid})
    return out


class HyperliquidTradeRingBuffer:
    """Strictly bounded in-memory per-coin trade ring buffer (zero raw tick DB writes)."""

    def __init__(
        self,
        *,
        max_coins: int = 32,
        max_trades_per_coin: int = 1000,
        window_sec: int = 900,
    ) -> None:
        self.max_coins = max(1, min(64, int(max_coins)))
        self.max_trades_per_coin = max(30, min(2000, int(max_trades_per_coin)))
        self.window_sec = max(60, min(3600, int(window_sec)))
        self._buffers: dict[str, deque[dict[str, Any]]] = {}
        self._seen_tids: dict[str, deque[int]] = {}
        self._seen_tid_sets: dict[str, set[int]] = {}
        self._last_updated_ms: dict[str, int] = {}
        self.total_trades_recorded: int = 0

    def record_trades(self, trades: Sequence[dict[str, Any]]) -> int:
        added = 0
        for tr in trades:
            coin = str(tr.get("coin") or "").strip().upper()
            if not coin:
                continue
            if coin not in self._buffers:
                if len(self._buffers) >= self.max_coins:
                    # Evict least-recently-updated coin across ALL buffered coins so RAM stays strictly bounded
                    oldest_coin = min(self._buffers, key=lambda c: self._last_updated_ms.get(c, 0))
                    self._buffers.pop(oldest_coin, None)
                    self._seen_tids.pop(oldest_coin, None)
                    self._seen_tid_sets.pop(oldest_coin, None)
                    self._last_updated_ms.pop(oldest_coin, None)
                self._buffers[coin] = deque(maxlen=self.max_trades_per_coin)
                self._seen_tids[coin] = deque()
                self._seen_tid_sets[coin] = set()
                self._last_updated_ms[coin] = 0
            tid = tr.get("tid")
            if isinstance(tid, int):
                t_set = self._seen_tid_sets[coin]
                if tid in t_set:
                    continue
                t_q = self._seen_tids[coin]
                t_q.append(tid)
                t_set.add(tid)
                while len(t_q) > self.max_trades_per_coin * 2:
                    evicted = t_q.popleft()
                    t_set.discard(evicted)
            self._buffers[coin].append(tr)
            ts_ms = int(tr.get("ts_ms") or 0)
            if ts_ms > self._last_updated_ms.get(coin, 0):
                self._last_updated_ms[coin] = ts_ms
            added += 1
        self.total_trades_recorded += added
        return added

    def retain_coins(self, allowed_coins: Sequence[str]) -> None:
        keep = {c.strip().upper() for c in allowed_coins if c and c.strip()}
        for coin in list(self._buffers):
            if coin not in keep:
                self._buffers.pop(coin, None)
                self._seen_tids.pop(coin, None)
                self._seen_tid_sets.pop(coin, None)
                self._last_updated_ms.pop(coin, None)

    def snapshot_washburst_scores(self, *, now: datetime | None = None) -> dict[str, dict[str, Any]]:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff_ms = int(ref.timestamp() * 1000) - (self.window_sec * 1000)
        out: dict[str, dict[str, Any]] = {}
        for coin, buf in list(self._buffers.items()):
            recent = [tr for tr in buf if int(tr.get("ts_ms") or 0) >= cutoff_ms]
            if not recent:
                continue
            res = compute_mmhp_washburst_score(recent)
            out[coin] = res.to_summary_dict()
        return out

    def snapshot_stats(self) -> dict[str, Any]:
        return {
            "coins_buffered": len(self._buffers),
            "total_trades_recorded": self.total_trades_recorded,
            "buffered_trades_current": sum(len(b) for b in self._buffers.values()),
            "max_coins": self.max_coins,
            "max_trades_per_coin": self.max_trades_per_coin,
        }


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
        initial_trade_coins: Sequence[str] = (),
        max_trade_coins: int = 32,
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
        self.trades_messages_received: int = 0
        self.reconnects: int = 0
        self.last_tick_utc: datetime | None = None
        self.last_error: str | None = None
        self._stop_event = asyncio.Event()
        self._last_callback_mono: float | None = None
        self.max_trade_coins = max(1, min(64, int(max_trade_coins)))
        self.trade_buffer = HyperliquidTradeRingBuffer(max_coins=self.max_trade_coins)
        self._desired_trade_coins: set[str] = set()
        self._subscribed_trade_coins: set[str] = set()
        self.set_trade_coins(initial_trade_coins)

    def set_trade_coins(self, coins: Sequence[str]) -> list[str]:
        """Update bounded set of Hyperliquid coins subscribed on the public `trades` WS channel."""
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in coins:
            c = str(raw or "").strip().upper()
            if not c or c.startswith("@") or c in seen:
                continue
            seen.add(c)
            normalized.append(c)
            if len(normalized) >= self.max_trade_coins:
                break
        self._desired_trade_coins = set(normalized)
        self.trade_buffer.retain_coins(normalized)
        return normalized

    def snapshot_trade_washbursts(self, *, now: datetime | None = None) -> dict[str, dict[str, Any]]:
        """Return compact MMHP wash-burst summaries from the bounded in-memory ring buffer."""
        return self.trade_buffer.snapshot_washburst_scores(now=now)

    def stop(self) -> None:
        self._stop_event.set()

    def snapshot_status(self) -> dict[str, Any]:
        return {
            "ws_url": self.ws_url,
            "connected": self.connected,
            "symbols_tracked": len(self.latest_mids),
            "messages_received": self.messages_received,
            "trades_messages_received": self.trades_messages_received,
            "trade_coins_subscribed": len(self._subscribed_trade_coins),
            "trade_buffer": self.trade_buffer.snapshot_stats(),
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
                    self._subscribed_trade_coins.clear()
                    await ws.send(_SUBSCRIBE_ALL_MIDS)
                    for coin in sorted(self._desired_trade_coins):
                        await ws.send(_subscribe_trades_payload(coin))
                        self._subscribed_trade_coins.add(coin)

                    last_ping = time.monotonic()
                    last_parsed_mono = time.monotonic()
                    while not self._stop_event.is_set():
                        # Incrementally sync desired trade subscriptions without interrupting allMids
                        to_unsub = sorted(self._subscribed_trade_coins - self._desired_trade_coins)
                        for coin in to_unsub:
                            await ws.send(_unsubscribe_trades_payload(coin))
                            self._subscribed_trade_coins.discard(coin)
                        to_sub = sorted(self._desired_trade_coins - self._subscribed_trade_coins)
                        for coin in to_sub:
                            await ws.send(_subscribe_trades_payload(coin))
                            self._subscribed_trade_coins.add(coin)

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
                        else:
                            parsed_trades = parse_trades_message(raw)
                            if parsed_trades:
                                desired_trades = [t for t in parsed_trades if t["coin"] in self._desired_trade_coins]
                                if desired_trades:
                                    self.trades_messages_received += 1
                                    self.trade_buffer.record_trades(desired_trades)
                            if (time.monotonic() - last_parsed_mono) >= self.stale_timeout_sec:
                                raise TimeoutError("Hyperliquid WS frames received without valid allMids ticks")
            except asyncio.CancelledError:
                self.connected = False
                self._subscribed_trade_coins.clear()
                raise
            except Exception as exc:
                self.connected = False
                self._subscribed_trade_coins.clear()
                self.reconnects += 1
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(self.max_backoff_sec, backoff * 2.0)
        self.connected = False
