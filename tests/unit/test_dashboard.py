"""Tests for the Crux v2 Dark-Glass Intelligence Console Dashboard API & UI."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crux.dashboard.app import create_dashboard_app


def test_dashboard_html_and_core_api_endpoints(tmp_path: Path) -> None:
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # 1. Dark-glass Intelligence Cockpit UI renders cleanly at /app (with /dashboard -> /app redirect and / public landing)
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "text/html" in r_root.headers.get("content-type", "")

    r_dash_redir = client.get("/dashboard", follow_redirects=False)
    assert r_dash_redir.status_code == 302
    assert r_dash_redir.headers["location"] == "/app"

    r_html = client.get("/app")
    assert r_html.status_code == 200
    assert "CRUX v3 — Autonomous Crypto Intelligence Cockpit" in r_html.text
    assert "/cockpit-assets/assets/" in r_html.text
    assert "/static/vendor/lightweight-charts.standalone.production.js" in r_html.text
    # Verify compiled cockpit JS/CSS assets serve cleanly from /cockpit-assets/
    import re as _re

    asset_matches = _re.findall(r'/cockpit-assets/(assets/[^"\']+)', r_html.text)
    assert len(asset_matches) >= 2
    for asset_rel in asset_matches[:2]:
        r_asset = client.get(f"/cockpit-assets/{asset_rel}")
        assert r_asset.status_code == 200
        assert "immutable" in r_asset.headers.get("cache-control", "")

    # 2. Overview returns 50 protocols, intact ledger, and auth_enabled=False locally
    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["auth_enabled"] is False
    assert ov["protocols_total"] == 50
    assert ov["gate_d2_passed"] == 50
    assert ov["ledger"]["intact"] is True

    # 2b. Vendored TradingView Lightweight Charts JS serves cleanly with cache headers
    r_vendor = client.get("/static/vendor/lightweight-charts.standalone.production.js")
    assert r_vendor.status_code == 200
    assert "javascript" in r_vendor.headers.get("content-type", "")
    assert "max-age=86400" in r_vendor.headers.get("cache-control", "")
    assert "LightweightCharts" in r_vendor.text
    assert "addCandlestickSeries" in r_vendor.text

    # 3. Protocols list returns all 50 with Tradoor deep-links
    r_prots = client.get("/api/protocols")
    assert r_prots.status_code == 200
    prots = r_prots.json()
    assert len(prots) == 50
    assert any(p["slug"] == "aave" and p["has_dossier"] is True for p in prots)

    # 4. Protocol detail returns dossier, plain-English investor_summary, receipts, Gate D2, and 4-regime simulation
    r_det = client.get("/api/protocols/aave")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["dossier_gate_d2_passed"] is True
    assert len(det["receipts"]) >= 1
    assert det["simulation"] is not None and len(det["simulation"]["scenarios"]) == 4
    inv = det["investor_summary"]
    assert inv["risk_level"] in {"low", "caution", "high"}
    assert inv["chain_label"] == "Ethereum"
    assert len(inv["checks"]) == 4
    assert {c["key"] for c in inv["checks"]} == {"safety", "economics", "liquidity", "governance"}
    assert isinstance(inv["headline"], str) and len(inv["headline"]) > 10

    # 5. DuckDB recursive contagion API runs < 2s
    r_cg = client.get("/api/contagion?origin=lido")
    assert r_cg.status_code == 200
    cg = r_cg.json()
    assert cg["elapsed_ms"] < 2000.0
    assert len(cg["hits"]) >= 4


def test_dashboard_add_protocol_ratchet_and_watchdog_controls(tmp_path: Path) -> None:
    # Work on an isolated copy of registry.yaml & playbooks so tests never mutate crux-vault
    vault_copy = tmp_path / "vault"
    (vault_copy / "playbooks").mkdir(parents=True)
    shutil.copy2(Path("crux-vault/registry.yaml"), vault_copy / "registry.yaml")
    shutil.copy2(Path("crux-vault/playbooks/forensic-base.md"), vault_copy / "playbooks/forensic-base.md")

    app = create_dashboard_app(
        vault_dir=vault_copy,
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    with TestClient(app) as client:
        # 1. Invalid EVM address rejected with 400
        bad_addr = client.post(
            "/api/protocols",
            json={
                "slug": "bad-token",
                "name": "Bad Token",
                "chain_id": "eip155:1",
                "token_address": "not-an-address",
            },
        )
        assert bad_addr.status_code == 400

        # 2. Valid lowercase EVM address auto-checksummed to EIP-55 & saved cleanly
        add_ok = client.post(
            "/api/protocols",
            json={
                "slug": "gnosis-test",
                "name": "Gnosis",
                "category": "infra",
                "tier": "custom",
                "chain_id": "eip155:1",
                "token_address": "0x6810e776880c02933d47db1b9fc05908e5386b96",
                "defillama_slug": "gnosis",
                "run_audit": False,
            },
        )
        assert add_ok.status_code == 200
        saved = add_ok.json()["protocol"]
        assert saved["slug"] == "gnosis-test"
        assert saved["token_address"] == "0x6810e776880C02933D47DB1b9fc05908e5386b96"

        # 3. Duplicate slug rejected with 409
        dup = client.post(
            "/api/protocols",
            json={
                "slug": "gnosis-test",
                "name": "Gnosis Dup",
                "chain_id": "eip155:1",
                "token_address": "0x6810e776880c02933d47db1b9fc05908e5386b96",
            },
        )
        assert dup.status_code == 409

        # 4. Propose forward-only shadow candidate & draft Meta-Postmortem PR
        r_prop = client.post("/api/actions/ratchet/propose", json={"note": "Tighten ELR slippage weight."})
        assert r_prop.status_code == 200
        prop = r_prop.json()
        assert prop["trial_number"] == 1
        assert Path(prop["candidate_path"]).exists()

        r_pm = client.post("/api/actions/ratchet/postmortem")
        assert r_pm.status_code == 200
        pm = r_pm.json()
        assert pm["trial_number"] == 2
        assert "Candidate Meta-Postmortem Patch" in pm["excerpt"]

        # 5. Forecast resolver endpoint runs cleanly on empty ledger
        r_res = client.post("/api/actions/resolve?dry_run=false")
        assert r_res.status_code == 200
        assert r_res.json()["checked"] == 0

        # 6. 24/7 Watchdog toggle starts and stops cleanly
        r_st0 = client.get("/api/watchdog/status")
        assert r_st0.status_code == 200
        assert r_st0.json()["running"] is False

        r_on = client.post(
            "/api/actions/watchdog/toggle",
            json={"enabled": True, "interval_sec": 3600, "scope": "selected", "selected_slug": "gnosis-test"},
        )
        assert r_on.status_code == 200
        assert r_on.json()["running"] is True
        assert r_on.json()["slugs"] == ["gnosis-test"]

        r_off = client.post("/api/actions/watchdog/toggle", json={"enabled": False})
        assert r_off.status_code == 200
        assert r_off.json()["running"] is False


def test_dashboard_portfolio_radar_compare_and_morning_brief(tmp_path: Path) -> None:
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # 1. Pin 3 holdings to My Portfolio & verify shared Portfolio Domino Risk detection
    for slug in ("aave", "compound", "pendle"):
        r_pin = client.put(f"/api/portfolio/{slug}", json={"status": "holding", "notes": "core"})
        assert r_pin.status_code == 200
        assert r_pin.json()["item"]["protocol_slug"] == slug

    r_bad_pin = client.put("/api/portfolio/does-not-exist", json={"status": "holding"})
    assert r_bad_pin.status_code == 404

    r_pf = client.get("/api/portfolio")
    assert r_pf.status_code == 200
    pf = r_pf.json()
    assert pf["counts"]["total"] == 3
    assert pf["counts"]["holding"] == 3
    assert len(pf["shared_domino_risks"]) >= 1
    assert any(r["affected_count"] >= 2 for r in pf["shared_domino_risks"])

    # /api/protocols surfaces portfolio_status for starred Watchlist rendering
    prots = client.get("/api/protocols").json()
    aave_row = next(p for p in prots if p["slug"] == "aave")
    assert aave_row["portfolio_status"] == "holding"

    # 2. Preview Daily Morning Brief (<=120 words, deterministic, zero Telegram side effects or state mutation)
    r_br = client.post("/api/actions/daily-brief?send_telegram=false")
    assert r_br.status_code == 200
    br = r_br.json()
    assert br["sent_telegram"] is False
    assert br["gate_d2_passed"] is True
    assert br["word_count"] <= 120
    assert "CRUX Morning Brief" in br["brief_text"]
    assert "Portfolio (3 pinned)" in br["brief_text"]
    assert client.get("/api/portfolio").json()["last_daily_brief_day_utc"] is None

    # Unpin cleanly
    r_del = client.delete("/api/portfolio/pendle")
    assert r_del.status_code == 200 and r_del.json()["removed"] is True
    assert client.get("/api/portfolio").json()["counts"]["total"] == 2

    # 3. Live 50-Protocol Market Radar returns summary, anomaly signals, and fee leaders
    r_rad = client.get("/api/radar")
    assert r_rad.status_code == 200
    rad = r_rad.json()
    assert rad["summary"]["total_protocols"] == 50
    assert len(rad["signals"]) >= 5
    assert len(rad["fee_leaders"]) >= 5
    assert rad["fee_leaders"][0]["annualized_fees_display"].startswith("$")

    # 4. Side-by-Side Token Compare returns 3 protocols & exact expected leaders (and rejects <2 tokens)
    r_cmp_bad = client.get("/api/compare?slugs=aave")
    assert r_cmp_bad.status_code == 400

    r_cmp = client.get("/api/compare?slugs=compound,aave,morpho")
    assert r_cmp.status_code == 200
    cmp_data = r_cmp.json()
    assert cmp_data["slugs"] == ["compound", "aave", "morpho"]
    assert len(cmp_data["protocols"]) == 3
    # Aave sits 2nd in the request order yet leads both real TVL and annualized fees
    assert cmp_data["leaders"]["real_tvl"] == "aave"
    assert cmp_data["leaders"]["annualized_fees"] == "aave"

    # 5. Opportunities & Engine Attribution endpoints respond cleanly
    r_opp = client.get("/api/opportunities")
    assert r_opp.status_code == 200
    assert r_opp.json()["daily_alerts_cap"] == 3

    r_eng = client.get("/api/engine-performance")
    assert r_eng.status_code == 200
    assert r_eng.json()["ledger_intact"] is True
    assert len(r_eng.json()["engines"]) >= 4


def test_dashboard_public_readonly_middleware_blocks_mutations_with_403(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Slice 5: CRUX_PUBLIC_READONLY=1 must allow GET reads and fail-closed HTTP 403 on mutations without token."""
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "super-secret-admin-token")

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # Read endpoints remain publicly shareable
    assert client.get("/").status_code == 200
    assert client.get("/app").status_code == 200
    assert client.get("/api/public/showcase").status_code == 200
    assert client.get("/api/opportunities").status_code == 200
    assert client.get("/api/engine-performance").status_code == 200

    # Mutating endpoints blocked with 403 without admin token
    r_blocked = client.put("/api/portfolio/aave", json={"status": "holding"})
    assert r_blocked.status_code == 403
    assert client.post("/api/actions/scan").status_code == 403
    assert client.post("/api/actions/watchdog/toggle", json={"enabled": True}).status_code == 403

    # Valid admin Bearer token is permitted cleanly
    r_allowed = client.put(
        "/api/portfolio/aave",
        json={"status": "holding", "notes": "admin"},
        headers={"Authorization": "Bearer super-secret-admin-token"},
    )
    assert r_allowed.status_code == 200


