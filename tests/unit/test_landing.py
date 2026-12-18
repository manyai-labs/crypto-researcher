"""Unit tests for the Crux v2 Landing Page routing, static asset safety, auth boundary, and /api/public/showcase."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from crux.dashboard.app import create_dashboard_app
from crux.dashboard.auth import hash_password_scrypt, sanitize_next_url
from crux.storage.bitemporal import BiTemporalStore


def test_landing_routes_fallback_built_bundle_and_asset_traversal_protection(tmp_path: Path) -> None:
    """Verify /, /app, /dashboard, fallback HTML, MIME types, and strict /landing-assets traversal blocking."""
    empty_landing = tmp_path / "unbuilt-landing"
    app_fallback = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
        landing_dir=empty_landing,
    )
    client_fb = TestClient(app_fallback)

    # 1. Fallback HTML renders cleanly with CTA to /app when bundle is not yet built
    r_fb = client_fb.get("/")
    assert r_fb.status_code == 200
    assert "text/html" in r_fb.headers.get("content-type", "")
    assert 'href="/app"' in r_fb.text
    assert "npm run build" in r_fb.text

    # 2. /dashboard redirects 302 -> /app; /app serves cockpit with back-to-overview link
    r_dash = client_fb.get("/dashboard", follow_redirects=False)
    assert r_dash.status_code == 302
    assert r_dash.headers["location"] == "/app"

    r_app = client_fb.get("/app")
    assert r_app.status_code == 200
    assert "CRUX v3 — Autonomous Crypto Intelligence Cockpit" in r_app.text
    assert "/cockpit-assets/assets/" in r_app.text
    assert "/static/vendor/lightweight-charts.standalone.production.js" in r_app.text
    assert client_fb.get("/cockpit-assets/%2e%2e/index.html").status_code == 404

    # 3. Built landing bundle serves index.html at / and assets at /landing-assets/*
    built_landing = tmp_path / "static" / "landing"
    (built_landing / "assets").mkdir(parents=True)
    # Place a sibling "secret" file outside landing/ (mirrors static/index.html next to static/landing/)
    (tmp_path / "static" / "secret-cockpit.html").write_text("SECRET_COCKPIT_HTML", encoding="utf-8")
    (built_landing / "index.html").write_text(
        '<!doctype html><html><body><script type="module" src="/landing-assets/assets/main-abc123.js"></script></body></html>',
        encoding="utf-8",
    )
    (built_landing / "assets" / "main-abc123.js").write_text("console.log('crux-landing');", encoding="utf-8")
    (built_landing / "assets" / "style-abc123.css").write_text("body{background:#07090e;}", encoding="utf-8")
    (built_landing / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")

    app_built = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger2.jsonl",
        db_path=tmp_path / "crux2.db",
        shadow_db_path=tmp_path / "shadow2.db",
        landing_dir=built_landing,
    )
    client = TestClient(app_built)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "/landing-assets/assets/main-abc123.js" in r_root.text

    r_js = client.get("/landing-assets/assets/main-abc123.js")
    assert r_js.status_code == 200
    assert "javascript" in r_js.headers.get("content-type", "")
    assert "immutable" in r_js.headers.get("cache-control", "")
    assert "crux-landing" in r_js.text

    r_css = client.get("/landing-assets/assets/style-abc123.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers.get("content-type", "")

    r_svg = client.get("/landing-assets/favicon.svg")
    assert r_svg.status_code == 200
    assert "image/svg+xml" in r_svg.headers.get("content-type", "")

    # 4. Path-traversal, backslash, drive-letter, directory, and missing-file attempts MUST fail closed with 404
    #    across BOTH /landing-assets/ AND /cockpit-assets/
    built_cockpit = tmp_path / "static" / "cockpit"
    (built_cockpit / "assets").mkdir(parents=True)
    (built_cockpit / "index.html").write_text("<html><body>cockpit</body></html>", encoding="utf-8")
    (built_cockpit / "assets" / "cockpit-abc.js").write_text("console.log('cockpit');", encoding="utf-8")

    app_built = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger2.jsonl",
        db_path=tmp_path / "crux2.db",
        shadow_db_path=tmp_path / "shadow2.db",
        landing_dir=built_landing,
        cockpit_dir=built_cockpit,
    )
    client_both = TestClient(app_built)
    assert client_both.get("/cockpit-assets/assets/cockpit-abc.js").status_code == 200

    for prefix in ("/landing-assets", "/cockpit-assets"):
        traversal_vectors = [
            f"{prefix}/%2e%2e/secret-cockpit.html",
            f"{prefix}/..%2fsecret-cockpit.html",
            f"{prefix}/..%5csecret-cockpit.html",
            f"{prefix}/assets/%2e%2e/%2e%2e/secret-cockpit.html",
            f"{prefix}/C:/Windows/win.ini",
            f"{prefix}/assets",
            f"{prefix}/assets/does-not-exist.js",
        ]
        for url in traversal_vectors:
            resp = client_both.get(url)
            assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}"
            assert "SECRET_COCKPIT_HTML" not in resp.text

    # 5. Symlink escape outside landing_dir and cockpit_dir blocked when OS permits symlink creation
    for root_dir, prefix in ((built_landing, "/landing-assets"), (built_cockpit, "/cockpit-assets")):
        escape_link = root_dir / "assets" / "escape.html"
        try:
            escape_link.symlink_to(tmp_path / "static" / "secret-cockpit.html")
        except OSError:
            escape_link = None
        if escape_link is not None:
            r_sym = client_both.get(f"{prefix}/assets/escape.html")
            assert r_sym.status_code == 404
            assert "SECRET_COCKPIT_HTML" not in r_sym.text


def test_public_showcase_contract_zero_secrets_tamper_handling_and_cache_isolation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Verify GET /api/public/showcase exact schema, zero private/secret leakage, tamper handling, and app-scoped cache."""
    # Inject fake secrets into env and private user data into SQLite DB; NONE may leak in /api/public/showcase
    secret_sentinel = "sk-live-super-secret-sentinel-99999"
    monkeypatch.setenv("VENICE_API_KEY", secret_sentinel)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-sentinel-88888")
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "admin-token-sentinel-77777")

    db_path = tmp_path / "crux.db"
    store = BiTemporalStore(db_path)
    store.upsert_portfolio_item(protocol_slug="aave", status="holding", notes="PRIVATE_PORTFOLIO_NOTE_12345")
    store.open_journal_trade(
        asset_symbol="HYPE",
        direction="SHORT",
        entry_price_usd=Decimal("60.00"),
        size_usd=Decimal("12345"),
        notes="PRIVATE_JOURNAL_NOTE_67890",
    )

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    r = client.get("/api/public/showcase")
    assert r.status_code == 200
    data = r.json()
    raw_json = json.dumps(data)

    # Zero secrets or private user data leakage
    for forbidden in (
        secret_sentinel,
        "sk-openai-sentinel-88888",
        "admin-token-sentinel-77777",
        "PRIVATE_PORTFOLIO_NOTE_12345",
        "PRIVATE_JOURNAL_NOTE_67890",
    ):
        assert forbidden not in raw_json

    # Exact top-level schema contract
    assert data["schema_version"] == 1
    assert isinstance(data["generated_at_utc"], str) and data["generated_at_utc"].endswith("Z")

    tel = data["telemetry"]
    assert tel["protocol_count"] == 50
    assert tel["chain_count"] == 6
    assert tel["total_receipt_count"] >= tel["verified_receipt_count"] > 0
    assert tel["total_receipt_count"] == tel["verified_receipt_count"] + tel["unverified_receipt_count"]
    assert tel["contagion_edge_count"] == data["contagion"]["edge_count"] >= 65
    assert tel["ledger_entry_count"] == 0
    assert tel["ledger_chain_valid"] is True
    assert tel["oracle_template_count"] == 6
    assert tel["stripped_secret_count"] == 24

    # Chains & categories aggregate back to all 50 protocols
    assert sum(c["count"] for c in data["chains"]) == 50
    assert sum(c["count"] for c in data["categories"]) == 50
    assert data["chains"][0]["label"] == "Ethereum"

    # Featured receipts include real verified receipts for the 4 flagship protocols (<= 8 string metrics each)
    featured_slugs = [item["slug"] for item in data["featured_receipts"]]
    assert featured_slugs == ["aave", "hyperliquid", "pendle", "pyusd-solana"]
    for item in data["featured_receipts"]:
        assert item["status"] == "VERIFIED"
        assert item["receipt_id"].startswith("E-")
        assert len(item["raw_payload_sha256"]) == 64
        assert 1 <= len(item["extracted_metrics"]) <= 8
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in item["extracted_metrics"].items())

    # Contagion edges sorted deterministically and match dependency_types summary
    edges = data["contagion"]["edges"]
    assert len(edges) == data["contagion"]["edge_count"]
    assert sum(data["contagion"]["dependency_types"].values()) == len(edges)
    sort_keys = [(e["source_node"], e["target_protocol"], e["dependency_type"]) for e in edges]
    assert sort_keys == sorted(sort_keys)

    # All 50 canonical protocols present with string-or-null highlights
    assert len(data["protocols"]) == 50
    aave = next(p for p in data["protocols"] if p["slug"] == "aave")
    assert aave["chain_id"] == "eip155:1"
    assert aave["chain_label"] == "Ethereum"
    assert aave["expected_decimals"] == 18
    assert aave["verified_receipts"] > 0
    assert set(aave["highlights"].keys()) == {
        "net_tvl_usd",
        "fees_30d_usd",
        "sell_impact_250k_bps",
        "mid_price_usd",
        "is_upgradeable_proxy",
        "mint_authority_active",
    }
    for val in aave["highlights"].values():
        assert val is None or isinstance(val, str)

    # Tampered ledger degrades gracefully (200 with ledger_chain_valid=False, never 500)
    tampered_ledger = tmp_path / "tampered.jsonl"
    tampered_ledger.write_text(
        '{"seq":1,"prev_hash":"deadbeef","record_type":"FORECAST_COMMIT","committed_at_utc":"2026-12-10T00:00:00Z","payload":{},"entry_hash":"bad"}\n',
        encoding="utf-8",
    )
    app_tampered = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tampered_ledger,
        db_path=tmp_path / "crux_t.db",
        shadow_db_path=tmp_path / "shadow_t.db",
    )
    r_tampered = TestClient(app_tampered).get("/api/public/showcase")
    assert r_tampered.status_code == 200
    assert r_tampered.json()["telemetry"]["ledger_chain_valid"] is False
    assert r_tampered.json()["telemetry"]["ledger_entry_count"] == 0

    # App-scoped cache isolation: a minimal 1-protocol vault returns protocol_count == 1 without colliding with the 50-protocol app
    mini_vault = tmp_path / "mini-vault"
    mini_vault.mkdir()
    (mini_vault / "registry.yaml").write_text(
        """schema_version: 1
protocols:
  - slug: aave
    name: Aave
    category: lending
    tier: major_evm
    chain_id: "eip155:1"
    token_address: "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9"
    expected_decimals: 18
""",
        encoding="utf-8",
    )
    app_mini = create_dashboard_app(
        vault_dir=mini_vault,
        ledger_path=tmp_path / "mini-ledger.jsonl",
        db_path=tmp_path / "mini.db",
        shadow_db_path=tmp_path / "mini-shadow.db",
    )
    r_mini = TestClient(app_mini).get("/api/public/showcase")
    assert r_mini.status_code == 200
    assert r_mini.json()["telemetry"]["protocol_count"] == 1
    assert len(r_mini.json()["protocols"]) == 1


