"""Unit tests for Phase 2A (CRUX-32): Modular Routers, crux-worker Hyperliquid WS, /ws/live & Postgres/TimescaleDB."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import websockets
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from crux.dashboard.app import create_dashboard_app
from crux.ledger.store import HashChainLedger
from crux.registry import ProtocolEntry
from crux.storage.bitemporal import BiTemporalStore
from crux.storage.factory import get_store, is_postgres_dsn
from crux.storage.postgres import POSTGRES_DDL_STATEMENTS
from crux.worker.hl_ws import HyperliquidMarkStream, parse_all_mids_message
from crux.worker.main import CruxWorker


@pytest.fixture(autouse=True)
def _isolate_phase2a_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent local .env files or shell env vars from leaking into Phase 2A unit tests."""
    for key in (
        "CRUX_DATABASE_URL",
        "CRUX_AUTH_ENABLED",
        "CRUX_PUBLIC_READONLY",
        "CRUX_EXTERNAL_WORKER",
        "CRUX_AUTOSTART_WATCHDOG",
        "CRUX_ADMIN_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("crux.llm.load_local_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("crux.dashboard.app.load_local_env", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("crux.worker.main.load_local_env", lambda *_args, **_kwargs: None)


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
                    "INF": "Infinity",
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
    assert Decimal(updated["invalidation_price_usd"]) == Decimal("100.25")  # trailed to fee-covered breakeven!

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


def test_ws_live_stream_auth_enforcement_readonly_redaction_and_live_tick_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/ws/live enforces auth (4401), redacts private journal under CRUX_PUBLIC_READONLY=1, and streams live Decimal PnL."""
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

    # 1. Unauthenticated WS connection MUST close with 4401 when CRUX_AUTH_ENABLED=1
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
        assert tick["private_journal_redacted"] is False
        assert tick["marks"]["TAO"] == "155.00"
        assert tick["marks"]["BTC"] == "98500.50"
        assert tick["journal_summary"]["open_count"] == 1
        assert tick["journal_summary"]["total_unrealized_pnl_usd"] == "33.33"
        ws.send_text("ping")
        pong = ws.receive_json()
        assert pong["type"] == "pong"

    # 3. Under CRUX_PUBLIC_READONLY=1 (auth off), unauthenticated WS redacts private journal fields
    monkeypatch.setenv("CRUX_AUTH_ENABLED", "0")
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    with client.websocket_connect("/ws/live?interval=1") as ws_pub:
        pub_tick = ws_pub.receive_json()
        assert pub_tick["type"] == "tick"
        assert pub_tick["private_journal_redacted"] is True
        assert pub_tick["journal_summary"] is None
        assert pub_tick["open_trades"] is None
        assert pub_tick["marks"]["BTC"] == "98500.50"


def test_storage_factory_fail_closed_dsn_external_worker_409_and_postgres_ddl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify DSN validation fail-closed, 409 toggle guard under CRUX_EXTERNAL_WORKER=1, and PG DDL."""
    assert is_postgres_dsn("postgresql://crux:secret@postgres:5432/crux") is True
    assert is_postgres_dsn("postgres://u:p@host/db") is True
    assert is_postgres_dsn("") is False
    assert is_postgres_dsn("sqlite:///tmp/a.db") is False

    # Malformed non-empty DSN MUST raise ValueError rather than silently falling back to SQLite
    with pytest.raises(ValueError, match="Unsupported or malformed CRUX_DATABASE_URL"):
        get_store(tmp_path / "crux.db", database_url="mysql://user:pass@host/db")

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

    # When CRUX_EXTERNAL_WORKER=1, dashboard lifespan MUST NOT start in-process watchdog AND toggle(True) returns 409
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

        r_toggle = client.post("/api/actions/watchdog/toggle", json={"enabled": True})
        assert r_toggle.status_code == 409


def test_live_mark_prices_utc_monotonic_and_nonfinite_guards(tmp_path: Path) -> None:
    """live_mark_prices normalizes timestamps to UTC, skips NaN/Inf, and prevents stale ticks from overwriting newer marks."""
    store = BiTemporalStore(tmp_path / "crux.db")
    t_new = datetime(2026, 12, 18, 12, 0, 10, tzinfo=timezone.utc)
    t_old = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)

    written = store.upsert_live_mark_prices(
        {
            "BTC": Decimal("99000.00"),
            "NANCOIN": Decimal("NaN"),
            "INFCOIN": Decimal("Infinity"),
            "ZERO": Decimal("0"),
        },
        source="hl_ws",
        updated_at_utc=t_new,
    )
    assert written == 1
    marks = store.get_live_mark_prices(max_age_sec=60, now=t_new)
    assert marks == {"BTC": Decimal("99000.00")}

    # Older tick MUST NOT overwrite newer mark price
    store.upsert_live_mark_prices({"BTC": Decimal("88000.00")}, source="hl_ws", updated_at_utc=t_old)
    marks_after = store.get_live_mark_prices(max_age_sec=60, now=t_new)
    assert marks_after["BTC"] == Decimal("99000.00")


def test_ledger_opportunity_resolution_idempotent_under_duplicate_commit(tmp_path: Path) -> None:
    """commit_opportunity_resolution is idempotent across repeated commits for the same setup_id."""
    ledger = HashChainLedger(tmp_path / "ledger.jsonl")
    kwargs = dict(
        setup_id="OPP-20261218-test01",
        primary_engine="hl_whales",
        asset_symbol="TAO",
        direction="LONG",
        horizon="3d",
        entry_price_usd="100",
        exit_price_usd="112",
        btc_entry_price_usd="95000",
        btc_exit_price_usd="96000",
        raw_return_pct="12.00",
        excess_vs_btc_pct="10.95",
        outcome=1,
        evidence_receipt_id="E-aabbccddeeff",
    )
    first = ledger.commit_opportunity_resolution(**kwargs)
    second = ledger.commit_opportunity_resolution(**kwargs)
    assert first["entry_hash"] == second["entry_hash"]
    assert ledger.verify_chain() == 1


def test_registry_entry_rejects_path_traversal_and_accepts_dotted_slug() -> None:
    """ProtocolEntry allows legitimate dotted slugs like ether.fi while blocking traversal/query injection."""
    valid = ProtocolEntry(
        slug="etherfi-test",
        name="ether.fi",
        category="restaking",
        tier="core",
        chain_id="eip155:1",
        token_address="0xFe0c30065B384F05761f15d0CC899D4F9F9Cc0eB",
        defillama_slug="ether.fi",
        github_repo="etherfi-protocol/smart-contracts",
    )
    assert valid.defillama_slug == "ether.fi"

    with pytest.raises(ValidationError):
        ProtocolEntry(
            slug="bad-slug",
            name="Bad",
            category="defi",
            tier="custom",
            chain_id="eip155:1",
            token_address="0xFe0c30065B384F05761f15d0CC899D4F9F9Cc0eB",
            defillama_slug="../admin?x=1",
        )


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


@pytest.mark.asyncio
async def test_hl_mark_stream_run_forever_against_local_ws_server() -> None:
    """Exercise HyperliquidMarkStream.run_forever against an in-process local websockets server."""
    received_sub: list[dict[str, object]] = []
    got_ticks = asyncio.Event()
    observed: dict[str, Decimal] = {}

    async def _handler(ws: websockets.ServerConnection) -> None:
        sub_raw = await ws.recv()
        received_sub.append(json.loads(str(sub_raw)))
        await ws.send(
            json.dumps(
                {
                    "channel": "allMids",
                    "data": {"mids": {"BTC": "101250.25", "SOL": "215.5"}},
                }
            )
        )
        await asyncio.sleep(0.2)

    async def _on_ticks(mids: dict[str, Decimal], _now: datetime) -> None:
        observed.update(mids)
        got_ticks.set()

    async with websockets.serve(_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        stream = HyperliquidMarkStream(
            ws_url=f"ws://127.0.0.1:{port}",
            on_ticks=_on_ticks,
            callback_min_interval_sec=0.0,
            ping_interval_sec=5.0,
            stale_timeout_sec=10.0,
        )
        task = asyncio.create_task(stream.run_forever())
        try:
            await asyncio.wait_for(got_ticks.wait(), timeout=5.0)
        finally:
            stream.stop()
            await asyncio.wait_for(task, timeout=5.0)

    assert received_sub == [{"method": "subscribe", "subscription": {"type": "allMids"}}]
    assert observed == {"BTC": Decimal("101250.25"), "SOL": Decimal("215.5")}
    assert stream.messages_received >= 1


def test_vps_storage_caps_defaults_and_drop_chunks_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify live_price_ticks recording defaults off, TimescaleDB drop_chunks is wired, and VPS caps stay <50GB."""
    monkeypatch.delenv("CRUX_RECORD_PRICE_TICKS", raising=False)
    w_default = CruxWorker(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
        notify=False,
        enable_ws=False,
    )
    assert w_default.record_price_ticks is False

    monkeypatch.setenv("CRUX_RECORD_PRICE_TICKS", "1")
    w_opt_in = CruxWorker(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
        notify=False,
        enable_ws=False,
    )
    assert w_opt_in.record_price_ticks is True

    pg_src = Path("src/crux/storage/postgres.py").read_text(encoding="utf-8")
    assert "add_retention_policy('live_price_ticks'" in pg_src
    assert "set_chunk_time_interval('live_price_ticks', INTERVAL '1 day')" in pg_src
    assert "SELECT drop_chunks(%s::regclass, older_than => %s)" in pg_src

    compose_src = Path("docker/docker-compose.prod.yml").read_text(encoding="utf-8")
    assert 'max-size: "10m"' in compose_src
    assert 'max-file: "3"' in compose_src
    assert "CRUX_RECORD_PRICE_TICKS=${CRUX_RECORD_PRICE_TICKS:-0}" in compose_src
    assert compose_src.count("logging: *default-logging") == 5

    monitor_src = Path("scripts/vps/health_monitor.sh").read_text(encoding="utf-8")
    assert "CRUX_STORAGE_HARD_CAP_GB:-45" in monitor_src
    assert "measure_crux_storage_mb" in monitor_src
    assert "reclaim_crux_storage" in monitor_src
    assert "timeout 30s docker exec" in monitor_src
    assert "lock_timeout=10000" in monitor_src
    assert 'canon_bak" == "$canon_crux"/*' in monitor_src

    backup_src = Path("scripts/vps/backup_crux_ledger.sh").read_text(encoding="utf-8")
    assert "CRUX_BACKUP_MAX_TOTAL_MB:-4096" in backup_src

    deploy_src = Path("scripts/vps/deploy_crux.sh").read_text(encoding="utf-8")
    assert "docker builder prune -f" in deploy_src

