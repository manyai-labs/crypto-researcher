"""Headless Playwright End-to-End UI Suite across Desktop (1440), Laptop (1280), and Mobile (390)."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import threading
import time
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import uvicorn
from playwright.sync_api import Route, expect, sync_playwright

from crux.dashboard.app import create_dashboard_app
from crux.registry import load_registry
from crux.schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    LinkageStatus,
    OpportunitySetup,
    OpportunitySubScores,
    SetupDirection,
    SignalEngine,
)
from crux.storage.bitemporal import BiTemporalStore
from crux.verifiers.lvr_lp_audit import run_lvr_lp_audit


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_stub_candles(
    base_price: float,
    interval: str,
    count: int = 36,
    final_close: float | None = None,
) -> list[dict[str, object]]:
    step_sec = {"15m": 900, "1h": 3600, "4h": 14400}.get(interval, 3600)
    start_sec = 1797000000
    candles: list[dict[str, object]] = []
    px = base_price
    for i in range(count):
        ts = start_sec + i * step_sec
        drift = ((i % 7) - 3) * (base_price * 0.004)
        o_px = px
        c_px = final_close if (final_close is not None and i == count - 1) else max(0.01, o_px + drift)
        h_px = max(o_px, c_px) + base_price * 0.005
        l_px = max(0.01, min(o_px, c_px) - base_price * 0.004)
        vol = 12000 + (i % 9) * 2400
        candles.append(
            {
                "time": ts,
                "t": ts * 1000,
                "iso": f"12-11 {i % 24:02d}:00",
                "o": f"{o_px:.3f}",
                "h": f"{h_px:.3f}",
                "l": f"{l_px:.3f}",
                "c": f"{c_px:.3f}",
                "v": f"{vol:.2f}",
            }
        )
        px = c_px
    return candles


@pytest.fixture()
def live_dashboard_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[str, None, None]:
    # Prevent any outbound live Hyperliquid mark-price network calls during offline CI E2E runs
    async def _fake_marks(*, use_cache: bool = True) -> dict[str, Decimal]:
        _ = use_cache
        return {
            "HYPE": Decimal("58.40"),
            "AAVE": Decimal("268.50"),
            "SOL": Decimal("184.20"),
            "ETH": Decimal("3410.00"),
            "PENDLE": Decimal("5.42"),
            "BTC": Decimal("95000.00"),
        }

    monkeypatch.setattr("crux.dashboard.app.fetch_live_hl_mark_prices", _fake_marks)
    port = _find_free_port()
    db_path = tmp_path / "crux.db"

    # Seed 5 representative locked Opportunity Setups so Spotlight (#1) + 2x2 Bento Grid (#2-#5)
    # and card promotion, TradingView chart switching, Unlock badges & Trade Journal are all exercised.
    store = BiTemporalStore(db_path)
    now = datetime.now(timezone.utc)
    seeded_setups = [
        OpportunitySetup(
            setup_id="OPP-E2E-001",
            asset_symbol="HYPE",
            protocol_slug="hyperliquid",
            display_name="Hyperliquid",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.SHORT,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES, SignalEngine.CEX_FLOWS],
            score=Decimal("82.5"),
            sub_scores=OpportunitySubScores(
                whale_skew_pts=Decimal("52.0"),
                cex_flow_confirm_pts=Decimal("6.0"),
                unlock_penalty_pts=Decimal("2.0"),
            ),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal("59.20"),
            btc_benchmark_price_usd=Decimal("95000.00"),
            day_volume_usd=Decimal("250000000"),
            depth_2pct_usd=Decimal("4200000"),
            why_now="Top-50 whales 78% net short with rising CEX sell pressure [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Closes above $63.50 or whales flip net long",
                metric="price_usd",
                threshold_value="$63.50",
                horizon_days=3,
            ),
            bear_risk="High spot demand could squeeze shorts intraday [E-0123456789ab].",
            bear_gate_d2_passed=True,
            cex_flow_shadow_note="[SCORED +6.0 pts] 24h CEX net inflow sell pressure [E-0123456789ab]",
            unlock_warning="Upcoming unlock in 6d (2026-12-17): 1,200,000 tokens · ~$71.0M · 0.31% supply [E-0123456789ab]",
            unlock_days_away=6,
            unlock_pct_supply=Decimal("0.31"),
            receipt_ids=["E-0123456789ab"],
            venue_links={
                "hyperliquid": "https://app.hyperliquid.xyz/trade/HYPE",
                "tradoor": "https://tradoor.io/perp/HYPE",
            },
            locked_in_ledger=True,
            ledger_commit_hash="abcdef0123456789",
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=3),
        ),
        OpportunitySetup(
            setup_id="OPP-E2E-002",
            asset_symbol="AAVE",
            protocol_slug="aave",
            display_name="Aave",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.LONG,
            primary_engine=SignalEngine.FEE_BREAKOUTS,
            engines_fired=[SignalEngine.FEE_BREAKOUTS, SignalEngine.CEX_FLOWS],
            score=Decimal("77.2"),
            sub_scores=OpportunitySubScores(
                fee_accel_pts=Decimal("44.0"),
                cex_flow_confirm_pts=Decimal("4.5"),
            ),
            horizon=HorizonBucket.SWING_14D,
            reference_price_usd=Decimal("262.00"),
            btc_benchmark_price_usd=Decimal("95000.00"),
            day_volume_usd=Decimal("185000000"),
            depth_2pct_usd=Decimal("6400000"),
            why_now="7d protocol fees accelerated +41% with net CEX outflows from whales [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Closes below $244.00 or weekly fee growth turns negative",
                metric="price_usd",
                threshold_value="$244.00",
                horizon_days=14,
            ),
            bear_risk="ETH beta drawdown could compress lending borrow demand [E-0123456789ab].",
            bear_gate_d2_passed=True,
            cex_flow_shadow_note="[SCORED +4.5 pts] 24h CEX net outflow accumulation [E-0123456789ab]",
            receipt_ids=["E-0123456789ab"],
            venue_links={
                "hyperliquid": "https://app.hyperliquid.xyz/trade/AAVE",
                "tradoor": "https://tradoor.io/perp/AAVE",
            },
            locked_in_ledger=True,
            ledger_commit_hash="bcdef0123456789a",
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=14),
        ),
        OpportunitySetup(
            setup_id="OPP-E2E-003",
            asset_symbol="SOL",
            protocol_slug="jito",
            display_name="Solana",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.SHORT,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES],
            score=Decimal("76.5"),
            sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("48.5")),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal("188.40"),
            btc_benchmark_price_usd=Decimal("95000.00"),
            day_volume_usd=Decimal("920000000"),
            depth_2pct_usd=Decimal("14000000"),
            why_now="Crowded retail perp longs (+42% ann. funding) fading into whale shorts [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Closes above $199.50",
                metric="price_usd",
                threshold_value="$199.50",
                horizon_days=3,
            ),
            bear_risk="ETF headline momentum can extend funding extremes [E-0123456789ab].",
            bear_gate_d2_passed=True,
            receipt_ids=["E-0123456789ab"],
            venue_links={
                "hyperliquid": "https://app.hyperliquid.xyz/trade/SOL",
                "tradoor": "https://tradoor.io/perp/SOL",
            },
            locked_in_ledger=True,
            ledger_commit_hash="cdef0123456789ab",
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=3),
        ),
        OpportunitySetup(
            setup_id="OPP-E2E-004",
            asset_symbol="ETH",
            protocol_slug="lido",
            display_name="Ethereum",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.SHORT,
            primary_engine=SignalEngine.CEX_FLOWS,
            engines_fired=[SignalEngine.CEX_FLOWS],
            score=Decimal("74.0"),
            sub_scores=OpportunitySubScores(cex_flow_confirm_pts=Decimal("5.0")),
            horizon=HorizonBucket.SWING_14D,
            reference_price_usd=Decimal("3450.00"),
            btc_benchmark_price_usd=Decimal("95000.00"),
            day_volume_usd=Decimal("1400000000"),
            depth_2pct_usd=Decimal("22000000"),
            why_now="Sustained exchange deposits from dormant wallets amid weakening L1 fee burn [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Closes above $3,620.00",
                metric="price_usd",
                threshold_value="$3,620.00",
                horizon_days=14,
            ),
            bear_risk="Macro risk-on rally lifts L1 beta regardless of fee softness [E-0123456789ab].",
            bear_gate_d2_passed=True,
            cex_flow_shadow_note="[SCORED +5.0 pts] 48h CEX inflow elevation [E-0123456789ab]",
            receipt_ids=["E-0123456789ab"],
            venue_links={
                "hyperliquid": "https://app.hyperliquid.xyz/trade/ETH",
                "tradoor": "https://tradoor.io/perp/ETH",
            },
            locked_in_ledger=True,
            ledger_commit_hash="def0123456789abc",
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=14),
        ),
        OpportunitySetup(
            setup_id="OPP-E2E-005",
            asset_symbol="PENDLE",
            protocol_slug="pendle",
            display_name="Pendle",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.LONG,
            primary_engine=SignalEngine.GOV_CATALYSTS,
            engines_fired=[SignalEngine.GOV_CATALYSTS, SignalEngine.FEE_BREAKOUTS],
            score=Decimal("71.8"),
            sub_scores=OpportunitySubScores(gov_catalyst_pts=Decimal("38.0")),
            horizon=HorizonBucket.SWING_30D,
            reference_price_usd=Decimal("5.25"),
            btc_benchmark_price_usd=Decimal("95000.00"),
            day_volume_usd=Decimal("64000000"),
            depth_2pct_usd=Decimal("1800000"),
            why_now="Active fee-switch Snapshot vote approaching quorum with rising YT volume [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Closes below $4.75 or Snapshot vote fails quorum",
                metric="price_usd",
                threshold_value="$4.75",
                horizon_days=30,
            ),
            bear_risk="Yield compression if major stables drop points incentives [E-0123456789ab].",
            bear_gate_d2_passed=True,
            unlock_warning="Upcoming unlock in 11d: 850,000 tokens · ~$4.6M · 0.55% supply [E-0123456789ab]",
            unlock_days_away=11,
            unlock_pct_supply=Decimal("0.55"),
            receipt_ids=["E-0123456789ab"],
            venue_links={
                "hyperliquid": "https://app.hyperliquid.xyz/trade/PENDLE",
                "tradoor": "https://tradoor.io/perp/PENDLE",
            },
            locked_in_ledger=True,
            ledger_commit_hash="ef0123456789abcd",
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=30),
        ),
    ]
    for setup in seeded_setups:
        store.upsert_opportunity_setup(setup)

    tmp_vault = tmp_path / "crux-vault"
    shutil.copytree(Path("crux-vault"), tmp_vault)
    reg = load_registry(tmp_vault)
    lvr_rcpt, lvr_discs = asyncio.run(
        run_lvr_lp_audit(
            reg["uniswap"],
            pools_override=[
                {
                    "pool": "e2e-uni-v3-eth-usdc",
                    "project": "uniswap-v3",
                    "chain": "Ethereum",
                    "symbol": "WETH-USDC",
                    "tvlUsd": "45000000",
                    "apyBase": "3.20",
                    "apyReward": "18.00",
                    "poolMeta": "0.05%",
                    "stablecoin": False,
                    "ilRisk": "yes",
                    "exposure": "multi",
                }
            ],
            vol_override={"ETH": Decimal("0.80")},
        )
    )
    if lvr_rcpt is not None:
        u_rcpt_dir = tmp_vault / "protocols" / "uniswap" / "receipts"
        u_rcpt_dir.mkdir(parents=True, exist_ok=True)
        (u_rcpt_dir / f"{lvr_rcpt.receipt_id}.json").write_text(lvr_rcpt.model_dump_json(indent=2), encoding="utf-8")
        if lvr_discs:
            d_path = tmp_vault / "protocols" / "uniswap" / "discrepancies.jsonl"
            existing = d_path.read_text(encoding="utf-8") if d_path.exists() else ""
            d_path.write_text(existing + "\n".join(d.model_dump_json() for d in lvr_discs) + "\n", encoding="utf-8")

    app = create_dashboard_app(
        vault_dir=tmp_vault,
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait up to 10s for uvicorn to bind cleanly
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "Ephemeral Crux dashboard failed to start for E2E test"

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@pytest.mark.e2e
def test_dashboard_e2e_navigation_drawer_portfolio_and_responsive_viewports(live_dashboard_url: str) -> None:
    console_errors: list[str] = []
    page_errors: list[str] = []
    bad_responses: list[str] = []
    chart_requests: list[str] = []

    symbol_prices: dict[str, tuple[float, str, str]] = {
        "HYPE": (58.40, "1.35", "63.50"),
        "AAVE": (268.50, "2.48", "244.00"),
        "SOL": (184.20, "2.23", "199.50"),
        "ETH": (3410.00, "1.16", "3620.00"),
        "PENDLE": (5.42, "3.24", "4.75"),
    }

    def _handle_chart_route(route: Route) -> None:
        url = route.request.url
        chart_requests.append(url)
        parsed = urlparse(url)
        symbol = parsed.path.rstrip("/").split("/")[-1].upper()
        qs = parse_qs(parsed.query)
        interval = (qs.get("interval") or ["1h"])[0]
        base_px, since_ref, inv_px = symbol_prices.get(symbol, (100.0, "1.10", "110.00"))
        interval_final_closes: dict[str, dict[str, float]] = {
            "HYPE": {"15m": 58.111, "1h": 58.422, "4h": 58.733},
            "AAVE": {"15m": 268.11, "1h": 268.52, "4h": 268.93},
        }
        final_close = interval_final_closes.get(symbol, {}).get(interval)
        candles = _build_stub_candles(base_px, interval=interval, count=60, final_close=final_close)
        from crux.opportunities.charts import compute_candle_indicators_decimal

        indicators = compute_candle_indicators_decimal(candles, has_volume=True)
        highs = [float(str(c["h"])) for c in candles]
        lows = [float(str(c["l"])) for c in candles]
        payload = {
            "symbol": symbol,
            "source": "hyperliquid",
            "interval": interval,
            "hours": {"15m": 48, "1h": 72, "4h": 168}.get(interval, 72),
            "latest_price": str(candles[-1]["c"]),
            "change_period_pct": "-1.35",
            "change_since_ref_pct": since_ref,
            "high_period": f"{max(highs):.3f}",
            "low_period": f"{min(lows):.3f}",
            "invalidation_price_usd": inv_px,
            "candles": candles,
            "indicators": indicators,
        }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        # Stub external Google Fonts & chart endpoint in offline CI so E2E is 100% fast & deterministic
        page.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(status=200, content_type="text/css", body=""))
        page.route("https://fonts.gstatic.com/**", lambda route: route.fulfill(status=200, content_type="font/woff2", body=b""))
        page.route(f"{live_dashboard_url}/api/charts/**", _handle_chart_route)

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "response",
            lambda resp: bad_responses.append(f"{resp.status} {resp.url}")
            if resp.url.startswith(live_dashboard_url) and resp.status >= 400
            else None,
        )

        page.goto(f"{live_dashboard_url}/app", wait_until="networkidle")

        # 0. Cockpit topbar exposes an unobtrusive Overview link back to / and 4 unified primary surfaces
        overview_link = page.locator("[data-testid='link-back-overview']")
        assert overview_link.is_visible()
        assert overview_link.get_attribute("href") == "/"
        assert page.locator("[data-testid^='nav-surface-']").count() == 4

        topbar_metrics = page.evaluate(
            """() => {
              const bar = document.querySelector('.topbar');
              const tabs = Array.from(document.querySelectorAll('[data-testid^="nav-surface-"]'));
              const tops = tabs.map(t => Math.round(t.getBoundingClientRect().top));
              return {
                barHeight: bar ? Math.round(bar.getBoundingClientRect().height) : 0,
                minTop: Math.min(...tops),
                maxTop: Math.max(...tops),
              };
            }"""
        )
        assert topbar_metrics["barHeight"] <= 64, f"Topbar wrapped onto multiple rows at 1280px: {topbar_metrics}"
        assert topbar_metrics["maxTop"] - topbar_metrics["minTop"] <= 2, f"Surface tabs misaligned: {topbar_metrics}"

        # 1. Surface 1 (Trade Desk) renders 4-KPI ribbon, Spotlight card, real TradingView <canvas>, and 2x2 Bento grid
        page.wait_for_selector("[data-testid='surface-trade-desk']", state="visible", timeout=10000)
        page.wait_for_selector("#opp-kpis .kpi-card", timeout=10000)
        assert page.locator("#opp-kpis .kpi-card").count() == 4
        assert page.locator("#btn-logout").count() == 0

        page.wait_for_selector("[data-testid='spotlight-card'][data-setup-id='OPP-E2E-001']", timeout=10000)
        page.wait_for_selector("[data-testid='spotlight-tv-chart'] canvas", timeout=10000)
        canvas_box = page.locator("[data-testid='spotlight-tv-chart'] canvas").first.bounding_box()
        assert canvas_box is not None and canvas_box["width"] > 200 and canvas_box["height"] > 150, (
            f"TradingView canvas has invalid dimensions: {canvas_box}"
        )
        page.wait_for_selector("[data-testid='bento-grid'] [data-testid='opportunity-card']", timeout=10000)
        assert page.locator("[data-testid='bento-grid'] .bento-card").count() == 4
        page.wait_for_selector("[data-testid='bento-grid'] [data-testid='opp-mini-chart'] svg rect", timeout=10000)
        page.wait_for_selector("[data-testid='unlock-cliff-badge']", timeout=10000)

        # 2. Clicking 15m and 4h timeframe buttons triggers fresh /api/charts fetches AND updates rendered OHLCV data
        page.wait_for_selector("#spotlight-ohlc:has-text('58.422')", timeout=10000)

        page.locator("[data-testid='tf-btn-15m']").click()
        page.wait_for_selector("[data-testid='tf-btn-15m'].active", timeout=5000)
        page.wait_for_selector("#spotlight-ohlc:has-text('58.111')", timeout=10000)
        page.wait_for_selector("[data-testid='spotlight-tv-chart'] canvas", timeout=10000)
        assert any("/api/charts/HYPE?" in u and "interval=15m" in u for u in chart_requests), (
            f"Expected 15m HYPE chart request, saw: {chart_requests}"
        )

        page.locator("[data-testid='tf-btn-4h']").click()
        page.wait_for_selector("[data-testid='tf-btn-4h'].active", timeout=5000)
        page.wait_for_selector("#spotlight-ohlc:has-text('58.733')", timeout=10000)
        page.wait_for_selector("[data-testid='spotlight-tv-chart'] canvas", timeout=10000)
        assert any("/api/charts/HYPE?" in u and "interval=4h" in u for u in chart_requests), (
            f"Expected 4h HYPE chart request, saw: {chart_requests}"
        )

        # 2b. Verify EMA 20 / EMA 50 / VWAP chart overlay toggles work cleanly without console errors
        for ov_key in ("ema20", "ema50", "vwap"):
            btn = page.locator(f"[data-testid='overlay-btn-{ov_key}']")
            assert btn.is_enabled(), f"Expected overlay button {ov_key} to be enabled on Hyperliquid chart"
            btn.click()
            assert btn.get_attribute("aria-pressed") == "true"
        page.locator("[data-testid='overlay-btn-ema50']").click()
        assert page.locator("[data-testid='overlay-btn-ema50']").get_attribute("aria-pressed") == "false"

        # 3. Verify 1-click "+ I Took This" Trade Journal flow on the Spotlight Card
        page.locator("[data-testid='spotlight-card'] [data-testid='btn-take-trade']").click()
        page.locator("#jform-OPP-E2E-001-size").fill("2500")
        page.locator("#jform-OPP-E2E-001 button:has-text('Confirm')").click()
        page.wait_for_selector("[data-testid='spotlight-card'] [data-testid='btn-in-journal']", timeout=10000)

        # 4. Clicking #2 Bento card promotes AAVE (OPP-E2E-002) into Spotlight preserving selected 4h timeframe
        pre_promote_reqs = len(chart_requests)
        page.locator("[data-testid='bento-grid'] .bento-card[data-setup-id='OPP-E2E-002']").click()
        page.wait_for_selector("[data-testid='spotlight-card'][data-setup-id='OPP-E2E-002']", timeout=10000)
        page.wait_for_selector("#spotlight-ohlc:has-text('268.93')", timeout=10000)
        page.wait_for_selector("[data-testid='spotlight-tv-chart'] canvas", timeout=10000)
        promoted_box = page.locator("[data-testid='spotlight-tv-chart'] canvas").first.bounding_box()
        assert promoted_box is not None and promoted_box["width"] > 200 and promoted_box["height"] > 150
        assert any("/api/charts/AAVE?" in u and "interval=4h" in u for u in chart_requests[pre_promote_reqs:]), (
            f"Expected new 4h AAVE chart fetch after promotion, saw: {chart_requests[pre_promote_reqs:]}"
        )

        # 5. Clicking Alpha HUD opens drawer with Live Total/Open PnL (+$33.78), Engine Attribution & Watchdog Pulse; Escape closes
        page.locator("[data-testid='btn-alpha-hud']").click()
        page.wait_for_selector("[data-testid='alpha-hud-drawer'].open", timeout=5000)
        assert page.locator("[data-testid='alpha-hud-drawer']").get_attribute("aria-hidden") == "false"
        page.wait_for_selector("[data-testid='hud-total-pnl']:has-text('+$33.78')", timeout=10000)
        page.wait_for_selector("[data-testid='hud-open-pnl']:has-text('+$33.78')", timeout=10000)
        assert page.locator("[data-testid='hud-realized-pnl']").text_content() == "—"
        page.wait_for_selector("#hud-journal-body:has-text('HYPE')", timeout=10000)
        page.wait_for_selector("#hud-engines-body .hud-eng-row", timeout=10000)
        page.wait_for_selector("#hud-watchdog-meta:has-text('Scope:')", timeout=10000)
        page.keyboard.press("Escape")
        expect(page.locator("[data-testid='alpha-hud-drawer']")).to_have_attribute("aria-hidden", "true", timeout=5000)

        # Clicking Total Net PnL KPI also toggles Alpha HUD cleanly
        page.locator("[data-testid='kpi-journal-pnl']").click()
        page.wait_for_selector("[data-testid='alpha-hud-drawer'].open", timeout=5000)
        page.keyboard.press("Escape")
        expect(page.locator("[data-testid='alpha-hud-drawer']")).to_have_attribute("aria-hidden", "true", timeout=5000)

        # 6. Surface 2 (Portfolio & Risk OS): Wallet Sync, Contagion SVG, Deep Protocol Forensics, Proof Drawer, Pin, Brief, Compare
        page.locator("[data-testid='nav-surface-portfolio']").click()
        page.wait_for_selector("[data-testid='surface-portfolio-risk']", state="visible", timeout=10000)
        page.wait_for_selector("[data-testid='wallet-sync-panel']", timeout=10000)
        page.wait_for_selector("#contagion-svg rect", timeout=10000)

        page.locator("[data-testid='risk-subtab-research']").click()
        page.wait_for_selector("#p-name:not(:has-text('Loading'))", timeout=10000)
        page.locator("button:has-text('Uniswap')").first.click()
        page.wait_for_selector("#p-name:has-text('Uniswap')", timeout=10000)
        page.wait_for_selector("[data-testid='lvr-forensic-card']:has-text('LP BLEEDING LVR')", timeout=10000)
        page.locator("#btn-inspect-proof").click()
        page.wait_for_selector("#proof-drawer.open", timeout=5000)
        assert page.locator("#proof-drawer").get_attribute("aria-hidden") == "false"
        page.keyboard.press("Escape")
        expect(page.locator("#proof-drawer")).to_have_attribute("aria-hidden", "true", timeout=5000)

        page.locator("#btn-pin-portfolio").click()
        page.wait_for_selector("#btn-pin-portfolio.pinned", timeout=5000)

        page.locator("[data-testid='risk-subtab-watchlist']").click()
        page.locator("#btn-preview-brief").click()
        page.wait_for_selector("#daily-brief-preview:has-text('CRUX Morning Brief')", timeout=10000)

        page.locator("[data-testid='risk-subtab-compare']").click()
        page.wait_for_selector("#compare-matrix-wrap table .leader-tag", timeout=10000)

        # 7. Surface 3 (Proof & Strategy Lab): Engine Attribution, Walk-Forward Backtester & Trade Journal
        page.locator("[data-testid='nav-surface-lab']").click()
        page.wait_for_selector("[data-testid='surface-proof-lab']", state="visible", timeout=10000)
        page.wait_for_selector("#scoreboard-kpis .kpi-card", timeout=10000)
        page.wait_for_selector("[data-testid='engine-attribution-table'] tbody tr", timeout=10000)
        page.wait_for_selector("[data-testid='trade-journal-table'] tbody tr:has-text('HYPE')", timeout=10000)
        page.locator("[data-testid='btn-run-backtest']").click()
        page.wait_for_selector("[data-testid='backtest-panel']:has-text('Out-of-Sample Calibrated')", timeout=10000)

        # 7b. Surface 4 (Paper Strategy Arena): Normalized $10K chart, 11 cohorts (Wave 1 C0..C4 + Wave 2 C5..C7 + B0..B2), Telemetry & Drawer
        page.locator("[data-testid='nav-surface-arena']").click()
        page.wait_for_selector("[data-testid='surface-arena']", state="visible", timeout=10000)
        page.wait_for_selector("[data-testid='arena-wave2-telemetry']", state="visible", timeout=10000)
        page.wait_for_selector("[data-testid='arena-equity-chart'] canvas", timeout=10000)
        page.wait_for_selector("[data-testid='arena-leaderboard-table'] tbody tr", timeout=10000)
        assert page.locator("[data-testid='arena-leaderboard-table'] tbody tr").count() == 11
        page.locator("[data-testid='arena-preset-wave2']").click()
        page.wait_for_selector("[data-testid='arena-row-c3-lvr-defi-trap']:has-text('CALIBRATING / NOISE')", timeout=10000)
        page.wait_for_selector("[data-testid='arena-row-c4-all-signals-50']:has-text('CALIBRATING / NOISE')", timeout=10000)
        page.wait_for_selector("[data-testid='arena-row-c5-mmhp-washburst-veto']:has-text('CALIBRATING / NOISE')", timeout=10000)
        page.wait_for_selector("[data-testid='arena-row-c6-drift-liquidity-overlay']:has-text('CALIBRATING / NOISE')", timeout=10000)
        page.wait_for_selector("[data-testid='arena-row-c7-amsa-gated-allocator']:has-text('CALIBRATING / NOISE')", timeout=10000)
        page.locator("[data-testid='arena-row-c5-mmhp-washburst-veto']").click()
        page.wait_for_selector("[data-testid='arena-cohort-drawer']:has-text('arXiv:2502.04027v1')", timeout=10000)
        page.keyboard.press("Escape")
        page.wait_for_selector("[data-testid='arena-cohort-drawer']", state="detached", timeout=5000)
        page.locator("[data-testid='arena-row-c4-all-signals-50']").click()
        page.wait_for_selector("[data-testid='arena-cohort-drawer']:has-text('Wide-Net Score-Band Audit (50+)')", timeout=10000)
        page.keyboard.press("Escape")
        page.wait_for_selector("[data-testid='arena-cohort-drawer']", state="detached", timeout=5000)

        # 8. Verify 1440x900, 1280x800, and 390x844 mobile responsiveness (zero horizontal overflow) across all 4 surfaces
        for width, height in ((1440, 900), (1280, 800), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            for surf_id in ("trade", "portfolio", "lab", "arena"):
                page.locator(f"[data-testid='nav-surface-{surf_id}']").click()
                if surf_id == "trade":
                    page.wait_for_selector("#kpi-journal-val:has-text('+$33.78')", timeout=10000)
                    if width == 1440:
                        page.evaluate("window.scrollTo(0, 450)")
                        page.wait_for_timeout(100)
                        topbar_top = page.evaluate("Math.round(document.querySelector('.topbar').getBoundingClientRect().top)")
                        assert abs(topbar_top) <= 2, f"Sticky topbar scrolled out of view at 1440px: top={topbar_top}"
                        page.evaluate("window.scrollTo(0, 0)")
                elif surf_id == "portfolio":
                    page.wait_for_selector("#contagion-svg g", timeout=10000)
                elif surf_id == "lab":
                    page.wait_for_selector("[data-testid='engine-attribution-table'] tbody tr", timeout=10000)
                else:
                    page.wait_for_selector("[data-testid='arena-leaderboard-table'] tbody tr", timeout=10000)
                ov = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                assert ov <= 2, f"Horizontal overflow detected at {width}x{height} ({surf_id}): {ov}px"

        # 9. Verify 1-click Auto-Paper Sync inside Alpha HUD opens deduplicated AUTO PAPER trades with Stop/TP
        page.set_viewport_size({"width": 1280, "height": 800})
        page.locator("[data-testid='btn-alpha-hud']").click()
        page.wait_for_selector("[data-testid='alpha-hud-drawer'].open", timeout=5000)
        page.locator("[data-testid='btn-sync-paper']").click()
        page.wait_for_selector("#hud-journal-body:has-text('AUTO PAPER')", timeout=10000)
        page.wait_for_selector("#hud-journal-body:has-text('Stop ')", timeout=10000)
        page.wait_for_selector("#hud-journal-body:has-text('TP ')", timeout=10000)
        page.keyboard.press("Escape")

        browser.close()

    assert not console_errors, f"Browser console errors: {console_errors}"
    assert not page_errors, f"Uncaught page errors: {page_errors}"
    assert not bad_responses, f"Failed API responses: {bad_responses}"
