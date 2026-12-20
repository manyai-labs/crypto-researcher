"""Unit & integration tests for Path A Stage 2 (PR #27 — CRUX-46 / CRUX-47):
- Exact Milionis et al. (`arXiv:2208.06046v6` + `arXiv:2305.14604v3` Corollary 5 & Theorem 9) LVR math
  validated directly against published Table 2(a)/(b) benchmarks (p. 61) in pure Decimal.
- Exact Singh et al. (`arXiv:2508.02971v1` Theorem 7) expected first-exit time & CI break-even APR
  validated directly against published Table 1 (p. 14).
- Gate D2 `lvr_lp_audit.py` receipt generation, `apyBase`-only real fee discipline (ignoring inflationary
  `apyReward`), fail-closed `UNVERIFIED` handling, and discrepancy emission.
- Portfolio & Risk OS API (`GET /api/protocols/{slug}` + `POST /api/actions/lvr-audit/{slug}`) & Compare Matrix.
- Arena cohort `C3: c3-lvr-defi-trap` single-factor `-10` pt LONG penalty ablation over frozen `C0: control-v3`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from crux.arena.runner import run_arena_scan_pass
from crux.arena.tape import build_shared_market_tape
from crux.dashboard.analytics import (
    build_comparison_matrix,
    build_investor_summary,
    build_lvr_audit_summary,
)
from crux.dashboard.app import create_dashboard_app
from crux.opportunities.universe import HyperliquidPerpMarket
from crux.registry import load_registry
from crux.schemas.receipts import EvidenceStatus
from crux.storage.bitemporal import BiTemporalStore
from crux.verifiers.lvr_lp_audit import (
    clear_lvr_pools_cache,
    compute_milionis_lvr_components,
    compute_singh_ci_range_metrics,
    estimate_annualized_vol_from_closes,
    run_lvr_lp_audit,
)


def test_milionis_corollary5_matches_published_table2_and_chain_attenuation() -> None:
    """Validate pure-Decimal Corollary 5 against Milionis et al. (arXiv:2305.14604v3) Table 2(a) & 2(b)."""
    # Table 2 uses sigma = 5% daily -> sigma_ann = 0.05 * sqrt(365)
    sigma_5d = Decimal("0.05") * Decimal("365").sqrt()

    # Table 2(a): gamma=30bp, delta=9bp across dt = 12s, 2s, 50ms -> (ARB%, GAS%) of LVR_0
    expected_table2a = [
        (Decimal("12.0"), Decimal("11.2"), Decimal("8.3"), Decimal("80.5")),
        (Decimal("2.0"), Decimal("4.8"), Decimal("10.7"), Decimal("84.5")),
        (Decimal("0.05"), Decimal("0.8"), Decimal("12.6"), Decimal("86.6")),
    ]
    for dt_sec, exp_arb_share, exp_gas_share, exp_fee_share in expected_table2a:
        res = compute_milionis_lvr_components(
            sigma_ann=sigma_5d,
            block_time_sec=dt_sec,
            fee_tier_frac=Decimal("0.0030"),
            gas_delta_frac=Decimal("0.0009"),
            concentration_mult=Decimal("1"),
        )
        arb_share = (res.arb_profit_apr_pct / res.frictionless_lvr_apr_pct) * Decimal("100")
        gas_share = (res.gas_leakage_apr_pct / res.frictionless_lvr_apr_pct) * Decimal("100")
        fee_share = (res.arb_fee_recapture_apr_pct / res.frictionless_lvr_apr_pct) * Decimal("100")
        assert abs(arb_share - exp_arb_share) < Decimal("0.25"), f"dt={dt_sec} ARB={arb_share} vs {exp_arb_share}"
        assert abs(gas_share - exp_gas_share) < Decimal("0.25"), f"dt={dt_sec} GAS={gas_share} vs {exp_gas_share}"
        assert abs(fee_share - exp_fee_share) < Decimal("0.35"), f"dt={dt_sec} FEE={fee_share} vs {exp_fee_share}"
        # Theorem 9 conservation: ARB + GAS + FEE_arb ~= LVR_0
        assert abs((arb_share + gas_share + fee_share) - Decimal("100")) < Decimal("0.5")

    # Fast L2 with low gas (Arbitrum 0.25s, delta=1bp) cuts external ARB+GAS leakage > 6x vs Ethereum (12s, delta=9bp)
    eth_lvr = compute_milionis_lvr_components(
        sigma_ann=Decimal("0.80"),
        block_time_sec=Decimal("12.0"),
        fee_tier_frac=Decimal("0.0030"),
        gas_delta_frac=Decimal("0.0009"),
    )
    arb_lvr = compute_milionis_lvr_components(
        sigma_ann=Decimal("0.80"),
        block_time_sec=Decimal("0.25"),
        fee_tier_frac=Decimal("0.0030"),
        gas_delta_frac=Decimal("0.0001"),
    )
    assert eth_lvr.adjusted_lvr_apr_pct > arb_lvr.adjusted_lvr_apr_pct * Decimal("6")
    assert eth_lvr.p_trade > arb_lvr.p_trade


def test_singh_ci_range_exit_time_and_vol_estimator() -> None:
    """Validate Singh et al. (arXiv:2508.02971v1) Theorem 7 exit time & pure-Decimal 1h realized vol estimator."""
    # Narrower band or higher vol -> strictly shorter expected first-exit time & higher break-even fee APR
    ci_low_vol = compute_singh_ci_range_metrics(
        sigma_ann=Decimal("0.60"),
        block_time_sec=Decimal("12.0"),
        fee_tier_frac=Decimal("0.0030"),
        gas_delta_frac=Decimal("0.0009"),
        band_half_width_pct=Decimal("15.0"),
    )
    ci_high_vol = compute_singh_ci_range_metrics(
        sigma_ann=Decimal("1.00"),
        block_time_sec=Decimal("12.0"),
        fee_tier_frac=Decimal("0.0030"),
        gas_delta_frac=Decimal("0.0009"),
        band_half_width_pct=Decimal("15.0"),
    )
    assert ci_high_vol.ci_expected_exit_days < ci_low_vol.ci_expected_exit_days
    assert ci_high_vol.ci_breakeven_fee_apr_pct > ci_low_vol.ci_breakeven_fee_apr_pct
    # For sigma=80%, ±15% band, expected exit time should be roughly ~11 days ((ln(1.15))^2 / 0.64 * 365 = 11.1d)
    ci_80 = compute_singh_ci_range_metrics(
        sigma_ann=Decimal("0.80"),
        block_time_sec=Decimal("12.0"),
        fee_tier_frac=Decimal("0.0030"),
        band_half_width_pct=Decimal("15.0"),
    )
    assert Decimal("9.5") <= ci_80.ci_expected_exit_days <= Decimal("12.5")

    # Critical drift limit (a = r - sigma^2 / 2 == 0 -> sigma = sqrt(2*r) = sqrt(0.08)) must not divide by zero
    ci_crit = compute_singh_ci_range_metrics(
        sigma_ann=Decimal("0.08").sqrt(),
        block_time_sec=Decimal("2.0"),
        fee_tier_frac=Decimal("0.0005"),
        band_half_width_pct=Decimal("15.0"),
        risk_free_rate=Decimal("0.04"),
    )
    assert ci_crit.ci_expected_exit_days > Decimal("50")

    # Realized 1h vol estimator on alternating +/-1% hourly moves -> sigma_1h ~= 0.01 -> sigma_ann ~= 0.936
    closes: list[Decimal] = [Decimal("100")]
    for i in range(48):
        mult = Decimal("1.01") if i % 2 == 0 else Decimal("0.99009901")
        closes.append(closes[-1] * mult)
    est = estimate_annualized_vol_from_closes(closes)
    assert est is not None
    assert Decimal("0.85") <= est <= Decimal("1.05")


def test_lvr_lp_audit_verifier_bleeding_and_emissions_masking() -> None:
    """Verify Gate-D2 receipt, apyBase-only discipline (ignores apyReward), and bleeding discrepancy."""
    reg = load_registry(Path("crux-vault"))
    uni = reg["uniswap"]

    # Pool with low real fees (apyBase=2.5%) + huge inflationary rewards (apyReward=35%) on volatile ETH-USDC
    bleeding_pools = [
        {
            "pool": "uni-v3-eth-usdc-test",
            "project": "uniswap-v3",
            "chain": "Ethereum",
            "symbol": "WETH-USDC",
            "tvlUsd": "25000000",
            "apyBase": "2.50",
            "apyReward": "35.00",
            "poolMeta": "0.05%",
            "stablecoin": False,
            "ilRisk": "yes",
            "exposure": "multi",
        },
    ]
    rcpt, discs = asyncio.run(
        run_lvr_lp_audit(
            uni,
            pools_override=bleeding_pools,
            vol_override={"ETH": Decimal("0.80")},
        )
    )
    assert rcpt is not None
    assert rcpt.status == EvidenceStatus.VERIFIED
    assert rcpt.verifier_name == "lvr_lp_audit.py"
    assert len(rcpt.raw_payload_sha256) == 64
    assert rcpt.extracted_metrics["gross_fee_apr_pct"] == "2.50"
    assert rcpt.extracted_metrics["reward_emissions_apr_pct"] == "35.00"
    assert rcpt.extracted_metrics["lvr_bleeding_flag"] == "true"
    assert rcpt.extracted_metrics["emissions_masking_lvr_flag"] == "true"
    # Total LVR on Uni v3 (2x effective conc) at 80% vol is ~16.0%, so net yield ~= 2.50 - 16.0 = -13.50%
    assert Decimal(rcpt.extracted_metrics["net_lp_yield_apr_pct"]) < Decimal("-10.0")
    assert len(discs) == 1
    assert discs[0].domain == "economics_lvr"
    assert rcpt.receipt_id in discs[0].verified_reality

    # Healthy high-fee pool -> lvr_bleeding_flag == "false", zero discrepancies
    healthy_pools = [
        {
            "pool": "uni-v3-eth-usdc-healthy",
            "project": "uniswap-v3",
            "chain": "Arbitrum",
            "symbol": "WETH-USDC",
            "tvlUsd": "50000000",
            "apyBase": "42.00",
            "apyReward": "0.00",
            "poolMeta": "0.05%",
            "stablecoin": False,
            "ilRisk": "yes",
            "exposure": "multi",
        },
    ]
    rcpt_ok, discs_ok = asyncio.run(
        run_lvr_lp_audit(
            uni,
            pools_override=healthy_pools,
            vol_override={"ETH": Decimal("0.65")},
        )
    )
    assert rcpt_ok is not None
    assert rcpt_ok.status == EvidenceStatus.VERIFIED
    assert rcpt_ok.extracted_metrics["lvr_bleeding_flag"] == "false"
    assert Decimal(rcpt_ok.extracted_metrics["net_lp_yield_apr_pct"]) > Decimal("20.0")
    assert discs_ok == []

    # Investor summary surfaces 5th `lp_lvr` check + red flag when bleeding
    inv = build_investor_summary(uni, [rcpt], discs)
    assert any(c["key"] == "lp_lvr" for c in inv["checks"])
    assert any("bleeding lvr" in rf["title"].lower() for rf in inv["red_flags"])
    lvr_sum = build_lvr_audit_summary([rcpt])
    assert lvr_sum is not None
    assert lvr_sum["lvr_bleeding_flag"] is True


def test_lvr_lp_audit_fail_closed_when_upstream_unavailable(monkeypatch: Any) -> None:
    """Gate D2 fail-closed: upstream HTTP 503 produces UNVERIFIED receipt (never fabricated yield)."""
    clear_lvr_pools_cache()
    reg = load_registry(Path("crux-vault"))
    uni = reg["uniswap"]

    class _FailResp:
        status_code = 503
        content = b"service unavailable"
        data = None

    async def _fail_get(*args: Any, **kwargs: Any) -> _FailResp:
        _ = (args, kwargs)
        return _FailResp()

    monkeypatch.setattr("crux.verifiers.lvr_lp_audit.proxy_aware_get", _fail_get)
    rcpt, discs = asyncio.run(run_lvr_lp_audit(uni, use_cache=False))
    assert rcpt is not None
    assert rcpt.status == EvidenceStatus.UNVERIFIED
    assert "503" in (rcpt.failure_reason or "")
    assert discs == []
    clear_lvr_pools_cache()


def test_arena_c3_lvr_defi_trap_ablation_and_portfolio_api(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify C3 (-10 pt LONG penalty on LVR-bleeding DeFi) diverges from frozen C0, and API serves lvr_audit."""
    # Build isolated temp vault with canonical registry + a verified LVR bleeding receipt for `uniswap`
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)
    (vault_dir / "registry.yaml").write_text(Path("crux-vault/registry.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    reg = load_registry(vault_dir)
    uni = reg["uniswap"]
    rcpt, discs = asyncio.run(
        run_lvr_lp_audit(
            uni,
            pools_override=[
                {
                    "pool": "uni-bleed",
                    "project": "uniswap-v3",
                    "chain": "Ethereum",
                    "symbol": "WETH-USDC",
                    "tvlUsd": "30000000",
                    "apyBase": "3.00",
                    "apyReward": "25.00",
                    "poolMeta": "0.05%",
                    "stablecoin": False,
                    "ilRisk": "yes",
                    "exposure": "multi",
                }
            ],
            vol_override={"ETH": Decimal("0.80")},
        )
    )
    assert rcpt is not None
    uni_rcpt_dir = vault_dir / "protocols" / "uniswap" / "receipts"
    uni_rcpt_dir.mkdir(parents=True, exist_ok=True)
    (uni_rcpt_dir / f"{rcpt.receipt_id}.json").write_text(rcpt.model_dump_json(indent=2), encoding="utf-8")
    (vault_dir / "protocols" / "uniswap" / "discrepancies.jsonl").write_text(
        "\n".join(d.model_dump_json() for d in discs) + "\n",
        encoding="utf-8",
    )

    # 1. Verify C3 vs C0 single-factor ablation on a Score 79.0 UNI LONG setup (C0 takes it; C3 penalizes -10 -> 69 < 75!)
    #    and a Score 79.0 UNI SHORT setup (C3 does NOT penalize SHORTs -> both C0 and C3 take it!)
    store = BiTemporalStore(tmp_path / "arena_c3.db")
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    markets = {
        "BTC": HyperliquidPerpMarket(
            coin="BTC",
            mark_price_usd=Decimal("90000"),
            prev_day_price_usd=Decimal("88670"),
            funding_8h_bps=Decimal("1.0"),
            open_interest_usd=Decimal("500000000"),
            day_volume_usd=Decimal("2000000000"),
            change_24h_pct=Decimal("1.5"),
            max_leverage=Decimal("50"),
        ),
        "UNI": HyperliquidPerpMarket(
            coin="UNI",
            mark_price_usd=Decimal("12.00"),
            prev_day_price_usd=Decimal("11.76"),
            funding_8h_bps=Decimal("0.8"),
            open_interest_usd=Decimal("25000000"),
            day_volume_usd=Decimal("80000000"),
            change_24h_pct=Decimal("2.0"),
            max_leverage=Decimal("20"),
        ),
        "AAVE": HyperliquidPerpMarket(
            coin="AAVE",
            mark_price_usd=Decimal("260.00"),
            prev_day_price_usd=Decimal("256.90"),
            funding_8h_bps=Decimal("0.5"),
            open_interest_usd=Decimal("40000000"),
            day_volume_usd=Decimal("120000000"),
            change_24h_pct=Decimal("1.2"),
            max_leverage=Decimal("20"),
        ),
    }
    setups = [
        {
            "setup_id": "OPP-UNI-LONG-79",
            "asset_symbol": "UNI",
            "protocol_slug": "uniswap",
            "display_name": "Uniswap",
            "direction": "LONG",
            "primary_engine": "fee_breakouts",
            "score": "79.0",  # >= 75 for C0; penalized -10 -> 69.0 (< 75) for C3!
            "horizon": "14d",
            "reference_price_usd": "12.00",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=14)).isoformat(),
            "invalidation": {"condition": "below $11.00"},
            "metrics": {"invalidation_buffer_pct": "8.0"},
        },
        {
            "setup_id": "OPP-AAVE-LONG-79",
            "asset_symbol": "AAVE",
            "protocol_slug": "aave",
            "display_name": "Aave",
            "direction": "LONG",
            "primary_engine": "fee_breakouts",
            "score": "79.0",  # Not LVR-bleeding -> BOTH C0 and C3 enter!
            "horizon": "14d",
            "reference_price_usd": "260.00",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=14)).isoformat(),
            "invalidation": {"condition": "below $240.00"},
            "metrics": {"invalidation_buffer_pct": "7.5"},
        },
        {
            "setup_id": "OPP-UNI-SHORT-79",
            "asset_symbol": "UNI",
            "protocol_slug": "uniswap",
            "display_name": "Uniswap",
            "direction": "SHORT",
            "primary_engine": "hl_whales",
            "score": "79.0",  # SHORT is NEVER penalized by C3 -> BOTH C0 and C3 enter!
            "horizon": "3d",
            "reference_price_usd": "12.00",
            "created_at_utc": t0.isoformat(),
            "resolve_at_utc": (t0 + timedelta(days=3)).isoformat(),
            "invalidation": {"condition": "above $13.00"},
            "metrics": {"invalidation_buffer_pct": "8.0"},
        },
    ]

    tape = build_shared_market_tape(
        store,
        all_hl_markets=markets,
        setups=setups,
        btc_price_usd=Decimal("90000"),
        btc_regime="CHOP_NEUTRAL",
        now=t0,
        vault_dir=vault_dir,
    )
    assert "uniswap" in tape.lvr_bleeding_slugs

    out = run_arena_scan_pass(store, tape, now=t0)
    assert out["cohorts_evaluated"] == 7
    assert out["errors"] == {}

    c0_open = {(t["asset_symbol"], t["direction"]) for t in store.list_arena_trades(cohort_id="control-v3", status="OPEN")}
    c3_open = {(t["asset_symbol"], t["direction"]) for t in store.list_arena_trades(cohort_id="c3-lvr-defi-trap", status="OPEN")}

    assert ("UNI", "LONG") in c0_open
    assert ("UNI", "LONG") not in c3_open  # Blocked by C3 -10 pt LVR trap penalty!
    assert ("AAVE", "LONG") in c0_open and ("AAVE", "LONG") in c3_open
    assert ("UNI", "SHORT") in c0_open and ("UNI", "SHORT") in c3_open

    # 2. Verify Portfolio & Risk OS API serves `lvr_audit` + Compare Matrix `net_lp_yield`
    monkeypatch.delenv("CRUX_PUBLIC_READONLY", raising=False)
    monkeypatch.delenv("CRUX_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("CRUX_AUTH_PASSWORD", raising=False)
    app = create_dashboard_app(
        vault_dir=vault_dir,
        ledger_path=tmp_path / "ledger.jsonl",
        db_path=tmp_path / "api.db",
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    r_det = client.get("/api/protocols/uniswap")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["lvr_audit"] is not None
    assert det["lvr_audit"]["lvr_bleeding_flag"] is True
    assert det["lvr_audit"]["receipt_id"] == rcpt.receipt_id
    assert det["kpis"]["net_lp_yield_apr_pct"] == rcpt.extracted_metrics["net_lp_yield_apr_pct"]

    cmp_mat = build_comparison_matrix(["uniswap", "aave"], vault_dir)
    uni_col = next(p for p in cmp_mat["protocols"] if p["slug"] == "uniswap")
    assert "net_lp_yield" in uni_col["metrics"]
    assert uni_col["metrics"]["net_lp_yield"]["receipt_id"] == rcpt.receipt_id
