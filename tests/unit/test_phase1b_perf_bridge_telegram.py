"""Unit tests for Phase 1B (CRUX-28, CRUX-29, CRUX-30): Perf Fixes, Dynamic Auto-Bridge & Telegram Co-Pilot."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crux.daemon.notifier import build_opportunity_inline_keyboard
from crux.daemon.telegram_bot import handle_telegram_update
from crux.dashboard.app import create_dashboard_app
from crux.ledger.store import HashChainLedger, LedgerTamperError
from crux.opportunities.universe import (
    make_canonical_asset_for_signal,
    parse_defillama_protocol_catalog,
)
from crux.opportunities.unlocks import resolve_emissions_slug_candidates
from crux.schemas.claims import BiTemporalClaim
from crux.schemas.identity import CanonicalAsset
from crux.schemas.opportunity import (
    HorizonBucket,
    InvalidationRule,
    LinkageStatus,
    OpportunitySetup,
    OpportunitySubScores,
    SetupDirection,
    SignalEngine,
)
from crux.schemas.receipts import EvidenceReceipt, EvidenceStatus
from crux.storage.bitemporal import BiTemporalStore


def test_ledger_o1_cache_hit_and_external_tamper_invalidation(tmp_path: Path) -> None:
    """CRUX-28: Cached ledger reads skip re-parsing when unchanged, yet catch external byte tampering immediately."""
    lp = tmp_path / "ledger.jsonl"
    ledger = HashChainLedger(lp)
    ledger.commit_opportunity_resolution(
        setup_id="OPP-CACHE-001",
        primary_engine="hl_whales",
        asset_symbol="TAO",
        direction="LONG SETUP",
        horizon="3d",
        entry_price_usd="100",
        exit_price_usd="112",
        btc_entry_price_usd="100000",
        btc_exit_price_usd="101000",
        raw_return_pct="12.00",
        excess_vs_btc_pct="11.00",
        outcome=1,
        evidence_receipt_id="E-111111111111",
    )
    assert ledger.verify_chain(full=False) == 1
    commits, resolutions = ledger.list_opportunity_commits_and_resolutions()
    assert len(commits) == 0 and len(resolutions) == 1

    # Tamper same-length digit in place ("12.00" -> "92.00") -> mtime changes -> MUST raise LedgerTamperError!
    raw = lp.read_text(encoding="utf-8")
    assert '"12.00"' in raw
    lp.write_text(raw.replace('"12.00"', '"92.00"', 1), encoding="utf-8")
    with pytest.raises(LedgerTamperError):
        ledger.list_opportunity_commits_and_resolutions()


def test_runtime_retention_pruning_preserves_referenced_receipts(tmp_path: Path) -> None:
    """CRUX-28: 30-day pruning removes unreferenced old receipts/events while protecting open-setup & claim receipts."""
    store = BiTemporalStore(tmp_path / "crux.db")
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    old_ts = now - timedelta(days=45)
    asset = CanonicalAsset(protocol_slug="aave", chain_id="eip155:1", token_address="0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9")

    def _rcpt(rid: str, ts: datetime) -> EvidenceReceipt:
        return EvidenceReceipt(
            receipt_id=rid,
            canonical_asset=asset,
            verifier_name="test.py",
            script_sha256="0" * 64,
            source_id="test",
            block_or_bar_ts=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            observed_at_utc=ts,
            status=EvidenceStatus.VERIFIED,
            raw_payload_sha256="a" * 64,
            extracted_metrics={"x": "1"},
        )

    store.upsert_receipt(_rcpt("E-111111111111", old_ts))  # old & unreferenced -> PRUNE
    store.upsert_receipt(_rcpt("E-222222222222", old_ts))  # old BUT referenced by active claim -> KEEP
    store.upsert_receipt(_rcpt("E-333333333333", now))  # fresh -> KEEP
    store.record_claim(
        BiTemporalClaim(
            claim_id="CLM-1",
            protocol_slug="aave",
            claim_key="tvl",
            claim_value="100",
            receipt_ids=["E-222222222222"],
            valid_from_utc=old_ts,
            ingested_at_utc=old_ts,
        )
    )
    store.log_event(
        event_id="EV-OLD",
        protocol_slug="aave",
        domain="economics_tvl",
        severity="MEDIUM",
        materiality_z=1.0,
        disposition="FILTERED_ZERO_LLM",
        suppression_reason="low_z",
        receipt_id="E-111111111111",
        observed_at_utc=old_ts,
        payload={},
    )
    pruned = store.prune_old_runtime_rows(retention_days=30, now=now)
    assert pruned["evidence_receipts_pruned"] == 1
    assert pruned["event_log_pruned"] == 1
    assert store.get_receipt_by_id("E-111111111111") is None
    assert store.get_receipt_by_id("E-222222222222") is not None
    assert store.get_receipt_by_id("E-333333333333") is not None


def test_dynamic_protocol_catalog_fail_closed_bridging() -> None:
    """CRUX-29: Auto-bridge unifies parent versions, rejects ALL multi-protocol ticker collisions, and skips malformed rows."""
    catalog = parse_defillama_protocol_catalog(
        [
            {"symbol": "TAO", "slug": "bittensor", "name": "Bittensor", "category": "AI", "tvl": 450_000_000, "chains": ["Bittensor"], "gecko_id": "bittensor"},
            # Sibling versions sharing exact same parentProtocol -> unified with both parent + child slug candidates (#14)
            {"symbol": "MKRX", "slug": "mkrx-v2", "parentProtocol": "parent#mkrx", "name": "MKRX v2", "category": "Lending", "tvl": 80_000_000, "chains": ["Ethereum"]},
            {"symbol": "MKRX", "slug": "mkrx-v3", "parentProtocol": "parent#mkrx", "name": "MKRX v3", "category": "Lending", "tvl": 120_000_000, "chains": ["Arbitrum"]},
            # Distinct protocols sharing ticker SUI -> MUST fail closed regardless of TVL ratio (#19)!
            {"symbol": "SUI", "slug": "sui-protocol", "name": "Sui Main", "category": "DeFi", "tvl": 120_000_000, "chains": ["Sui"]},
            {"symbol": "SUI", "slug": "sui-copycat", "name": "Sui Copy", "category": "DeFi", "tvl": 2_000_000, "chains": ["BSC"]},
            # Malformed row (chains is string, non-numeric tvl) -> skipped safely without aborting catalog (#21)
            {"symbol": "BADROW", "slug": "bad-row", "name": "Bad", "tvl": "not-a-num", "chains": "Ethereum", "gecko_id": "bad"},
            # Genuine ambiguous collision -> MUST fail closed!
            {"symbol": "COLLIDE", "slug": "collide-a", "name": "Collide A", "category": "Dexs", "tvl": 25_000_000, "chains": ["Ethereum"]},
            {"symbol": "COLLIDE", "slug": "collide-b", "name": "Collide B", "category": "Dexs", "tvl": 20_000_000, "chains": ["Solana"]},
        ]
    )
    tao = catalog.match_symbol("TAO")
    assert tao is not None and tao.defillama_slug == "bittensor"
    mkrx = catalog.match_symbol("MKRX")
    assert mkrx is not None and mkrx.defillama_slug == "mkrx"
    assert mkrx.slug_candidates == ("mkrx", "mkrx-v2", "mkrx-v3")
    assert catalog.match_symbol("SUI") is None and "SUI" in catalog.ambiguous_symbols
    assert catalog.match_symbol("COLLIDE") is None and "COLLIDE" in catalog.ambiguous_symbols
    assert catalog.match_symbol("BTC") is None  # base symbols excluded

    cands = resolve_emissions_slug_candidates(asset_symbol="MKRX", dynamic_slugs=mkrx.slug_candidates)
    assert cands == ["mkrx", "mkrx-v2", "mkrx-v3"]


def test_ledger_cache_deepcopy_same_mtime_digest_and_exec_outcome_validation(tmp_path: Path) -> None:
    """CRUX-28 / CodeRabbit #16, #23, #25, #27: Digest verification defeats same-mtime tamper & callers cannot mutate cache."""
    import os

    lp = tmp_path / "ledger.jsonl"
    ledger = HashChainLedger(lp)
    with pytest.raises(ValueError):
        ledger.commit_opportunity_resolution(
            setup_id="OPP-BAD-BOOL",
            primary_engine="hl_whales",
            asset_symbol="TAO",
            direction="LONG SETUP",
            horizon="3d",
            entry_price_usd="100",
            exit_price_usd="110",
            btc_entry_price_usd="100000",
            btc_exit_price_usd="100000",
            raw_return_pct="10.00",
            excess_vs_btc_pct="10.00",
            outcome=1,
            evidence_receipt_id="E-111111111111",
            exec_outcome=True,  # bool MUST be rejected!
        )

    ledger.commit_opportunity_resolution(
        setup_id="OPP-ISO-001",
        primary_engine="hl_whales",
        asset_symbol="TAO",
        direction="LONG SETUP",
        horizon="3d",
        entry_price_usd="100",
        exit_price_usd="112",
        btc_entry_price_usd="100000",
        btc_exit_price_usd="101000",
        raw_return_pct="12.00",
        excess_vs_btc_pct="11.00",
        outcome=1,
        evidence_receipt_id="E-111111111111",
        exec_return_pct="11.50",
        exec_outcome=1,
    )
    # Caller mutating returned list/dict must NOT corrupt internal cache (#25)
    _, res1 = ledger.list_opportunity_commits_and_resolutions()
    res1[0]["raw_return_pct"] = "999.99"
    _, res2 = ledger.list_opportunity_commits_and_resolutions()
    assert res2[0]["raw_return_pct"] == "12.00"
    assert ledger.verify_chain(full=False) == 1

    # Same-length tamper with restored atime/mtime MUST STILL raise LedgerTamperError via SHA-256 content check (#23)
    st_before = lp.stat()
    raw = lp.read_text(encoding="utf-8")
    lp.write_text(raw.replace('"12.00"', '"92.00"', 1), encoding="utf-8")
    os.utime(lp, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    with pytest.raises(LedgerTamperError):
        ledger.verify_chain(full=False)


@pytest.mark.asyncio
async def test_telegram_copilot_callbacks_commands_and_webhook_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRUX-30: Verify inline keyboard buttons, fail-closed chat_id & webhook secret checks, Paper/Bear/Snooze/PnL."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999000111")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "super-secret-hook-token")
    monkeypatch.setenv("CRUX_TELEGRAM_WEBHOOK_DRY_RUN", "1")
    monkeypatch.setenv("CRUX_AUTH_ENABLED", "1")
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")

    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    now = datetime.now(timezone.utc)

    setup = OpportunitySetup(
        setup_id="OPP-TG-CO-001",
        asset_symbol="TAO",
        protocol_slug=None,
        display_name="TAO Perp",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("84.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("54")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("150.00"),
        btc_benchmark_price_usd=Decimal("95000.00"),
        why_now="Directional whales net long [E-0123456789ab].",
        invalidation=InvalidationRule(condition="Closes below $138 (8% stop)", metric="price", threshold_value="< $138", horizon_days=3),
        bear_risk="Intraday whale flip risk [E-0123456789ab].",
        bear_gate_d2_passed=True,
        receipt_ids=["E-0123456789ab"],
        venue_links={"hyperliquid": "https://app.hyperliquid.xyz/trade/TAO"},
        created_at_utc=now,
        resolve_at_utc=now + timedelta(days=3),
    )
    store.upsert_opportunity_setup(setup)

    kb = build_opportunity_inline_keyboard(setup)
    btns = kb["inline_keyboard"][0]
    assert [b["callback_data"] for b in btns] == ["cb:paper:OPP-TG-CO-001", "cb:bear:OPP-TG-CO-001", "cb:snooze:TAO"]

    # Unauthorized chat_id rejected fail-closed
    unauth = await handle_telegram_update(
        {"callback_query": {"id": "1", "data": "cb:paper:OPP-TG-CO-001", "message": {"chat": {"id": 12345}}}},
        store=store,
        dry_run=True,
    )
    assert unauth["status"] == "forbidden"

    # Authorized Bear Deep-Dive MUST fail closed under Gate D2 when backing receipt E-0123456789ab is missing (#02)
    bear_blocked = await handle_telegram_update(
        {"callback_query": {"id": "2a", "data": "cb:bear:OPP-TG-CO-001", "message": {"chat": {"id": 999000111}}}},
        store=store,
        dry_run=True,
        now=now,
    )
    assert bear_blocked["status"] == "blocked_gate_d2"

    # Once backing receipt is persisted, Bear Deep-Dive passes Universal Gate D2 cleanly!
    store.upsert_receipt(
        EvidenceReceipt(
            receipt_id="E-0123456789ab",
            canonical_asset=make_canonical_asset_for_signal(entry=None, fallback_slug="tao", chain_id="perp:hyperliquid"),
            verifier_name="hl_whales.py",
            script_sha256="0" * 64,
            source_id="hyperliquid_whales:TAO",
            block_or_bar_ts=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            observed_at_utc=now,
            status=EvidenceStatus.VERIFIED,
            raw_payload_sha256="a" * 64,
            extracted_metrics={"reference_price_usd": "150.00", "invalidation_stop_price_usd": "138"},
        )
    )
    bear_res = await handle_telegram_update(
        {"callback_query": {"id": "2", "data": "cb:bear:OPP-TG-CO-001", "message": {"chat": {"id": 999000111}}}},
        store=store,
        dry_run=True,
        now=now,
    )
    assert bear_res["status"] == "ok" and "Intraday whale flip risk" in bear_res["reply"]

    # Snooze activates 24h suppression WITHOUT burning the 3/day opportunity alert allowance (#03)!
    snz_res = await handle_telegram_update(
        {"callback_query": {"id": "3", "data": "cb:snooze:TAO", "message": {"chat": {"id": 999000111}}}},
        store=store,
        dry_run=True,
        now=now,
    )
    assert snz_res["status"] == "ok"
    assert store.has_recent_token_opportunity_alert("TAO", hours=24, now=now) is True
    assert store.count_opportunity_alerts_today(day_utc=now.strftime("%Y-%m-%d")) == 0

    # /pnl command passes Gate D2 with backing EvidenceReceipt tag
    pnl_res = await handle_telegram_update(
        {"message": {"chat": {"id": 999000111}, "text": "/pnl"}},
        store=store,
        dry_run=True,
        now=now,
    )
    assert pnl_res["status"] == "ok" and "[E-" in pnl_res["reply"]

    # Webhook route: rejects missing/wrong secret with 403, accepts valid secret even under AUTH_ENABLED + PUBLIC_READONLY!
    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)
    r_bad = client.post("/api/telegram/webhook", json={"message": {"chat": {"id": 999000111}, "text": "/top"}})
    assert r_bad.status_code == 403
    r_ok = client.post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "super-secret-hook-token"},
        json={"message": {"chat": {"id": 999000111}, "text": "/top"}},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "ok"
    assert "TAO" in r_ok.json()["reply"]