def test_auth_enabled_public_landing_and_sanitize_next_url(tmp_path: Path, monkeypatch) -> None:
    """Under CRUX_AUTH_ENABLED=1, /, /landing-assets/*, and /api/public/showcase stay public while /app stays protected."""
    pw_hash = hash_password_scrypt("StrongLandingPass!2026")
    monkeypatch.setenv("CRUX_AUTH_ENABLED", "1")
    monkeypatch.setenv("CRUX_LOGIN_USER", "ali")
    monkeypatch.setenv("CRUX_LOGIN_PASSWORD_HASH", pw_hash)
    monkeypatch.setenv("CRUX_SESSION_SECRET", "s" * 64)
    monkeypatch.setenv("CRUX_ADMIN_TOKEN", "t" * 64)

    built_landing = tmp_path / "static" / "landing"
    (built_landing / "assets").mkdir(parents=True)
    (tmp_path / "static" / "index.html").write_text("PROTECTED_COCKPIT", encoding="utf-8")
    (built_landing / "index.html").write_text("<html><body>PUBLIC_LANDING</body></html>", encoding="utf-8")
    (built_landing / "assets" / "app.js").write_text("export const ok = true;", encoding="utf-8")

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
        landing_dir=built_landing,
    )
    client = TestClient(app)

    # Public landing surface accessible without authentication
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "PUBLIC_LANDING" in r_root.text

    r_asset = client.get("/landing-assets/assets/app.js")
    assert r_asset.status_code == 200
    assert "javascript" in r_asset.headers.get("content-type", "")

    r_show = client.get("/api/public/showcase")
    assert r_show.status_code == 200
    assert r_show.json()["telemetry"]["protocol_count"] == 50

    # Traversal via /landing-assets STILL blocked under auth (cannot read sibling index.html)
    r_trav = client.get("/landing-assets/%2e%2e/index.html")
    assert r_trav.status_code == 404
    assert "PROTECTED_COCKPIT" not in r_trav.text

    # Protected routes require authentication
    r_app = client.get("/app", follow_redirects=False)
    assert r_app.status_code == 303
    assert r_app.headers["location"] == "/login?next=/app"

    r_dash = client.get("/dashboard", follow_redirects=False)
    assert r_dash.status_code == 303
    assert r_dash.headers["location"] == "/login?next=/dashboard"

    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/journal").status_code == 401

    # Login page renders clean JS (valid escape sequences) and back-to-overview link
    r_login = client.get("/login?next=/app")
    assert r_login.status_code == 200
    assert "Back to Overview" in r_login.text
    assert 'href="/"' in r_login.text
    assert "getSafeNextUrl()" in r_login.text

    # Safe redirect validation prevents open redirects & login loops
    assert sanitize_next_url("/app") == "/app"
    assert sanitize_next_url("/app?view=vault") == "/app?view=vault"
    assert sanitize_next_url("/dashboard") == "/dashboard"
    assert sanitize_next_url(None) == "/app"
    assert sanitize_next_url("") == "/app"
    assert sanitize_next_url("https://evil.example/phish") == "/app"
    assert sanitize_next_url("//evil.example/phish") == "/app"
    assert sanitize_next_url("/\\evil.example") == "/app"
    assert sanitize_next_url("/login") == "/app"
    assert sanitize_next_url("/login?next=/app") == "/app"
    assert sanitize_next_url("/api/auth/logout") == "/app"
    assert sanitize_next_url("/app\r\nSet-Cookie: evil=1") == "/app"

    # Also allowed publicly under CRUX_PUBLIC_READONLY=1
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    monkeypatch.delenv("CRUX_AUTH_ENABLED", raising=False)
    assert client.get("/api/public/showcase").status_code == 200
    assert client.post("/api/actions/scan").status_code == 403
    assert client.get("/api/journal").status_code == 403


