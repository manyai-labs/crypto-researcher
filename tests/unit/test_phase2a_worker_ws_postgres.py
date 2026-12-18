"""Unit tests for Phase 2A (CRUX-32): Modular Routers, crux-worker Hyperliquid WS, /ws/live & Postgres/TimescaleDB."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from crux.dashboard.app import create_dashboard_app
from crux.storage.bitemporal import BiTemporalStore
from crux.storage.factory import get_store, is_postgres_dsn
from crux.storage.postgres import POSTGRES_DDL_STATEMENTS
from crux.worker.hl_ws import HyperliquidMarkStream, parse_all_mids_message
from crux.worker.main import CruxWorker


def test_parse_all_mids_message_strict_decimal_filtering() -> None:
    """Hyperliquid WS allMids parser extracts positive finite Decimals and drops spot @ indices/invalid values."""
    frame = json.dumps(
        {
            "channel": "allMids",
            "data": {
                "mids": {
                    "BTC": "97420.5",
                    "TAO": "152.345",
                    "@107": "1.23",
                    "BAD": "NaN",
                    "ZERO": "0",
                    "NEG": "-12.5",
                    "JUNK": "abc",
                }
            },
        }
    )
    parsed = parse_all_mids_message(frame)
    assert parsed == {"BTC": Decimal("97420.5"), "TAO": Decimal("152.345")}
    assert parse_all_mids_message('{"channel": "pong"}') == {}
    assert parse_all_mids_message("not-json") == {}


@pytest.mark.asyncio
async def test_worker_ws_ticks_persist_marks_trigger_tp1_and_publish_heartbeat(tmp_path: Path) -> None:
    """CruxWorker persists WS marks to storage, evaluates open TP1 triggers in real time, and writes heartbeat."""
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    now = datetime.now(timezone.utc)

    tr = store.open_journal_trade(
        asset_symbol="TAO",
        direction="LONG",
        entry_price_usd=Decimal("100"),
        invalidation_price_usd=Decimal("92"),
        tp1_price_usd=Decimal("108"),
        target_price_usd=Decimal("120"),
        size_usd=Decimal("1000"),
        trade_mode="paper_auto",
        primary_engine="hl_whales",
        opened_at_utc=now - timedelta(hours=1),
    )

    worker = CruxWorker(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
        notify=False,
        enable_ws=True,
        trigger_check_interval_sec=2,
    )
    # Simulate incoming Hyperliquid WS allMids tick pushing TAO to $109 (>= TP1 $108)
    await worker._on_ws_ticks({"BTC": Decimal("96000"), "TAO": Decimal("109.00")}, now)
    hb = worker.publish_heartbeat(now=now)

    assert hb["backend"] == "sqlite"
    assert hb["trigger_checks"] == 1
    marks = store.get_live_mark_prices(max_age_sec=60, now=now)
    assert marks["TAO"] == Decimal("109.00")
    assert marks["BTC"] == Decimal("96000")

    updated = store.get_journal_trade(tr["trade_id"])
    assert updated is not None
    assert updated["tp1_hit_at_utc"] is not None
    assert Decimal(updated["invalidation_price_usd"]) == Decimal("100")  # trailed to breakeven!

    # Verify /api/worker/health exposes live heartbeat + backend
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)
    resp = client.get("/api/worker/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == "sqlite"
    assert body["worker_alive"] is True
    assert body["heartbeat_utc"] is not None


def test_ws_live_stream_auth_enforcement_and_live_tick_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/ws/live blocks unauthenticated clients when CRUX_AUTH_ENABLED=1 and streams live Decimal PnL ticks."""
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    now = datetime.now(timezone.utc)

    store.upsert_live_mark_prices({"BTC": Decimal("98500.50"), "TAO": Decimal("155.00")}, source="hl_ws", updated_at_utc=now)
    store.open_journal_trade(
        asset_symbol="TAO",
        direction="LONG",
        entry_price_usd=Decimal("150.00"),
        size_usd=Decimal("1000"),
        trade_mode="manual",
        opened_at_utc=now,
    )

    monkeypatch.setenv("CRUX_AUTH_ENABLED", "1")
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "ws-secret-token-123456")
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # 1. Unauthenticated WS connection MUST close with 4401
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/live"):
            pass
    assert exc_info.value.code == 4401

    # 2. Authorized Bearer WS connection receives live tick with exact live mark & open PnL
    with client.websocket_connect(
        "/ws/live?interval=1",
        headers={"Authorization": "Bearer ws-secret-token-123456"},
    ) as ws:
        tick = ws.receive_json()
        assert tick["type"] == "tick"
        assert tick["marks"]["TAO"] == "155.00"
        assert tick["marks"]["BTC"] == "98500.50"
        assert tick["journal_summary"]["open_count"] == 1
        assert tick["journal_summary"]["total_unrealized_pnl_usd"] == "33.33"
        ws.send_text("ping")
        pong = ws.receive_json()
        assert pong["type"] == "pong"


