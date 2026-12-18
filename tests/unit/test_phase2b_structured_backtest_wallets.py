"""Unit & security tests for Phase 2B: CRUX-34 Structured Citations, CRUX-35 Walk-Forward Backtester & CRUX-36 Wallet Sync."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crux.agents.crux_court import run_crux_court
from crux.dashboard.app import create_dashboard_app
from crux.gates.structured_citations import (
    looks_like_structured_json,
    parse_and_render_structured_bear,
    parse_and_render_structured_bench,
    parse_and_render_structured_judge,
)
from crux.ledger.store import HashChainLedger
from crux.llm import LLMResponse
from crux.opportunities.backtester import (
    ScorerWeights,
    compute_split_metrics,
    run_deterministic_walk_forward,
    score_feature_snapshot,
)
from crux.opportunities.bear_check import run_blind_bear_check
from crux.portfolio.wallet_sync import (
    compute_portfolio_risk_summary,
    fetch_evm_wallet_snapshot,
    fetch_hyperliquid_wallet_snapshot,
    validate_wallet_address,
)
from crux.proxy.clients.transport import TransportResponse
from crux.registry import load_registry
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
from crux.security.prior_masker import mask_user_query
from crux.storage.bitemporal import BiTemporalStore
from crux.storage.postgres import POSTGRES_DDL_STATEMENTS


@pytest.fixture(autouse=True)
def _isolate_phase2b_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CRUX_DATABASE_URL",
        "CRUX_AUTH_ENABLED",
        "CRUX_PUBLIC_READONLY",
        "CRUX_EXTERNAL_WORKER",
        "CRUX_AUTOSTART_WATCHDOG",
        "CRUX_ADMIN_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("crux.llm.load_local_env", lambda *_a, **_kw: None)
    monkeypatch.setattr("crux.dashboard.app.load_local_env", lambda *_a, **_kw: None)


def _make_receipt(
    *,
    slug: str = "aave",
    metrics: dict[str, str] | None = None,
    status: EvidenceStatus = EvidenceStatus.VERIFIED,
    seed: str = "seed-1",
) -> EvidenceReceipt:
    payload = json.dumps({"slug": slug, "seed": seed, "metrics": metrics or {}}, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(payload, "test_verifier.py", "block:1")
    return EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=CanonicalAsset(
            protocol_slug=slug,
            chain_id="eip155:1",
            token_address="0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9",
            decimals=18,
        ),
        verifier_name="test_verifier.py",
        script_sha256="a" * 64,
        source_id="test_source",
        block_or_bar_ts="block:1",
        freshness_ttl_sec=86400,
        status=status,
        failure_reason="rpc timeout" if status == EvidenceStatus.UNVERIFIED else None,
        extracted_metrics=metrics or {"net_deduplicated_tvl_usd": "12450000000", "hl_funding_8h_bps": "-4.89"},
        raw_payload_sha256=psha,
    )


def _sample_setup(receipt: EvidenceReceipt) -> OpportunitySetup:
    now = datetime.now(timezone.utc)
    return OpportunitySetup(
        setup_id="OPP-20261218-bear01",
        asset_symbol="TAO",
        protocol_slug=None,
        display_name="Bittensor",
        linkage_status=LinkageStatus.PERP_ONLY_UNLINKED,
        direction=SetupDirection.LONG,
        primary_engine=SignalEngine.HL_WHALES,
        engines_fired=[SignalEngine.HL_WHALES],
        score=Decimal("81.0"),
        sub_scores=OpportunitySubScores(whale_skew_pts=Decimal("52.0")),
        horizon=HorizonBucket.SQUEEZE_3D,
        reference_price_usd=Decimal("142.95"),
        btc_benchmark_price_usd=Decimal("95000.00"),
        why_now=f"Short squeeze positioning [{receipt.receipt_id}].",
        invalidation=InvalidationRule(
            condition="Closes below $132.23",
            metric="price_usd",
            threshold_value="$132.23",
            horizon_days=3,
        ),
        receipt_ids=[receipt.receipt_id],
        metrics=dict(receipt.extracted_metrics),
        created_at_utc=now,
        resolve_at_utc=now + timedelta(days=3),
    )


# ==============================================================================
# CRUX-34: Structured-Citation LLM Pipeline Tests
# ==============================================================================


def test_structured_citation_renderer_exact_decimal_and_fail_closed_guards() -> None:
    """Renderer injects exact receipt Decimals (0.000% drift) and rejects hallucinated numbers/unknown keys."""
    r_ok = _make_receipt(
        metrics={
            "hl_open_interest_usd": "13339837.45",
            "hl_funding_8h_bps": "-4.89",
            "mark_price": "1.2345",
            "net_pnl_usd": "-20.00",
            "excluded_tvl_pct": "18.4",
        }
    )
    r_unv = _make_receipt(metrics={}, status=EvidenceStatus.UNVERIFIED, seed="unv-1")
    store = {r_ok.receipt_id: r_ok, r_unv.receipt_id: r_unv}

    # 1. Valid structured bear JSON wrapped in <think> + json fence (including exact decimal $1.2345 & negative -$20.00)
    raw_ok = (
        "<think>checking funding and OI</think>\n"
        "```json\n"
        + json.dumps(
            {
                "claims": [
                    {
                        "claim": "Negative funding can remain pinned while whales distribute into bounce liquidity",
                        "citations": [
                            {"receipt_id": r_ok.receipt_id, "metric_key": "hl_funding_8h_bps", "label": "8h funding"},
                            {"receipt_id": r_ok.receipt_id, "metric_key": "hl_open_interest_usd", "label": "OI"},
                            {"receipt_id": r_ok.receipt_id, "metric_key": "mark_price", "label": "mark"},
                            {"receipt_id": r_ok.receipt_id, "metric_key": "net_pnl_usd", "label": "net pnl"},
                        ],
                    }
                ]
            }
        )
        + "\n```"
    )
    rendered, lint = parse_and_render_structured_bear(raw_ok, store)
    assert lint.passed is True
    assert rendered is not None
    assert "-4.89 bps" in rendered
    assert "$13,339,837.45" in rendered
    assert "$1.2345" in rendered
    assert "-$20.00" in rendered
    assert f"[{r_ok.receipt_id}]" in rendered

    # 2. Hallucinated raw dollar figure or literal [UNVERIFIED] inside `claim` or `label` MUST fail closed
    raw_hallucinated = json.dumps(
        {
            "claims": [
                {
                    "claim": "Whales dumped $999,999,999 overnight into thin orderbooks",
                    "citations": [{"receipt_id": r_ok.receipt_id, "metric_key": "hl_funding_8h_bps"}],
                }
            ]
        }
    )
    bad_txt, bad_lint = parse_and_render_structured_bear(raw_hallucinated, store)
    assert bad_txt is None
    assert bad_lint.passed is False

    raw_unv_bypass = json.dumps(
        {
            "claims": [
                {
                    "claim": "[UNVERIFIED] Whales dumped $999,999,999 overnight",
                    "citations": [{"receipt_id": r_unv.receipt_id, "metric_key": "any"}],
                }
            ]
        }
    )
    assert parse_and_render_structured_bear(raw_unv_bypass, store)[0] is None
    assert looks_like_structured_json("```json\n{\"claims\": []}\n```") is True

    # 3. Unknown metric key MUST fail closed
    raw_bad_key = json.dumps(
        {
            "claims": [
                {
                    "claim": "Admin control plane creates unhedged rug risk",
                    "citations": [{"receipt_id": r_ok.receipt_id, "metric_key": "nonexistent_metric"}],
                }
            ]
        }
    )
    bad_key_txt, _ = parse_and_render_structured_bear(raw_bad_key, store)
    assert bad_key_txt is None

    # 4. Mixed VERIFIED + UNVERIFIED receipt citation preserves BOTH [E-...] tags and emits [UNVERIFIED]
    raw_bench = json.dumps(
        {
            "claims": [
                {
                    "claim": "Verified TVL exclusion ratio indicates material double-counting while RPC probe timed out",
                    "citations": [
                        {"receipt_id": r_ok.receipt_id, "metric_key": "excluded_tvl_pct", "label": "excluded TVL"},
                        {"receipt_id": r_unv.receipt_id, "metric_key": "any"},
                    ],
                }
            ]
        }
    )
    bench_md, bench_lint = parse_and_render_structured_bench(
        raw_bench, heading="Red Bench (Receipt-Backed Forensic Skeptic Case)", receipt_store=store
    )
    assert bench_lint.passed is True
    assert bench_md is not None
    assert "[UNVERIFIED]" in bench_md
    assert "18.4%" in bench_md
    assert f"[{r_ok.receipt_id}]" in bench_md
    assert f"[{r_unv.receipt_id}]" in bench_md

    # 5. Judge consensus_facts MUST carry at least one VERIFIED citation, and empty cruxes emits non-bullet prose
    judge_no_cite = json.dumps({"consensus_facts": [{"claim": "Consensus without receipt proof", "citations": []}]})
    assert parse_and_render_structured_judge(judge_no_cite, receipt_store=store)[0] is None

    judge_empty_crux = json.dumps(
        {
            "consensus_facts": [
                {
                    "claim": "Verified TVL exclusion ratio is confirmed",
                    "citations": [{"receipt_id": r_ok.receipt_id, "metric_key": "excluded_tvl_pct"}],
                }
            ],
            "unresolved_cruxes": [],
            "falsifiable_watch": [],
        }
    )
    j_md, j_lint = parse_and_render_structured_judge(judge_empty_crux, receipt_store=store)
    assert j_lint.passed is True and j_md is not None
    assert "None identified beyond cited receipts." in j_md
    assert "- No unresolved" not in j_md


@pytest.mark.asyncio
async def test_blind_bear_and_crux_court_structured_json_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blind Bear and Crux Court consume structured JSON responses and pass Gate D1/D2 cleanly."""
    r = _make_receipt(
        slug="aave",
        metrics={
            "net_deduplicated_tvl_usd": "12450000000",
            "annualized_fees_usd": "410000000",
            "hl_funding_8h_bps": "-4.89",
            "hl_open_interest_usd": "13339837.45",
        },
    )
    rcpt_store = {r.receipt_id: r}
    setup = _sample_setup(r)

    async def _fake_bear_llm(**_kwargs: Any) -> LLMResponse:
        return LLMResponse(
            content=json.dumps(
                {
                    "claims": [
                        {
                            "claim": "Unlinked perp positioning faces sharp squeeze unwind risk if funding normalizes",
                            "citations": [{"receipt_id": r.receipt_id, "metric_key": "hl_funding_8h_bps", "label": "8h funding"}],
                        }
                    ]
                }
            ),
            model="deepseek-v4-1-flash-uncensored",
            prompt_tokens=120,
            completion_tokens=60,
        )

    monkeypatch.setattr("crux.opportunities.bear_check.chat_completion", _fake_bear_llm)
    bear_txt, bear_ok = await run_blind_bear_check(setup, receipt_store=rcpt_store, use_llm=True)
    assert bear_ok is True
    assert "-4.89 bps" in bear_txt
    assert f"[{r.receipt_id}]" in bear_txt

    # Now verify full Crux Court with structured JSON from Blue, Red, and Cross-Model Judge
    async def _fake_court_llm(*, system_prompt: str, model: str, **_kwargs: Any) -> LLMResponse:
        if "BLIND BLUE BENCH" in system_prompt:
            payload = {
                "claims": [
                    {
                        "claim": "Core lending liquidity remains deep across audited markets",
                        "citations": [{"receipt_id": r.receipt_id, "metric_key": "net_deduplicated_tvl_usd", "label": "net TVL"}],
                    }
                ]
            }
        elif "BLIND RED BENCH" in system_prompt:
            payload = {
                "claims": [
                    {
                        "claim": "Fee generation remains cyclical and vulnerable to borrow rate compression",
                        "citations": [{"receipt_id": r.receipt_id, "metric_key": "annualized_fees_usd", "label": "annualized fees"}],
                    }
                ]
            }
        else:
            payload = {
                "consensus_facts": [
                    {
                        "claim": "Protocol maintains substantial deduplicated liquidity and verified fee generation",
                        "citations": [
                            {"receipt_id": r.receipt_id, "metric_key": "net_deduplicated_tvl_usd", "label": "net TVL"},
                            {"receipt_id": r.receipt_id, "metric_key": "annualized_fees_usd", "label": "annualized fees"},
                        ],
                    }
                ],
                "unresolved_cruxes": [
                    {
                        "claim": "Whether organic borrow demand sustains fee levels through a multi-month risk-off drawdown",
                        "citations": [],
                    }
                ],
                "falsifiable_watch": [
                    {
                        "claim": "Track whether net deduplicated TVL holds above verified baseline over the next month",
                        "citations": [{"receipt_id": r.receipt_id, "metric_key": "net_deduplicated_tvl_usd", "label": "baseline TVL"}],
                    }
                ],
            }
        return LLMResponse(content=json.dumps(payload), model=model, prompt_tokens=200, completion_tokens=90)

    monkeypatch.setattr("crux.agents.crux_court.chat_completion", _fake_court_llm)
    reg = load_registry(Path("crux-vault"))
    entry = reg["aave"]
    masked = mask_user_query(protocol_slug="aave", canonical_asset=entry.to_canonical_asset())

    court_res = await run_crux_court(
        entry=entry,
        masked=masked,
        receipts=[r],
        discrepancies=[],
        bench_model="deepseek-v4-1-flash-uncensored",
        judge_model="glm-5-3-flash-uncensored",
    )
    assert court_res.blue.passed_gate_d1 is True
    assert court_res.red.passed_gate_d1 is True
    assert court_res.passed_gate_d2 is True
    assert "$12,450,000,000.00" in court_res.verdict_markdown
    assert len(court_res.unresolved_cruxes) == 1

    # Also validate judge renderer directly drops malformed JSON cleanly
    bad_judge, bad_j_lint = parse_and_render_structured_judge("{not-json", receipt_store=rcpt_store)
    assert bad_judge is None
    assert bad_j_lint.passed is False