def test_public_showcase_coalesces_concurrent_cache_fills_and_recovers_on_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Concurrent cold /api/public/showcase requests coalesce into a single build and release the lock cleanly on error."""
    import concurrent.futures
    import threading
    import time

    import crux.dashboard.app as dash_app

    build_calls = 0
    calls_lock = threading.Lock()
    entered_build = threading.Event()
    fail_once = {"should_fail": True}
    real_builder = dash_app._build_public_showcase_payload

    def _counting_builder(*, vault_dir: Path, ledger_path: Path):
        nonlocal build_calls
        with calls_lock:
            build_calls += 1
            if fail_once["should_fail"]:
                fail_once["should_fail"] = False
                raise RuntimeError("transient-build-error")
        entered_build.set()
        time.sleep(0.15)
        return real_builder(vault_dir=vault_dir, ledger_path=ledger_path)

    monkeypatch.setattr(dash_app, "_build_public_showcase_payload", _counting_builder)

    mini_vault = tmp_path / "mini-vault"
    mini_vault.mkdir()
    (mini_vault / "registry.yaml").write_text(
        """schema_version: 1
protocols:
  - slug: aave
    name: Aave
    category: lending
    tier: major_evm
    chain_id: "eip155:1"
    token_address: "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9"
    expected_decimals: 18
""",
        encoding="utf-8",
    )
    app = create_dashboard_app(
        vault_dir=mini_vault,
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "crux.db",
        shadow_db_path=tmp_path / "shadow.db",
    )

    # 1. Transient exception releases showcase_build_lock cleanly without poisoning cache
    client_err = TestClient(app, raise_server_exceptions=False)
    r_err = client_err.get("/api/public/showcase")
    assert r_err.status_code == 500
    assert build_calls == 1

    # 2. Four concurrent cold requests coalesce into exactly ONE rebuild
    barrier = threading.Barrier(4)

    def _hit_once() -> int:
        c = TestClient(app)
        barrier.wait(timeout=5.0)
        resp = c.get("/api/public/showcase")
        assert resp.json()["telemetry"]["protocol_count"] == 1
        return resp.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _i: _hit_once(), range(4)))

    assert statuses == [200, 200, 200, 200]
    assert entered_build.is_set()
    assert build_calls == 2  # 1 failed attempt + 1 coalesced successful build across all 4 concurrent callers

