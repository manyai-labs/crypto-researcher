"""Dedicated Crux Background Worker Orchestrator (`crux worker`, CRUX-32).

Decouples all background workloads from the stateless `crux-dashboard` HTTP/WS server:
1. Hyperliquid WebSocket `allMids` streaming -> live DB mark prices + near-real-time (5s) open-journal stop/TP1/TP2 triggers.
2. 15-minute $0 Opportunities Engine scan loop (auto-lock Score >= 70, Telegram >= 80 <= 3/day).
3. Tier-0 Watchdog sweep loop + Daily Morning Brief autopilot + 30-day retention pruning.
4. Fast (10s) interactive Telegram Co-Pilot polling when webhook secret is not configured.
5. Heartbeat telemetry persisted to `runtime_state` (`worker_heartbeat_utc`, `worker_status_json`).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..arena.runner import evaluate_open_arena_triggers
from ..daemon.briefing import run_daily_autopilot
from ..daemon.filter_pipeline import MaterialityFilterPipeline
from ..daemon.telegram_bot import poll_telegram_updates_once
from ..daemon.watchers import execute_watch_sweep_with_actions
from ..llm import load_local_env
from ..opportunities.charts import fetch_live_hl_mark_prices
from ..opportunities.paper_trader import evaluate_open_journal_triggers
from ..opportunities.scorer import run_opportunity_scan
from ..storage.factory import CruxStore, get_store
from ..storage.postgres import PostgresStore
from .hl_ws import HyperliquidMarkStream


class CruxWorker:
    """Standalone background worker process decoupled from FastAPI HTTP serving."""

    def __init__(
        self,
        *,
        vault_dir: Path = Path("crux-vault"),
        ledger_path: Path = Path(".crux-runtime/ledger/ledger.jsonl"),
        db_path: Path = Path(".crux-runtime/crux.db"),
        shadow_db_path: Path = Path(".crux-runtime/shadow_ratchet.db"),
        database_url: str | None = None,
        watchdog_interval_sec: int = 300,
        scan_interval_sec: int = 900,
        trigger_check_interval_sec: int = 5,
        telegram_poll_interval_sec: int = 10,
        scope: str = "portfolio",
        notify: bool = True,
        enable_ws: bool = True,
    ) -> None:
        load_local_env()
        self.vault_dir = vault_dir
        self.ledger_path = ledger_path
        self.db_path = db_path
        self.shadow_db_path = shadow_db_path
        self.database_url = database_url
        self.watchdog_interval_sec = max(30, int(watchdog_interval_sec))
        self.scan_interval_sec = max(60, int(scan_interval_sec))
        self.trigger_check_interval_sec = max(2, int(trigger_check_interval_sec))
        self.telegram_poll_interval_sec = max(3, int(telegram_poll_interval_sec))
        self.scope = scope if scope in {"portfolio", "all"} else "portfolio"
        self.notify = notify
        self.enable_ws = enable_ws

        self.started_at_utc = datetime.now(timezone.utc)
        self.scan_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self.record_price_ticks = os.getenv("CRUX_RECORD_PRICE_TICKS", "0").strip() == "1"
        self._last_tick_persist_mono: float | None = None
        self._last_trigger_mono: float | None = None
        self._scan_backoff_sec: float = 0.0
        self._brief_backoff_until_mono: float = 0.0
        self.watchdog_cycles: int = 0
        self.scan_cycles: int = 0
        self.trigger_checks: int = 0
        self.telegram_updates_processed: int = 0
        self.last_errors: dict[str, str] = {}

        self.ws_stream = HyperliquidMarkStream(
            on_ticks=self._on_ws_ticks,
            callback_min_interval_sec=2.0,
            initial_trade_coins=("BTC", "ETH", "SOL", "HYPE", "AAVE", "LINK", "STRK", "UNI", "WLD", "PUMP", "LTC", "NEAR"),
            max_trade_coins=32,
        )

    def _store(self) -> CruxStore:
        return get_store(self.db_path, database_url=self.database_url)

    def request_stop(self) -> None:
        self._stop_event.set()
        self.ws_stream.stop()

    async def _on_ws_ticks(self, mids: dict[str, Decimal], now: datetime) -> None:
        store = self._store()
        mono = time.monotonic()
        record_ticks = self.record_price_ticks and (
            self._last_tick_persist_mono is None or (mono - self._last_tick_persist_mono) >= 30.0
        )
        if record_ticks:
            self._last_tick_persist_mono = mono
        # Run synchronous DB write off the asyncio event loop
        if isinstance(store, PostgresStore):
            await asyncio.to_thread(
                store.upsert_live_mark_prices,
                mids,
                source="hl_ws",
                updated_at_utc=now,
                record_ticks=record_ticks,
            )
        else:
            await asyncio.to_thread(
                store.upsert_live_mark_prices,
                mids,
                source="hl_ws",
                updated_at_utc=now,
            )

        # Near-real-time open journal stop/TP1/TP2 evaluation using live WS marks (<=5s reaction!)
        if self._last_trigger_mono is None or (mono - self._last_trigger_mono) >= self.trigger_check_interval_sec:
            self._last_trigger_mono = mono
            try:
                await evaluate_open_journal_triggers(
                    store=store,
                    mark_prices=mids,
                    notify=self.notify,
                    dry_run_notify=not self.notify,
                    now=now,
                )
                self.trigger_checks += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_errors["journal_triggers"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            try:
                mark_ts_map = {sym: now for sym in mids}
                await evaluate_open_arena_triggers(
                    store=store,
                    mark_prices=mids,
                    mark_timestamps=mark_ts_map,
                    sync_settled_funding_on_close=True,
                    now=now,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_errors["arena_triggers"] = f"{type(exc).__name__}: {str(exc)[:140]}"

    def _resolve_target_slugs(self, store: CruxStore) -> list[str] | None:
        if self.scope == "all":
            return None
        pinned = [row["protocol_slug"] for row in store.list_portfolio()]
        return pinned if pinned else ["aave"]

    def publish_heartbeat(self, *, now: datetime | None = None) -> dict[str, Any]:
        ref = now or datetime.now(timezone.utc)
        store = self._store()
        payload = {
            "heartbeat_utc": ref.isoformat(),
            "started_at_utc": self.started_at_utc.isoformat(),
            "backend": store.backend_name,
            "watchdog_cycles": self.watchdog_cycles,
            "scan_cycles": self.scan_cycles,
            "trigger_checks": self.trigger_checks,
            "telegram_updates_processed": self.telegram_updates_processed,
            "ws": self.ws_stream.snapshot_status(),
            "last_errors": dict(self.last_errors),
        }
        store.set_state("worker_heartbeat_utc", ref.isoformat())
        store.set_state("worker_status_json", json.dumps(payload, sort_keys=True))
        return payload

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.publish_heartbeat)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_errors["heartbeat"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass

    async def _watchdog_and_brief_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                store = self._store()
                pipe = MaterialityFilterPipeline(store)
                slugs = await asyncio.to_thread(self._resolve_target_slugs, store)
                await execute_watch_sweep_with_actions(
                    store=store,
                    pipeline=pipe,
                    vault_dir=self.vault_dir,
                    slugs=slugs,
                    llm_patch=False,
                    dry_run=not self.notify,
                )
                self.watchdog_cycles += 1
                self.last_errors.pop("watchdog", None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_errors["watchdog"] = f"{type(exc).__name__}: {str(exc)[:140]}"

            # Daily Morning Brief + forecast/opportunity resolution + retention pruning (with failure backoff)
            if time.monotonic() >= self._brief_backoff_until_mono:
                try:
                    store = self._store()
                    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    last_brief_day = await asyncio.to_thread(store.get_state, "last_daily_brief_day_utc")
                    if last_brief_day != today_utc:
                        res = await run_daily_autopilot(
                            vault_dir=self.vault_dir,
                            ledger_path=self.ledger_path,
                            db_path=self.db_path,
                            shadow_db_path=self.shadow_db_path,
                            database_url=self.database_url,
                            send_telegram=self.notify,
                            commit_resolutions=True,
                        )
                        if self.notify and not res.get("gate_d2_passed"):
                            self._brief_backoff_until_mono = time.monotonic() + 1800.0
                    self.last_errors.pop("daily_brief", None)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_errors["daily_brief"] = f"{type(exc).__name__}: {str(exc)[:140]}"
                    self._brief_backoff_until_mono = time.monotonic() + 1800.0

            # Fallback trigger check when WebSocket is disabled or temporarily disconnected
            if not self.enable_ws or not self.ws_stream.connected:
                try:
                    await evaluate_open_journal_triggers(
                        store=self._store(),
                        notify=self.notify,
                        dry_run_notify=not self.notify,
                    )
                    self.trigger_checks += 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_errors["journal_triggers"] = f"{type(exc).__name__}: {str(exc)[:140]}"
                try:
                    ws_store = self._store()
                    open_arena = ws_store.list_arena_trades(status="OPEN", limit=0)
                    open_arena_syms = {str(t["asset_symbol"]).upper() for t in open_arena}
                    cached_with_ts = ws_store.get_live_mark_prices_with_timestamps(max_age_sec=300)
                    fallback_marks = {s: pair[0] for s, pair in cached_with_ts.items()}
                    fallback_ts = {s: pair[1] for s, pair in cached_with_ts.items()}
                    missing_syms = open_arena_syms - set(fallback_marks)
                    if open_arena_syms and (not fallback_marks or missing_syms):
                        fresh_ts = datetime.now(timezone.utc)
                        fresh_marks = await fetch_live_hl_mark_prices(use_cache=False)
                        for s, px in fresh_marks.items():
                            if s not in fallback_marks:
                                fallback_marks[s] = px
                                fallback_ts[s] = fresh_ts
                    if fallback_marks:
                        await evaluate_open_arena_triggers(
                            store=ws_store,
                            mark_prices=fallback_marks,
                            mark_timestamps=fallback_ts,
                            sync_settled_funding_on_close=True,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_errors["arena_triggers"] = f"{type(exc).__name__}: {str(exc)[:140]}"

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(self.watchdog_interval_sec))
            except asyncio.TimeoutError:
                pass

    async def _opportunity_scan_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                store = self._store()
                last_scan_raw = await asyncio.to_thread(store.get_state, "last_opportunity_scan_utc")
                now_dt = datetime.now(timezone.utc)
                due = True
                if last_scan_raw:
                    try:
                        parsed_dt = datetime.fromisoformat(last_scan_raw.replace("Z", "+00:00"))
                        if parsed_dt.tzinfo is None:
                            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                        due = (now_dt - parsed_dt) >= timedelta(seconds=self.scan_interval_sec)
                    except (ValueError, TypeError):
                        due = True
                if due:
                    async with self.scan_lock:
                        wb_snapshot = self.ws_stream.snapshot_trade_washbursts(now=now_dt)
                        scan_res = await run_opportunity_scan(
                            vault_dir=self.vault_dir,
                            ledger_path=self.ledger_path,
                            db_path=self.db_path,
                            database_url=self.database_url,
                            use_llm_bear=True,
                            notify=self.notify,
                            dry_run_notify=not self.notify,
                            use_whale_cache=True,
                            washburst_by_coin=wb_snapshot,
                        )
                        active_coins = scan_res.engine_meta.get("active_trade_coins")
                        if isinstance(active_coins, list) and active_coins:
                            self.ws_stream.set_trade_coins(active_coins)
                        self.scan_cycles += 1
                        self._scan_backoff_sec = 0.0
                        self.last_errors.pop("opportunity_scan", None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_errors["opportunity_scan"] = f"{type(exc).__name__}: {str(exc)[:140]}"
                self._scan_backoff_sec = 60.0 if self._scan_backoff_sec <= 0.0 else min(600.0, self._scan_backoff_sec * 2.0)

            wait_s = self._scan_backoff_sec if self._scan_backoff_sec > 0.0 else 30.0
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    async def _telegram_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            should_poll = bool(
                os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
                and os.getenv("TELEGRAM_CHAT_ID", "").strip()
                and not os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
            )
            if should_poll:
                try:
                    processed = await poll_telegram_updates_once(
                        store=self._store(),
                        dry_run=not self.notify,
                    )
                    self.telegram_updates_processed += processed
                    self.last_errors.pop("telegram_poll", None)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_errors["telegram_poll"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(self.telegram_poll_interval_sec))
            except asyncio.TimeoutError:
                pass

    async def run(self) -> None:
        """Start all concurrent worker loops and block until graceful shutdown."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError):
                pass

        await asyncio.to_thread(self.publish_heartbeat)
        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(self._heartbeat_loop(), name="crux-heartbeat"),
            asyncio.create_task(self._watchdog_and_brief_loop(), name="crux-watchdog"),
            asyncio.create_task(self._opportunity_scan_loop(), name="crux-scanner"),
            asyncio.create_task(self._telegram_poll_loop(), name="crux-telegram-poll"),
        ]
        if self.enable_ws:
            tasks.append(asyncio.create_task(self.ws_stream.run_forever(), name="crux-hl-ws"))

        await self._stop_event.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