def test_dashboard_autostart_watchdog_on_boot(tmp_path: Path, monkeypatch) -> None:
    """VPS Reboot Resilience: CRUX_AUTOSTART_WATCHDOG=1 starts 24/7 Watchdog automatically inside lifespan."""
    import asyncio

    async def _idle_loop(self) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            return

    monkeypatch.setattr("crux.dashboard.app.WatchdogLoopController._loop", _idle_loop)
    monkeypatch.setenv("CRUX_AUTOSTART_WATCHDOG", "1")
    monkeypatch.setenv("CRUX_WATCHDOG_SCOPE", "portfolio")
    monkeypatch.setenv("CRUX_WATCHDOG_INTERVAL_SEC", "600")
    monkeypatch.setenv("CRUX_WATCHDOG_NOTIFY", "0")

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    with TestClient(app) as client:
        st = client.get("/api/watchdog/status").json()
        assert st["running"] is True
        assert st["scope"] == "portfolio"
        assert st["interval_sec"] == 600


def test_dashboard_cookie_session_auth_flow_and_healthz(tmp_path: Path, monkeypatch) -> None:
    """VPS Auth: CRUX_AUTH_ENABLED=1 serves /login HTML, issues HttpOnly session cookies, and keeps /healthz open."""
    from crux.dashboard.auth import hash_password_scrypt

    pw_hash = hash_password_scrypt("StrongTestPass!2026")
    monkeypatch.setenv("CRUX_AUTH_ENABLED", "1")
    monkeypatch.setenv("CRUX_LOGIN_USER", "ali")
    monkeypatch.setenv("CRUX_LOGIN_PASSWORD_HASH", pw_hash)
    monkeypatch.setenv("CRUX_SESSION_SECRET", "a" * 64)
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "b" * 64)

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # 1. Public landing (/), /healthz, /login, and vendored Lightweight Charts static JS remain accessible without session
    assert client.get("/").status_code == 200
    assert client.get("/healthz").status_code == 200
    r_login_page = client.get("/login")
    assert r_login_page.status_code == 200
    assert "CRUX INTELLIGENCE" in r_login_page.text
    assert 'href="/"' in r_login_page.text
    assert "Back to Overview" in r_login_page.text
    r_vendor_auth = client.get("/static/vendor/lightweight-charts.standalone.production.js")
    assert r_vendor_auth.status_code == 200
    assert "javascript" in r_vendor_auth.headers.get("content-type", "")
    assert "LightweightCharts" in r_vendor_auth.text

    # 2. Unauthenticated browser accessing /app redirects to /login?next=/app; protected API returns 401
    r_redir = client.get("/app", follow_redirects=False)
    assert r_redir.status_code == 303 and r_redir.headers["location"] == "/login?next=/app"
    assert client.get("/api/public/showcase").status_code == 200
    assert client.get("/api/opportunities").status_code == 401

    # 3. Bearer admin token works programmatically
    assert client.get("/api/opportunities", headers={"Authorization": f"Bearer {'b' * 64}"}).status_code == 200

    # 4. Wrong password rejected with 401
    assert client.post("/api/auth/login", json={"username": "ali", "password": "wrong"}).status_code == 401

    # 5. Valid credentials set HttpOnly cookie and grant full access (and /login redirects authenticated users to /app)
    r_ok = client.post("/api/auth/login", json={"username": "ali", "password": "StrongTestPass!2026"})
    assert r_ok.status_code == 200
    assert "crux_session" in r_ok.cookies
    r_app_ok = client.get("/app")
    assert r_app_ok.status_code == 200
    assert "CRUX v3 — Autonomous Crypto Intelligence Cockpit" in r_app_ok.text
    r_login_redir = client.get("/login", follow_redirects=False)
    assert r_login_redir.status_code == 303 and r_login_redir.headers["location"] == "/app"
    r_open_redir = client.get("/login?next=https://evil.example/steal", follow_redirects=False)
    assert r_open_redir.status_code == 303 and r_open_redir.headers["location"] == "/app"
    assert client.get("/api/opportunities").status_code == 200
    assert client.get("/api/overview").json()["auth_enabled"] is True

    # 6. Logout clears session cookie cleanly (also works when CRUX_PUBLIC_READONLY=1 is set)
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/opportunities").status_code == 401
    assert client.post("/api/auth/login", json={"username": "ali", "password": "StrongTestPass!2026"}).status_code == 200
    assert client.post("/api/actions/scan").status_code == 403
    assert client.post("/api/auth/logout").status_code == 200
    monkeypatch.delenv("CRUX_PUBLIC_READONLY", raising=False)

    # 7. Rotating spoofed X-Forwarded-For headers cannot bypass account-level throttling
    for i in range(10):
        r_bad = client.post(
            "/api/auth/login",
            json={"username": "ali", "password": "wrong"},
            headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.{i}"},
        )
        assert r_bad.status_code == 401
    r_throttled = client.post(
        "/api/auth/login",
        json={"username": "ali", "password": "StrongTestPass!2026"},
        headers={"X-Forwarded-For": "198.51.100.99"},
    )
    assert r_throttled.status_code == 429