# ==============================================================================
# CRUX-35: Deterministic Walk-Forward Backtester Tests (Gate V5.1)
# ==============================================================================


def test_deterministic_walk_forward_backtester_chronological_split_and_api(tmp_path: Path) -> None:
    """Walk-forward backtester enforces chronological split, cooldown dedupe, Decimal metrics & Gate V5.1."""
    base_dt = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    snapshots: list[dict[str, Any]] = []
    candles_btc: list[dict[str, Any]] = []

    # Build 40 days of hourly BTC candles with deterministic alternating uptrend / downtrend legs
    px = Decimal("100.00")
    for hour in range(40 * 24):
        ts = base_dt + timedelta(hours=hour)
        day = hour // 24
        # Days 0..39: positive trend on even 3-day windows, negative on odd 3-day windows
        step = Decimal("0.35") if (day // 3) % 2 == 0 else Decimal("-0.25")
        nxt = max(Decimal("10.00"), px + step)
        hi = max(px, nxt) + Decimal("0.20")
        lo = min(px, nxt) - Decimal("0.20")
        candles_btc.append(
            {
                "t": int(ts.timestamp() * 1000),
                "T": int((ts + timedelta(hours=1)).timestamp() * 1000),
                "o": str(px),
                "h": str(hi),
                "l": str(lo),
                "c": str(nxt),
            }
        )
        px = nxt

    # Emit 12 chronological feature snapshots (plus 1 duplicate within 2h that MUST be cooldown-deduped)
    for i in range(12):
        snap_dt = base_dt + timedelta(days=i * 3)
        bar = candles_btc[i * 72]
        entry_px = Decimal(bar["o"])
        is_up_window = (i % 2 == 0)
        regime = "UPTREND_RISK_ON" if is_up_window else "DOWNTREND_RISK_OFF"
        snapshots.append(
            {
                "snapshot_id": f"FEAT-{i:03d}",
                "captured_at_utc": snap_dt.isoformat(),
                "asset_symbol": "BTC",
                "protocol_slug": None,
                "direction": "LONG SETUP",
                "primary_engine": "hl_whales",
                "score": "82.0" if is_up_window else "72.0",
                "btc_regime": regime,
                "reference_price_usd": str(entry_px),
                "features": {
                    "sub_scores": {
                        "whale_skew_pts": "60.0" if is_up_window else "58.0",
                        "cex_flow_confirm_pts": "8.0" if is_up_window else "0.0",
                        "linkage_bonus_pts": "14.0",
                    },
                    "metrics": {
                        "hl_funding_8h_bps": "-3.5" if is_up_window else "4.5",
                    },
                    "traps_count": 0,
                },
            }
        )
    # Duplicate 2 hours after snapshot 0 -> must be filtered by 24h cooldown
    snapshots.append(
        {
            **snapshots[0],
            "snapshot_id": "FEAT-DUP-000",
            "captured_at_utc": (base_dt + timedelta(hours=2)).isoformat(),
        }
    )

    # Neutral ScorerWeights() MUST reproduce exact stored live score with 0.0 drift
    assert score_feature_snapshot(snapshots[0], ScorerWeights()) == Decimal("82.0")
    assert score_feature_snapshot(snapshots[1], ScorerWeights()) == Decimal("72.0")

    report = run_deterministic_walk_forward(
        snapshots=snapshots,
        candles_by_symbol={"BTC": candles_btc},
        baseline_weights=ScorerWeights(min_score_threshold=Decimal("70.0")),
        train_ratio=Decimal("0.60"),
        horizon_hours=72,
        cooldown_hours=24,
    )
    assert report.gate_v5_1_zero_llm_replay is True
    assert report.data_source == "feature_snapshots_candles"
    assert report.evaluable_trades == 12  # 13th duplicate deduped cleanly
    assert report.train_baseline_metrics.n_trades == 7
    assert report.oos_baseline_metrics.n_trades == 5
    assert len(report.feature_ics) >= 2
    assert report.oos_calibrated_metrics.n_trades >= 1
    assert compute_split_metrics([]).n_trades == 0

    # Incomplete candle window (only 2h of bars for 72h horizon) MUST NOT grade as HORIZON_EXPIRED
    incomplete = run_deterministic_walk_forward(
        snapshots=[snapshots[0]],
        candles_by_symbol={"BTC": candles_btc[:2]},
        horizon_hours=72,
    )
    assert incomplete.evaluable_trades == 0

    # Verify API endpoints GET /api/backtest and POST /api/backtest/run using ledger fallback (8 rows -> >=4 purged train)
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    ledger = HashChainLedger(ledger_path)
    r = _make_receipt()
    for idx in range(8):
        created_dt = base_dt + timedelta(days=idx * 4)
        s = _sample_setup(r).model_copy(
            update={
                "setup_id": f"OPP-BT-{idx:02d}",
                "created_at_utc": created_dt,
                "resolve_at_utc": created_dt + timedelta(days=3),
                "score": Decimal("78.0") if idx % 2 == 0 else Decimal("71.0"),
            }
        )
        ledger.commit_opportunity_setup(s)
        ledger.commit_opportunity_resolution(
            setup_id=s.setup_id,
            primary_engine="hl_whales",
            asset_symbol="TAO",
            direction="LONG",
            horizon="3d",
            entry_price_usd="100",
            exit_price_usd="108" if idx % 2 == 0 else "95",
            btc_entry_price_usd="95000",
            btc_exit_price_usd="96000",
            raw_return_pct="8.00" if idx % 2 == 0 else "-5.00",
            excess_vs_btc_pct="7.00" if idx % 2 == 0 else "-6.00",
            outcome=1 if idx % 2 == 0 else 0,
            evidence_receipt_id=r.receipt_id,
            exec_return_pct="6.50" if idx % 2 == 0 else "-5.12",
            exec_outcome=1 if idx % 2 == 0 else 0,
            exit_reason="TP1_THEN_HORIZON" if idx % 2 == 0 else "STOP_HIT",
        )

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)
    r_status = client.get("/api/backtest")
    assert r_status.status_code == 200
    assert r_status.json()["resolved_ledger_count"] == 8
    assert r_status.json()["ready_for_calibration"] is True

    r_run = client.post("/api/backtest/run", json={"fetch_candles": False, "train_ratio": 0.6})
    assert r_run.status_code == 200
    body = r_run.json()["report"]
    assert body["data_source"] == "ledger_resolutions"
    assert body["applied_horizon_mode"] == "ledger_recorded_horizon"
    assert body["evaluable_trades"] == 8
    assert body["gate_v5_1_zero_llm_replay"] is True

    # Persisted report should now be served by GET /api/backtest
    r_after = client.get("/api/backtest")
    assert r_after.json()["latest_report"]["run_id"] == body["run_id"]