def test_storage_factory_external_worker_stateless_mode_and_postgres_ddl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify storage factory DSN detection, stateless dashboard mode under CRUX_EXTERNAL_WORKER=1, and PG DDL."""
    assert is_postgres_dsn("postgresql://crux:secret@postgres:5432/crux") is True
    assert is_postgres_dsn("postgres://u:p@host/db") is True
    assert is_postgres_dsn("") is False
    assert is_postgres_dsn("sqlite:///tmp/a.db") is False

    monkeypatch.delenv("CRUX_DATABASE_URL", raising=False)
    st = get_store(tmp_path / "crux.db")
    assert st.backend_name == "sqlite"

    # Verify Postgres DDL creates every runtime table including TimescaleDB time-series tables
    ddl_joined = "\n".join(POSTGRES_DDL_STATEMENTS)
    for tbl in (
        "evidence_receipts",
        "bitemporal_claims",
        "event_log",
        "alert_log",
        "budget_ledger",
        "portfolio_holdings",
        "runtime_state",
        "opportunity_setups",
        "trade_journal",
        "whale_position_snapshots",
        "whale_wallet_profiles",
        "market_feature_snapshots",
        "engine_leg_policy",
        "live_mark_prices",
        "live_price_ticks",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {tbl}" in ddl_joined

    # When CRUX_EXTERNAL_WORKER=1, dashboard lifespan MUST NOT start in-process watchdog even if AUTOSTART=1
    monkeypatch.setenv("CRUX_EXTERNAL_WORKER", "1")
    monkeypatch.setenv("CRUX_AUTOSTART_WATCHDOG", "1")
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    with TestClient(app) as client:
        r = client.get("/api/worker/health")
        assert r.status_code == 200
        data = r.json()
        assert data["external_worker_mode"] is True
        assert data["in_process_watchdog_running"] is False


@pytest.mark.asyncio
async def test_hl_mark_stream_callback_throttling_and_error_isolation() -> None:
    """HyperliquidMarkStream updates latest_mids immediately and isolates callback failures cleanly."""
    calls: list[dict[str, Decimal]] = []

    async def _cb(mids: dict[str, Decimal], _now: datetime) -> None:
        calls.append(mids)
        if len(calls) == 1:
            raise RuntimeError("transient db error")

    stream = HyperliquidMarkStream(on_ticks=_cb, callback_min_interval_sec=60.0)
    now = datetime.now(timezone.utc)
    await stream._dispatch_ticks({"BTC": Decimal("95000")}, now)
    await stream._dispatch_ticks({"BTC": Decimal("95100")}, now)  # throttled
    assert stream.latest_mids["BTC"] == Decimal("95100")
    assert stream.messages_received == 2
    assert len(calls) == 1
    assert stream.last_error is not None and "transient db error" in stream.last_error