def test_charts_time_dedupe_invalidation_decimal_and_interval_defaults(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Verify TradingView Lightweight Charts candle contract: ascending unique epoch-sec time, Decimal invalidation, interval defaults."""
    from decimal import Decimal
    from types import SimpleNamespace

    from crux.opportunities.charts import (
        normalize_and_dedupe_candles,
        parse_invalidation_price_decimal,
        resolve_chart_hours,
    )

    # 1. Interval default lookback hours and 12..336 clamping
    assert resolve_chart_hours("15m", None) == 48
    assert resolve_chart_hours("1h", None) == 72
    assert resolve_chart_hours("4h", None) == 168
    assert resolve_chart_hours("15m", 6) == 12
    assert resolve_chart_hours("4h", 500) == 336
    assert resolve_chart_hours("15m", 24) == 24

    # 2. Pure Decimal invalidation parser handles direct, relative %, micro-cap/huge fixed-point, and rejects invalid/non-price values
    assert parse_invalidation_price_decimal("63.50") == "63.50"
    assert parse_invalidation_price_decimal("$63.50") == "63.50"
    assert parse_invalidation_price_decimal("Price closes above $55") == "55"
    assert parse_invalidation_price_decimal("Price closes above $63.50.") == "63.50"
    rel_aave = parse_invalidation_price_decimal(
        "Invalidated if top-whale net skew flips below 0% or AAVE closes >8% below $250.5"
    )
    assert rel_aave is not None and Decimal(rel_aave) == Decimal("230.46")
    rel_above = parse_invalidation_price_decimal("closes >8% above $50.00")
    assert rel_above is not None and Decimal(rel_above) == Decimal("54")
    # Micro-cap & huge-base computed rules preserve exact fixed-point & fractional precision without truncation
    assert parse_invalidation_price_decimal("closes >8% below $0.00000010") == "0.000000092"
    rel_huge = parse_invalidation_price_decimal("closes >8% below $1000000000000000000000000000000.25")
    assert rel_huge == "920000000000000000000000000000.23"
    # Invalid / negative / zero relative percentage MUST fail closed (never fall through to base $50!)
    assert parse_invalidation_price_decimal("Price closes -8% below $50") is None
    assert parse_invalidation_price_decimal("closes 100% below $50") is None
    assert parse_invalidation_price_decimal("closes 0% below $50") is None
    assert parse_invalidation_price_decimal("closes 150% above $50") is None
    # Non-price metric clauses (fees, TVL, volume, OI, etc.) rejected unless separate explicit price clause exists
    assert parse_invalidation_price_decimal("Fees drop below $55", reference_price_usd=Decimal("50")) is None
    assert parse_invalidation_price_decimal("TVL drops below $55", reference_price_usd=Decimal("50")) is None
    assert parse_invalidation_price_decimal("Open interest falls below $55", reference_price_usd=Decimal("50")) is None
    assert (
        parse_invalidation_price_decimal(
            "Invalidated if fees drop below $55 or price closes below $48",
            reference_price_usd=Decimal("50"),
        )
        == "48"
    )
    assert parse_invalidation_price_decimal("Closes below $244.00") == "244.00"
    assert (
        parse_invalidation_price_decimal(
            "Invalidated if 7d fee run-rate drops below 1.2x 30d pace (< $1,200,000/wk)"
        )
        is None
    )
    assert parse_invalidation_price_decimal("Fees drop below $1,234.56/day") is None
    assert parse_invalidation_price_decimal("Invalidated if TVL drops under $5M") is None
    assert parse_invalidation_price_decimal("Invalidated if Snapshot proposal fails quorum") is None
    assert (
        parse_invalidation_price_decimal(
            "Invalidated if notional exceeds $500,000",
            min_price_usd=Decimal("50"),
            max_price_usd=Decimal("60"),
        )
        is None
    )

    # 3. Candle normalization sorts strictly ascending and deduplicates by epoch-second `time`
    raw_unsorted = [
        {"t": 1700007200000, "o": "60", "h": "62", "l": "59", "c": "61", "v": "100"},
        {"t": 1700003600000, "o": "58", "h": "59", "l": "57", "c": "58.5", "v": "50"},
        {"t": 1700003600000, "o": "58", "h": "60", "l": "57", "c": "59.5", "v": "75"},  # duplicate ts -> last wins
    ]
    norm = normalize_and_dedupe_candles(raw_unsorted)
    assert [c["time"] for c in norm] == [1700003600, 1700007200]
    assert norm[0]["c"] == "59.5"
    assert norm[0]["t"] == 1700003600000
    assert set(norm[0].keys()) == {"time", "t", "iso", "o", "h", "l", "c", "v"}

    # 4. GET /api/charts/{symbol} returns ascending deduplicated epoch-sec candles, default/explicit lookbacks, and Decimal invalidation_price_usd
    monkeypatch.setattr("crux.opportunities.charts._CANDLE_CACHE", {})
    captured_hl_reqs: list[dict] = []

    async def _fake_hl_post(_url: str, **kwargs):
        captured_hl_reqs.append(kwargs.get("json_body", {}))
        return SimpleNamespace(
            status_code=200,
            data=[
                {"t": 1700007200000, "o": "59.0", "h": "60.5", "l": "58.0", "c": "58.5", "v": "1400"},
                {"t": 1700003600000, "o": "59.5", "h": "60.0", "l": "58.8", "c": "59.0", "v": "900"},
                {"t": 1700003600000, "o": "59.5", "h": "60.2", "l": "58.8", "c": "59.2", "v": "950"},
                {"t": 1700010800000, "o": "58.5", "h": "59.0", "l": "56.0", "c": "56.24", "v": "2200"},
            ],
        )

    monkeypatch.setattr("crux.opportunities.charts.proxy_aware_post", _fake_hl_post)

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    r_15m = client.get(
        "/api/charts/HYPE",
        params={
            "interval": "15m",
            "ref_price": "59.20",
            "direction": "SHORT / FADE",
            "invalidation_text": "Price closes above $63.50",
        },
    )
    assert r_15m.status_code == 200
    d_15m = r_15m.json()
    assert d_15m["symbol"] == "HYPE"
    assert d_15m["interval"] == "15m"
    assert d_15m["hours"] == 48
    assert d_15m["invalidation_price_usd"] == "63.50"
    assert d_15m["change_since_ref_pct"] == "5.00"
    times = [c["time"] for c in d_15m["candles"]]
    assert times == sorted(set(times))
    assert times == [1700003600, 1700007200, 1700010800]
    assert all(isinstance(c["time"], int) and c["time"] == c["t"] // 1000 for c in d_15m["candles"])
    req_15m = captured_hl_reqs[-1]["req"]
    assert req_15m["interval"] == "15m"
    assert req_15m["endTime"] - req_15m["startTime"] == 48 * 3600 * 1000

    # 1h defaults to 72h, 4h defaults to 168h, explicit 336h is accepted, out-of-bounds rejected
    r_1h = client.get("/api/charts/HYPE?interval=1h")
    assert r_1h.status_code == 200
    assert r_1h.json()["hours"] == 72
    req_1h = captured_hl_reqs[-1]["req"]
    assert req_1h["endTime"] - req_1h["startTime"] == 72 * 3600 * 1000

    r_4h = client.get("/api/charts/HYPE?interval=4h")
    assert r_4h.status_code == 200
    assert r_4h.json()["hours"] == 168
    assert r_4h.json()["invalidation_price_usd"] is None
    req_4h = captured_hl_reqs[-1]["req"]
    assert req_4h["endTime"] - req_4h["startTime"] == 168 * 3600 * 1000

    r_336 = client.get("/api/charts/HYPE?interval=4h&hours=336")
    assert r_336.status_code == 200
    assert r_336.json()["hours"] == 336
    req_336 = captured_hl_reqs[-1]["req"]
    assert req_336["endTime"] - req_336["startTime"] == 336 * 3600 * 1000

    assert client.get("/api/charts/HYPE?interval=4h&hours=337").status_code == 422
    assert client.get("/api/charts/HYPE?interval=15m&hours=11").status_code == 422

    # Card/chart invalidation consistency: when ref_price is provided, candle highs/lows never widen the ref acceptance band
    # Here ref_price=20 -> band [8, 50], candles sit around 56..60.5; $55 is outside ref_price band so chart MUST agree with card (None)
    r_band = client.get(
        "/api/charts/HYPE",
        params={"interval": "15m", "ref_price": "20", "invalidation_text": "Price closes above $55"},
    )
    assert r_band.status_code == 200
    assert r_band.json()["invalidation_price_usd"] is None

    # 5. DefiLlama fallback computes interval-specific point span & spacing and preserves served hours
    monkeypatch.setattr("crux.opportunities.charts._CANDLE_CACHE", {})
    captured_llama_urls: list[str] = []

    async def _empty_hl_post(_url: str, **_kwargs):
        return SimpleNamespace(status_code=200, data=[])

    async def _fake_llama_get(url: str, **_kwargs):
        captured_llama_urls.append(url)
        step_s = 900 if "period=15m" in url else (14400 if "period=4h" in url else 3600)
        return SimpleNamespace(
            status_code=200,
            data={
                "coins": {
                    "ethereum:0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9": {
                        "prices": [
                            {"timestamp": 1700000000, "price": 248.0},
                            {"timestamp": 1700000000 + step_s, "price": 250.5},
                            {"timestamp": 1700000000 + 2 * step_s, "price": 252.0},
                        ]
                    }
                }
            },
        )

    monkeypatch.setattr("crux.opportunities.charts.proxy_aware_post", _empty_hl_post)
    monkeypatch.setattr("crux.opportunities.charts.proxy_aware_get", _fake_llama_get)

    r_llama_15m = client.get("/api/charts/AAVE?interval=15m&hours=120")
    assert r_llama_15m.status_code == 200
    d_llama_15m = r_llama_15m.json()
    assert d_llama_15m["source"] == "defillama_spot"
    assert d_llama_15m["hours"] == 84  # 336 capped 15m points = 84h, preserved (not overwritten to 120!)
    assert "period=15m&span=336" in captured_llama_urls[-1]
    assert d_llama_15m["candles"][1]["time"] - d_llama_15m["candles"][0]["time"] == 900

    r_llama_4h = client.get("/api/charts/AAVE?interval=4h&hours=12")
    assert r_llama_4h.status_code == 200
    d_llama_4h = r_llama_4h.json()
    assert d_llama_4h["hours"] == 12
    assert "period=4h&span=3" in captured_llama_urls[-1]
    assert d_llama_4h["candles"][1]["time"] - d_llama_4h["candles"][0]["time"] == 14400

    r_llama_4h_ceil = client.get("/api/charts/AAVE?interval=4h&hours=14")
    assert r_llama_4h_ceil.status_code == 200
    d_llama_4h_ceil = r_llama_4h_ceil.json()
    assert d_llama_4h_ceil["hours"] == 16  # ceil(14/4)=4 points * 4h = 16h served
    assert "period=4h&span=4" in captured_llama_urls[-1]
    assert d_llama_4h_ceil["candles"][1]["time"] - d_llama_4h_ceil["candles"][0]["time"] == 14400

    # 6. GET /api/opportunities enriches each setup with authoritative Decimal invalidation_price_usd
    from datetime import datetime, timedelta, timezone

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

    store = BiTemporalStore(tmp_path / "crux.db")
    now = datetime.now(timezone.utc)
    store.upsert_opportunity_setup(
        OpportunitySetup(
            setup_id="OPP-INV-AAVE-1",
            asset_symbol="AAVE",
            protocol_slug="aave",
            display_name="Aave",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.LONG,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES],
            score=Decimal("82.0"),
            sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("52")),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal("250.5"),
            btc_benchmark_price_usd=Decimal("95000"),
            why_now="Whales long [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition="Invalidated if top-whale net skew flips below 0% or AAVE closes >8% below $250.5",
                metric="whale_skew_pct",
                threshold_value="< 0%",
                horizon_days=3,
            ),
            bear_risk="Reversal risk [E-0123456789ab].",
            bear_gate_d2_passed=True,
            receipt_ids=["E-0123456789ab"],
            venue_links={},
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=3),
        )
    )
    store.upsert_opportunity_setup(
        OpportunitySetup(
            setup_id="OPP-INV-FEE-2",
            asset_symbol="UNI",
            protocol_slug="uniswap",
            display_name="Uniswap",
            linkage_status=LinkageStatus.REGISTRY_VERIFIED,
            direction=SetupDirection.LONG,
            primary_engine=SignalEngine.FEE_BREAKOUTS,
            engines_fired=[SignalEngine.FEE_BREAKOUTS],
            score=Decimal("76.0"),
            sub_scores=OpportunitySubScores(fee_accel_pts=Decimal("50")),
            horizon=HorizonBucket.SWING_14D,
            reference_price_usd=Decimal("10.0"),
            btc_benchmark_price_usd=Decimal("95000"),
            why_now="Fees accelerating [E-abcdef012345].",
            invalidation=InvalidationRule(
                condition="Invalidated if 7d fee run-rate drops below 1.2x 30d pace (< $1,200,000/wk)",
                metric="fee_accel_7d_vs_30d_x",
                threshold_value="< 1.20x",
                horizon_days=14,
            ),
            bear_risk="Fee decay risk [E-abcdef012345].",
            bear_gate_d2_passed=True,
            receipt_ids=["E-abcdef012345"],
            venue_links={},
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=14),
        )
    )
    r_opps = client.get("/api/opportunities")
    assert r_opps.status_code == 200
    opps_payload = r_opps.json()
    by_id = {s["setup_id"]: s for s in opps_payload["setups"]}
    top_by_id = {s["setup_id"]: s for s in opps_payload["top_setups"]}
    assert Decimal(by_id["OPP-INV-AAVE-1"]["invalidation_price_usd"]) == Decimal("230.46")
    assert Decimal(top_by_id["OPP-INV-AAVE-1"]["invalidation_price_usd"]) == Decimal("230.46")
    assert by_id["OPP-INV-AAVE-1"]["target_price_usd"] is not None
    assert Decimal(by_id["OPP-INV-AAVE-1"]["target_price_usd"]) > Decimal("250.5")
    assert by_id["OPP-INV-FEE-2"]["invalidation_price_usd"] is None
    assert top_by_id["OPP-INV-FEE-2"]["invalidation_price_usd"] is None


def test_hl_whale_stop_buffer_gate_d2_and_chart_indicators() -> None:
    """Verify HL Whales volatility stop buffers pass Gate D2 & Decimal EMA20/EMA50/VWAP math."""
    from datetime import datetime, timezone

    from crux.daemon.notifier import format_opportunity_alert_brief
    from crux.gates.citation_linter import lint_markdown_output
    from crux.opportunities.charts import (
        compute_candle_indicators_decimal,
        parse_invalidation_price_decimal,
    )
    from crux.opportunities.hl_whales import (
        WhaleCohortAggregate,
        compute_hl_stop_and_target_decimal,
        evaluate_hl_whale_and_squeeze_signals,
    )
    from crux.opportunities.scorer import score_and_merge_signals
    from crux.opportunities.universe import HyperliquidPerpMarket, RegistryBridge
    from crux.registry import load_registry
    from crux.schemas.opportunity import SetupDirection

    # 1. Calm vs volatile SHORT & LONG stop buffers scale strictly in [6%, 12%] and separate from entry
    buf_calm, stop_calm, tgt_calm = compute_hl_stop_and_target_decimal(
        mark_price_usd=Decimal("60.00"),
        change_24h_pct=Decimal("1.0"),
        direction=SetupDirection.SHORT,
    )
    assert buf_calm == Decimal("6.5")
    assert stop_calm == Decimal("63.90")
    assert tgt_calm == Decimal("52.20")

    buf_vol, stop_vol, tgt_vol = compute_hl_stop_and_target_decimal(
        mark_price_usd=Decimal("0.002333"),
        change_24h_pct=Decimal("-18.0"),
        direction=SetupDirection.SHORT,
    )
    assert buf_vol == Decimal("12.0")
    assert stop_vol > Decimal("0.002333")
    assert Decimal("0") < tgt_vol < Decimal("0.002333")

    # 2. Full HL Whales SHORT signal separates INVAL from REF and passes Universal Gate D2 on Telegram text
    reg = load_registry(Path("crux-vault"))
    bridge = RegistryBridge.from_registry(reg)
    now = datetime.now(timezone.utc)
    mkts = [
        HyperliquidPerpMarket(
            coin="HYPE",
            mark_price_usd=Decimal("59.954"),
            prev_day_price_usd=Decimal("58.00"),
            change_24h_pct=Decimal("3.37"),
            day_volume_usd=Decimal("120000000"),
            open_interest_usd=Decimal("800000000"),
            funding_8h_bps=Decimal("4.2"),
            max_leverage=10,
        )
    ]
    aggs = {
        "HYPE": WhaleCohortAggregate(
            coin="HYPE",
            long_notional_usd=Decimal("500000"),
            short_notional_usd=Decimal("50000000"),
            net_notional_usd=Decimal("-49500000"),
            gross_notional_usd=Decimal("50500000"),
            skew_pct=Decimal("-98.0"),
            long_whales=1,
            short_whales=15,
            total_whales=16,
        )
    }
    sigs = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=mkts,
        whale_aggs=aggs,
        depth_by_coin={"HYPE": Decimal("2500000")},
        bridge=bridge,
        traders_polled=50,
        now=now,
    )
    assert len(sigs) == 1
    sig = sigs[0]
    assert sig.direction == SetupDirection.SHORT
    assert "funding normalizes below +1.0 bps" in sig.invalidation.condition
    parsed_stop = parse_invalidation_price_decimal(
        sig.invalidation.condition,
        reference_price_usd=sig.reference_price_usd,
    )
    assert parsed_stop is not None
    assert Decimal(parsed_stop) > sig.reference_price_usd
    assert Decimal(sig.metrics["target_price_usd"]) < sig.reference_price_usd

    # Neutral-funding whale-led SHORT must NOT use already-satisfied funding-normalization clause
    neutral_mkts = [
        HyperliquidPerpMarket(
            coin="HYPE",
            mark_price_usd=Decimal("59.954"),
            prev_day_price_usd=Decimal("59.00"),
            change_24h_pct=Decimal("1.62"),
            day_volume_usd=Decimal("120000000"),
            open_interest_usd=Decimal("800000000"),
            funding_8h_bps=Decimal("-1.5"),
            max_leverage=10,
        )
    ]
    neutral_sigs = evaluate_hl_whale_and_squeeze_signals(
        liquid_markets=neutral_mkts,
        whale_aggs=aggs,
        depth_by_coin={"HYPE": Decimal("2500000")},
        bridge=bridge,
        traders_polled=50,
        now=now,
    )
    assert len(neutral_sigs) == 1
    assert "top-whale net skew flips above 0%" in neutral_sigs[0].invalidation.condition
    assert "funding normalizes" not in neutral_sigs[0].invalidation.condition

    setups = score_and_merge_signals(
        signals=sigs,
        btc_benchmark_price_usd=Decimal("95000"),
        vault_dir=Path("crux-vault"),
        now=now,
    )
    assert len(setups) == 1
    brief = format_opportunity_alert_brief(setups[0])
    lint = lint_markdown_output(brief, {sig.receipt.receipt_id: sig.receipt}, now=now)
    assert lint.passed, f"Gate D2 failed on HL Whale stop brief: {lint.violations}"

    # 3. Decimal EMA20, EMA50, and VWAP chart indicator math
    candles = [
        {
            "time": 1700000000 + i * 3600,
            "o": str(Decimal("100") + Decimal(i)),
            "h": str(Decimal("102") + Decimal(i)),
            "l": str(Decimal("98") + Decimal(i)),
            "c": str(Decimal("100") + Decimal(i)),
            "v": "1000",
        }
        for i in range(60)
    ]
    ind = compute_candle_indicators_decimal(candles, has_volume=True)
    assert len(ind["ema20"]) == 41  # 60 - 20 + 1
    assert len(ind["ema50"]) == 11  # 60 - 50 + 1
    assert len(ind["vwap"]) == 60
    # First EMA20 seed is exact SMA of 100..119 = 109.5
    assert Decimal(ind["ema20"][0]["value"]) == Decimal("109.5")
    # Constant equal volume + symmetric h/l around c means first VWAP = 100, final VWAP = 129.5
    assert Decimal(ind["vwap"][0]["value"]) == Decimal("100")
    assert Decimal(ind["vwap"][-1]["value"]) == Decimal("129.5")

    ind_spot = compute_candle_indicators_decimal(candles[:15], has_volume=False)
    assert ind_spot["ema20"] == []
    assert ind_spot["ema50"] == []
    assert ind_spot["vwap"] == []


@pytest.mark.asyncio
async def test_auto_paper_trader_and_stop_target_alerts(tmp_path: Path) -> None:
    """Verify auto-paper deduplication, stop/target/horizon triggers, and manual non-auto-close alerts."""
    from datetime import datetime, timedelta, timezone

    from crux.opportunities.paper_trader import (
        auto_log_paper_trades,
        evaluate_open_journal_triggers,
    )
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

    store = BiTemporalStore(tmp_path / "crux.db")
    now = datetime.now(timezone.utc)

    s_short = OpportunitySetup(
        setup_id="OPP-PAPER-HYPE-1",
        asset_symbol="HYPE",
        protocol_slug="hyperliquid",
        display_name="Hyperliquid",
        linkage_status=LinkageStatus.REGISTRY_VERIFIED,
        direction=SetupDirection.SHORT,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("82.5"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("55")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("60.00"),
        btc_benchmark_price_usd=Decimal("95000"),
        why_now="Whales net short [E-0123456789ab].",
        invalidation=InvalidationRule(
            condition="Invalidated if HYPE closes above $64.20 (7.0% stop)",
            metric="invalidation_stop_price_usd",
            threshold_value="> $64.20",
            horizon_days=3,
        ),
        bear_risk="Squeeze risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        metrics={"target_price_usd": "51.60"},
        venue_links={},
        created_at_utc=now,
        resolve_at_utc=now + timedelta(days=3),
    )
    s_long_active = OpportunitySetup(
        setup_id="OPP-PAPER-SOL-2",
        asset_symbol="SOL",
        protocol_slug=None,
        display_name="SOL Perp",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("75.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("45")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("100.00"),
        btc_benchmark_price_usd=Decimal("95000"),
        why_now="Whales net long [E-0123456789ab].",
        invalidation=InvalidationRule(
            condition="Invalidated if SOL closes below $92.00 (8.0% stop)",
            metric="invalidation_stop_price_usd",
            threshold_value="< $92.00",
            horizon_days=3,
        ),
        bear_risk="Reversal risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        venue_links={},
        created_at_utc=now,
        resolve_at_utc=now + timedelta(hours=1),
    )
    s_already_expired = OpportunitySetup(
        setup_id="OPP-PAPER-EXPIRED-3",
        asset_symbol="AVAX",
        protocol_slug=None,
        display_name="AVAX Perp",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("88.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("60")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("30.00"),
        btc_benchmark_price_usd=Decimal("95000"),
        why_now="Expired setup [E-0123456789ab].",
        invalidation=InvalidationRule(
            condition="Invalidated if AVAX closes below $27.60 (8.0% stop)",
            metric="invalidation_stop_price_usd",
            threshold_value="< $27.60",
            horizon_days=3,
        ),
        bear_risk="Expired risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        venue_links={},
        created_at_utc=now - timedelta(days=4),
        resolve_at_utc=now - timedelta(hours=1),
    )
    s_stale_locked = OpportunitySetup(
        setup_id="OPP-PAPER-STALE-4",
        asset_symbol="ARB",
        protocol_slug="arbitrum",
        display_name="Arbitrum",
        linkage_status=LinkageStatus.REGISTRY_VERIFIED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("74.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("44")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("1.00"),
        btc_benchmark_price_usd=Decimal("95000"),
        why_now="Older locked setup [E-0123456789ab].",
        invalidation=InvalidationRule(
            condition="Invalidated if ARB closes below $0.92 (8.0% stop)",
            metric="invalidation_stop_price_usd",
            threshold_value="< $0.92",
            horizon_days=3,
        ),
        bear_risk="Reversal risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        venue_links={},
        created_at_utc=now - timedelta(hours=6),
        resolve_at_utc=now + timedelta(days=2),
    )
    store.upsert_opportunity_setup(s_short)
    store.upsert_opportunity_setup(s_long_active)
    store.upsert_opportunity_setup(s_already_expired)
    store.upsert_opportunity_setup(s_stale_locked)

    # 1. Without live marks: opens ONLY fresh active setups (HYPE + SOL), rejecting expired AVAX and stale ARB
    opened = auto_log_paper_trades(store=store, size_usd=Decimal("1000"), max_open=8, now=now)
    assert [t["asset_symbol"] for t in opened] == ["HYPE", "SOL"]
    assert all(t["trade_mode"] == "paper_auto" for t in opened)
    hype_paper = next(t for t in opened if t["asset_symbol"] == "HYPE")
    assert Decimal(hype_paper["invalidation_price_usd"]) == Decimal("64.20")
    assert Decimal(hype_paper["target_price_usd"]) == Decimal("51.60")
    assert auto_log_paper_trades(store=store, size_usd=Decimal("1000"), max_open=8, now=now) == []

    # 1b. With live marks: stale locked ARB enters at CURRENT live mark $1.20 (NOT retrospective $1.00!) & expired AVAX still rejected
    opened_live = auto_log_paper_trades(
        store=store,
        live_mark_prices={"ARB": Decimal("1.20"), "AVAX": Decimal("35.00")},
        size_usd=Decimal("1000"),
        max_open=8,
        now=now,
    )
    assert [t["asset_symbol"] for t in opened_live] == ["ARB"]
    assert Decimal(opened_live[0]["entry_price_usd"]) == Decimal("1.20")
    assert Decimal(opened_live[0]["invalidation_price_usd"]) < Decimal("1.20")

    # 2. Manual trade on ETH with stop at $3600 (should alert once under Gate D2, NOT auto-close!)
    eth_manual = store.open_journal_trade(
        asset_symbol="ETH",
        direction="SHORT",
        entry_price_usd=Decimal("3400.00"),
        invalidation_price_usd=Decimal("3600.00"),
        target_price_usd=Decimal("3000.00"),
        size_usd=Decimal("2000"),
        trade_mode="manual",
    )

    # 3. Advance clock +2h past SOL's horizon; trigger HYPE target hit, SOL horizon expiry, ETH manual stop hit
    later = now + timedelta(hours=2)
    res1 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={
            "HYPE": Decimal("51.00"),
            "SOL": Decimal("104.00"),
            "ETH": Decimal("3620.00"),
        },
        notify=True,
        dry_run=True,
        now=later,
    )
    assert res1["alerts_sent"] == 3
    assert res1["auto_closed"] == 2  # HYPE paper (target) + SOL paper (horizon); ETH manual stays OPEN!
    assert all(ev["gate_d2_delivered"] and ev["receipt_id"] for ev in res1["events"])
    for ev in res1["events"]:
        assert store.get_receipt_by_id(ev["receipt_id"]) is not None

    hype_after = store.get_journal_trade(hype_paper["trade_id"])
    assert hype_after is not None and hype_after["status"] == "CLOSED"
    assert Decimal(hype_after["realized_pnl_pct"]) == Decimal("15.00")
    assert Decimal(hype_after["realized_pnl_usd"]) == Decimal("150.00")
    assert hype_after["target_alert_sent_at_utc"] is not None

    sol_after = store.get_journal_trade(next(t["trade_id"] for t in opened if t["asset_symbol"] == "SOL"))
    assert sol_after is not None and sol_after["status"] == "CLOSED"
    assert Decimal(sol_after["realized_pnl_pct"]) == Decimal("4.00")

    eth_after = store.get_journal_trade(eth_manual["trade_id"])
    assert eth_after is not None and eth_after["status"] == "OPEN"
    assert eth_after["stop_alert_sent_at_utc"] is not None

    # 4. Re-running monitor at same prices NEVER double-alerts the already-pinged manual stop
    res2 = await evaluate_open_journal_triggers(
        store=store,
        mark_prices={"ETH": Decimal("3650.00")},
        notify=True,
        dry_run=True,
        now=later,
    )
    assert res2["alerts_sent"] == 0
    assert res2["auto_closed"] == 0

    # 5. API POST /api/journal/auto-paper endpoint works cleanly (idempotent)
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)
    r_sync = client.post("/api/journal/auto-paper")
    assert r_sync.status_code == 200
    assert r_sync.json()["opened_count"] == 0  # active setups already logged; expired AVAX skipped


def test_auto_paper_alert_grade_priority_slots_never_starved(tmp_path: Path) -> None:
    """Verify Score >= 80 Telegram alert setups bypass a full 70-79 max_open cap via alert_reserve."""
    from datetime import datetime, timedelta, timezone

    from crux.opportunities.paper_trader import auto_log_paper_trades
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

    store = BiTemporalStore(tmp_path / "crux.db")
    now = datetime.now(timezone.utc)

    def _mk(sid: str, sym: str, score: str, px: str, direction: SetupDirection = SetupDirection.LONG) -> OpportunitySetup:
        return OpportunitySetup(
            setup_id=sid,
            asset_symbol=sym,
            protocol_slug=None,
            display_name=f"{sym} Perp",
            linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
            direction=direction,
            primary_engine=SignalEngine.HL_WHALES,
            engines_fired=[SignalEngine.HL_WHALES],
            score=Decimal(score),
            sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("45")),
            horizon=HorizonBucket.SQUEEZE_3D,
            reference_price_usd=Decimal(px),
            btc_benchmark_price_usd=Decimal("95000"),
            why_now=f"{sym} setup [E-0123456789ab].",
            invalidation=InvalidationRule(
                condition=f"Invalidated if {sym} moves against entry",
                metric="invalidation_stop_price_usd",
                threshold_value="8%",
                horizon_days=3,
            ),
            bear_risk="Risk [E-0123456789ab].",
            bear_gate_d2_passed=True,
            receipt_ids=["E-0123456789ab"],
            venue_links={},
            created_at_utc=now,
            resolve_at_utc=now + timedelta(days=3),
        )

    # Fill base max_open=2 with two lower-70s setups
    store.upsert_opportunity_setup(_mk("OPP-LOW-1", "KPEPE", "70.4", "0.0035"))
    store.upsert_opportunity_setup(_mk("OPP-LOW-2", "VVV", "71.0", "22.00"))
    first = auto_log_paper_trades(store=store, max_open=2, alert_reserve=2, now=now)
    assert [t["asset_symbol"] for t in first] == ["VVV", "KPEPE"]

    # Now add a 78.0 setup (should wait for base slot) AND two >=80.0 alert setups (MUST open via alert_reserve!)
    store.upsert_opportunity_setup(_mk("OPP-MID-3", "BTC", "78.0", "48000", SetupDirection.SHORT))
    store.upsert_opportunity_setup(_mk("OPP-ALERT-4", "TAO", "80.0", "142.95", SetupDirection.LONG))
    store.upsert_opportunity_setup(_mk("OPP-ALERT-5", "HYPE", "84.5", "60.00", SetupDirection.SHORT))
    store.upsert_opportunity_setup(_mk("OPP-ALERT-6", "SUI", "81.0", "2.10", SetupDirection.LONG))

    second = auto_log_paper_trades(store=store, max_open=2, alert_reserve=2, now=now)
    # Highest-scoring 80+ alerts fill the 2 reserve slots (HYPE 84.5, SUI 81.0); BTC 78.0 & TAO 80.0 wait at hard cap 4
    assert [t["asset_symbol"] for t in second] == ["HYPE", "SUI"]

    # Hard ceiling (max_open + alert_reserve = 4) strictly respected on re-run
    assert auto_log_paper_trades(store=store, max_open=2, alert_reserve=2, now=now) == []


def test_journal_summary_total_combined_pnl_decimal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify /api/journal summary reports exact Decimal total_pnl_usd = realized + unrealized."""
    from crux.storage.bitemporal import BiTemporalStore

    store = BiTemporalStore(tmp_path / "crux.db")
    # Closed trade: SHORT ETH $1000 @ $2000 -> closed @ $2400 = -20.00% (-$200.00)
    t_closed = store.open_journal_trade(
        asset_symbol="ETH",
        direction="SHORT",
        entry_price_usd=Decimal("2000.00"),
        size_usd=Decimal("1000.00"),
        trade_mode="paper_auto",
    )
    store.close_journal_trade(t_closed["trade_id"], exit_price_usd=Decimal("2400.00"))

    # Open trade: LONG HYPE $1000 @ $50.00 -> live mark $52.50 = +5.00% (+$50.00)
    store.open_journal_trade(
        asset_symbol="HYPE",
        direction="LONG",
        entry_price_usd=Decimal("50.00"),
        size_usd=Decimal("1000.00"),
        trade_mode="paper_auto",
    )

    async def _fake_marks(*, use_cache: bool = True) -> dict[str, Decimal]:
        _ = use_cache
        return {"HYPE": Decimal("52.50")}

    monkeypatch.setattr("crux.dashboard.app.fetch_live_hl_mark_prices", _fake_marks)

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)
    resp = client.get("/api/journal?status=ALL&live_prices=true")
    assert resp.status_code == 200
    summary = resp.json()["summary"]
    assert summary["total_realized_pnl_usd"] == "-200.00"
    assert summary["total_unrealized_pnl_usd"] == "50.00"
    assert summary["total_pnl_usd"] == "-150.00"