# ==============================================================================
# CRUX-36: Read-Only Multi-Chain Wallet Sync & Portfolio Risk OS Tests
# ==============================================================================


def test_wallet_address_validation_strictly_read_only() -> None:
    """Address validator checksums valid public keys and refuses private keys/mnemonics fail-closed."""
    evm = validate_wallet_address("evm", "0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9")
    assert evm == "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9"

    sol = validate_wallet_address("solana", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN")
    assert sol == "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"

    # Private key (64 hex chars) MUST be refused
    with pytest.raises(ValueError, match="read-only"):
        validate_wallet_address("evm", "0x" + "ab" * 32)
    # Seed phrase MUST be refused
    with pytest.raises(ValueError, match="read-only"):
        validate_wallet_address("solana", "abandon abandon abandon abandon abandon abandon")
    # Invalid EVM length MUST be refused
    with pytest.raises(ValueError, match="Invalid hyperliquid"):
        validate_wallet_address("hyperliquid", "0x12345")
    # Invalid Solana Base58 length (33 '1's = 33 zero bytes != 32-byte Ed25519 key) MUST be refused
    with pytest.raises(ValueError, match="32 decoded bytes"):
        validate_wallet_address("solana", "1" * 33)


@pytest.mark.asyncio
async def test_wallet_sync_risk_os_contagion_liquidation_and_readonly_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wallet sync parses HL clearinghouseState, flags <15% liquidation proximity + contagion blast radius, and obeys CRUX_PUBLIC_READONLY."""
    async def _fake_hl_post(_url: str, *, json_body: dict[str, Any], **_kw: Any) -> TransportResponse:
        assert json_body["type"] == "clearinghouseState"
        payload = {
            "marginSummary": {
                "accountValue": "25000.00",
                "totalNtlPos": "40000.00",
                "totalMarginUsed": "8000.00",
            },
            "withdrawable": "17000.00",
            "assetPositions": [
                {
                    "position": {
                        "coin": "AAVE",
                        "szi": "100",
                        "entryPx": "250.00",
                        "positionValue": "30000.00",
                        "unrealizedPnl": "5000.00",
                        "liquidationPx": "282.00",  # 6.00% away from $300 mark -> CRITICAL!
                        "leverage": {"type": "cross", "value": 5},
                    }
                },
                {
                    "position": {
                        "coin": "ETH",
                        "szi": "-3.0",
                        "entryPx": "3500.00",
                        "positionValue": "10000.00",
                        "unrealizedPnl": "500.00",
                        "liquidationPx": "4200.00",
                        "leverage": {"type": "cross", "value": 3},
                    }
                },
            ],
        }
        raw = json.dumps(payload).encode("utf-8")
        return TransportResponse(
            status_code=200,
            content=raw,
            text=raw.decode("utf-8"),
            data=payload,
            source_host="api.hyperliquid.xyz",
        )

    monkeypatch.setattr("crux.portfolio.wallet_sync.proxy_aware_post", _fake_hl_post)
    async def _fake_marks(*, use_cache: bool = True) -> dict[str, Decimal]:
        _ = use_cache
        return {"AAVE": Decimal("300.00"), "ETH": Decimal("3333.33")}

    monkeypatch.setattr("crux.portfolio.wallet_sync.fetch_live_hl_mark_prices", _fake_marks)

    snap = await fetch_hyperliquid_wallet_snapshot(
        "0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9",
        mark_prices={"AAVE": Decimal("300.00"), "ETH": Decimal("3333.33")},
    )
    assert snap["equity_usd"] == "25000.00"
    assert len(snap["positions"]) == 2
    aave_pos = next(p for p in snap["positions"] if p["symbol"] == "AAVE")
    assert aave_pos["liquidation_distance_pct"] == "6.00"

    # Verify Postgres DDL includes wallet_links table for parity
    assert "CREATE TABLE IF NOT EXISTS wallet_links" in "\n".join(POSTGRES_DDL_STATEMENTS)

    # Full API CRUD + sync + Portfolio Risk OS computation
    db_path = tmp_path / "crux.db"
    ledger_path = tmp_path / "ledger.jsonl"
    store = BiTemporalStore(db_path)
    store.upsert_live_mark_prices({"AAVE": Decimal("300.00"), "ETH": Decimal("3333.33")})

    app = create_dashboard_app(
        vault_dir=Path("crux-vault"),
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=tmp_path / "shadow.db",
    )
    client = TestClient(app)

    # Reject private key via API -> HTTP 400
    r_bad = client.post(
        "/api/wallets",
        json={"label": "Oops", "chain_type": "hyperliquid", "address": "0x" + "11" * 32},
    )
    assert r_bad.status_code == 400

    # Add & sync valid Hyperliquid wallet
    r_add = client.post(
        "/api/wallets",
        json={
            "label": "Main HL",
            "chain_type": "hyperliquid",
            "address": "0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9",
            "sync_now": True,
        },
    )
    assert r_add.status_code == 200
    data = r_add.json()
    wid = data["wallet"]["wallet_id"]
    risk = data["risk_summary"]
    assert risk["total_equity_usd"] == "25000.00"
    assert risk["long_exposure_usd"] == "30000.00"
    assert risk["short_exposure_usd"] == "10000.00"
    assert risk["net_exposure_usd"] == "20000.00"
    assert risk["net_beta_pct"] == "80.00"
    assert len(risk["liquidation_alerts"]) == 1
    assert risk["liquidation_alerts"][0]["severity"] == "critical"
    assert risk["liquidation_alerts"][0]["symbol"] == "AAVE"
    # Contagion blast radius picks up Aave's upstream dependencies (e.g. usdc-ethereum / chainlink / lido)
    assert len(risk["contagion_blast_radius"]) >= 1

    # Verify unlock overlap detection when an active setup carries unlock_days_away <= 30
    risk_unlock = compute_portfolio_risk_summary(
        wallets=data["wallets"],
        vault_dir=Path("crux-vault"),
        active_setups=[
            {
                "asset_symbol": "AAVE",
                "unlock_days_away": 9,
                "unlock_pct_supply": "1.20",
                "unlock_warning": "Upcoming unlock in 9d",
            }
        ],
    )
    assert len(risk_unlock["unlock_overlaps"]) == 1
    assert risk_unlock["unlock_overlaps"][0]["symbol"] == "AAVE"

    # Empty mark_prices refuses to overwrite EVM valuation with $0
    with pytest.raises(RuntimeError, match="mark prices unavailable"):
        await fetch_evm_wallet_snapshot(
            "0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9",
            registry=load_registry(Path("crux-vault")),
            mark_prices={},
        )

    # Invalid/blank wallet_id targets on POST /api/wallets/sync return 400 / 404 fail-closed
    assert client.post("/api/wallets/sync?wallet_id=").status_code == 400
    assert client.post("/api/wallets/sync?wallet_id=WLT-doesnotexist").status_code == 404

    # Under CRUX_PUBLIC_READONLY=1, unauthenticated GET /api/wallets and /api/backtest MUST be blocked with 403
    monkeypatch.setenv("CRUX_PUBLIC_READONLY", "1")
    assert client.get("/api/wallets").status_code == 403
    assert client.get("/api/backtest").status_code == 403
    monkeypatch.delenv("CRUX_PUBLIC_READONLY", raising=False)

    # Stale update_wallet_snapshot bound to an old created_at_utc MUST NOT overwrite a replaced wallet
    with pytest.raises(KeyError):
        store.update_wallet_snapshot(wid, {"equity_usd": "0.00"}, expected_created_at_utc="1999-01-01T00:00:00+00:00")

    # Delete wallet cleanly
    r_del = client.delete(f"/api/wallets/{wid}")
    assert r_del.status_code == 200
    assert r_del.json()["wallets"] == []
