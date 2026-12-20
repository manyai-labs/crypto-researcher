"""Crux v2 CLI — On-demand forensic audits, Gate D2 validation, and calibration scoreboard."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .agents.crux_court import run_crux_court
from .agents.forensic_auditor import synthesize_forensic_analysis
from .daemon.filter_pipeline import MaterialityFilterPipeline
from .daemon.watchers import execute_watch_sweep_with_actions
from .gates.citation_linter import lint_markdown_output
from .ledger.forecast_builder import build_forecast_contract
from .ledger.resolver import resolve_open_predictions
from .ledger.scoring import ResolvedForecast, compute_calibration_report
from .ledger.store import HashChainLedger
from .llm import load_local_env
from .proxy.clients.narrative import collect_quarantined_narratives
from .proxy.clients.tradoor_sidecar import TradoorBoundaryError, fetch_tradoor_sidecar_snapshot
from .ratchet.baselines import (
    fetch_deribit_implied_prob,
    fetch_kalshi_baseline,
    fetch_polymarket_baseline,
)
from .ratchet.contagion_graph import ContagionGraph
from .ratchet.shadow_runner import ShadowRatchetStore, draft_meta_postmortem_pr
from .ratchet.simulator import run_mechanism_stress_simulation
from .ratchet.stats_gate import evaluate_candidate_promotion
from .registry import ProtocolEntry, load_registry
from .schemas.discrepancy import DiscrepancyRecord
from .schemas.identity import build_tradoor_deep_link
from .schemas.receipts import EvidenceReceipt, EvidenceStatus
from .security.mcp_pin import (
    MCPPinError,
    inspect_mcp_lock_status,
    pin_mcp_server,
    probe_streamable_http_mcp_tools,
)
from .security.prior_masker import mask_user_query
from .security.quarantine import QuarantinedNarrative
from .storage.bitemporal import BiTemporalStore
from .verifiers.evm_proxy_admin_audit import run_evm_proxy_admin_audit
from .verifiers.exit_liquidity_audit import run_exit_liquidity_audit
from .verifiers.github_governance_audit import run_github_governance_audit
from .verifiers.lvr_lp_audit import run_lvr_lp_audit
from .verifiers.protocol_economics_audit import run_protocol_economics_audit
from .verifiers.solana_mint_authority_audit import run_solana_mint_authority_audit

app = typer.Typer(help="Crux v2 — Verifiable Autonomous Crypto Forensic Researcher.")
console = Console()


def _render_receipt_backed_dossier(
    entry: ProtocolEntry,
    receipts: list[EvidenceReceipt],
    discrepancies: list[DiscrepancyRecord],
    llm_section: str | None = None,
    llm_model: str | None = None,
) -> str:
    """Render a deterministic, Gate-D2-compliant forensic dossier with Tradoor chart deep-link."""
    asset = entry.to_canonical_asset()
    tradoor_url = build_tradoor_deep_link(entry.tradoor_market)
    lines: list[str] = [
        f"# Crux Forensic Dossier: {entry.name} (`{entry.slug}`)",
        "",
        f"- **Canonical Asset:** `{asset.chain_id}` / `{asset.token_address}`",
        f"- **Category / Tier:** `{entry.category}` / `{entry.tier}`",
        f"- **Generated (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
    ]
    if tradoor_url:
        lines.append(f"- **Visual Chart Verification (Tradoor Deep-Link):** {tradoor_url}")
    if llm_model:
        lines.append(f"- **Forensic Synthesis Model:** `{llm_model}` (Gate D2 Verified)")
    lines.append("")
    if llm_section:
        lines.append("## AI Forensic Synthesis (Gate D2 Verified)")
        lines.append("")
        lines.append(llm_section.strip())
        lines.append("")
    lines.append("## Verified Deterministic Receipts")
    lines.append("")

    for r in receipts:
        if r.status == EvidenceStatus.UNVERIFIED:
            lines.append(
                f"- [{r.receipt_id}] `{r.verifier_name}` (`{r.source_id}`): [UNVERIFIED] — {r.failure_reason}"
            )
            continue
        lines.append(f"- [{r.receipt_id}] `{r.verifier_name}` (`{r.source_id}`, pinned `{r.block_or_bar_ts}`):")
        for k, v in r.extracted_metrics.items():
            if k.endswith("_usd"):
                lines.append(f"  - `{k}`: ${v} [{r.receipt_id}]")
            elif k.endswith("_bps") and v != "BOOK_EXHAUSTED":
                lines.append(f"  - `{k}`: {v} bps [{r.receipt_id}]")
            elif k.endswith("_pct"):
                lines.append(f"  - `{k}`: {v}% [{r.receipt_id}]")
            else:
                lines.append(f"  - `{k}`: `{v}` [{r.receipt_id}]")

    lines.append("")
    lines.append("## Surfaced Discrepancies & Risk Flags")
    lines.append("")
    if not discrepancies:
        lines.append("- No deterministic contradictions surfaced across executed verifiers.")
    else:
        for d in discrepancies:
            lines.append(f"- **{d.status.value} ({d.severity.value})** `{d.domain}`: {d.verified_reality}")

    return "\n".join(lines) + "\n"


async def _run_audit_async(
    entry: ProtocolEntry,
    *,
    vault_dir: Path,
    ledger_path: Path,
    raw_query: str | None,
    commit_forecast: bool,
    enable_llm: bool = False,
    llm_model: str | None = None,
) -> tuple[Path, list[EvidenceReceipt], list[DiscrepancyRecord], str | None]:
    load_local_env()
    masked = mask_user_query(
        protocol_slug=entry.slug,
        canonical_asset=entry.to_canonical_asset(),
        raw_user_prompt=raw_query,
    )
    if masked.bias_stripped:
        console.print("[yellow]User-Prior Masker stripped directional framing from query before dispatch.[/yellow]")

    receipts: list[EvidenceReceipt] = []
    discrepancies: list[DiscrepancyRecord] = []

    if entry.chain_id.startswith("solana:"):
        r_sol, d_sol = await run_solana_mint_authority_audit(entry)
        receipts.append(r_sol)
        discrepancies.extend(d_sol)
    else:
        r_evm, d_evm = await run_evm_proxy_admin_audit(entry)
        receipts.append(r_evm)
        discrepancies.extend(d_evm)

    r_econ, d_econ = await run_protocol_economics_audit(entry)
    receipts.extend(r_econ)
    discrepancies.extend(d_econ)

    r_lvr, d_lvr = await run_lvr_lp_audit(entry)
    if r_lvr is not None:
        receipts.append(r_lvr)
    discrepancies.extend(d_lvr)

    r_liq, d_liq = await run_exit_liquidity_audit(entry)
    receipts.append(r_liq)
    discrepancies.extend(d_liq)

    r_gh, d_gh = await run_github_governance_audit(entry)
    receipts.extend(r_gh)
    discrepancies.extend(d_gh)

    proto_dir = vault_dir / "protocols" / entry.slug
    rcpt_dir = proto_dir / "receipts"
    rcpt_dir.mkdir(parents=True, exist_ok=True)
    receipt_map: dict[str, EvidenceReceipt] = {}
    for r in receipts:
        (rcpt_dir / f"{r.receipt_id}.json").write_text(r.model_dump_json(indent=2), encoding="utf-8")
        receipt_map[r.receipt_id] = r

    # Persist structured discrepancies.jsonl for downstream Court, Dashboard, and audit replay
    disc_lines = [d.model_dump_json() for d in discrepancies]
    (proto_dir / "discrepancies.jsonl").write_text(
        "\n".join(disc_lines) + ("\n" if disc_lines else ""),
        encoding="utf-8",
    )

    # Collect & quarantine Q1 external narrative snippets (NEVER passed to deterministic verifiers)
    narratives: list[QuarantinedNarrative] = []
    if enable_llm:
        narratives = await collect_quarantined_narratives(entry)
        if narratives:
            (proto_dir / "narratives.json").write_text(
                json.dumps([n.model_dump(mode="json") for n in narratives], indent=2),
                encoding="utf-8",
            )

    llm_md: str | None = None
    used_model: str | None = None
    if enable_llm:
        synth = await synthesize_forensic_analysis(
            entry=entry,
            masked=masked,
            receipts=receipts,
            discrepancies=discrepancies,
            narratives=narratives,
            model=llm_model,
        )
        llm_md = synth.markdown
        used_model = synth.model
        status_txt = "[green]PASS[/green]" if synth.passed_gate_d2 else "[yellow]FAIL-CLOSED[/yellow]"
        console.print(
            f"Venice synthesis ({synth.model}, attempts={synth.attempts}, tokens={synth.prompt_tokens}/{synth.completion_tokens}): Gate D2 {status_txt}"
        )

    draft_md = _render_receipt_backed_dossier(entry, receipts, discrepancies, llm_section=llm_md, llm_model=used_model)
    lint = lint_markdown_output(draft_md, receipt_map)
    if not lint.passed:
        msgs = "; ".join(f"L{v.line_no} {v.code}: {v.message}" for v in lint.violations)
        raise RuntimeError(f"Gate D2 BLOCKED dossier commit: {msgs}")

    dossier_path = proto_dir / "dossier.md"
    dossier_path.write_text(draft_md, encoding="utf-8")

    if commit_forecast and receipts:
        ledger = HashChainLedger(ledger_path)
        now = datetime.now(timezone.utc)
        contract = build_forecast_contract(
            entry=entry,
            receipts=receipts,
            discrepancies=discrepancies,
            prompt_sha256=hashlib.sha256(masked.neutral_research_question.encode()).hexdigest(),
            models_used={"synthesis": used_model or "deterministic-only"},
            playbook_path=vault_dir / "playbooks" / "forensic-base.md",
            now=now,
        )
        contracts_dir = proto_dir / "contracts"
        contracts_dir.mkdir(parents=True, exist_ok=True)
        (contracts_dir / f"{contract.contract_id}.json").write_text(
            contract.model_dump_json(indent=2),
            encoding="utf-8",
        )
        ledger.commit_contract(contract)
        # Automatically register paired forward-only shadow observations for active challenger playbooks
        try:
            shadow_store = ShadowRatchetStore()
            for pred in contract.falsifiable_predictions:
                shadow_store.record_live_shadow_forecast_for_active_candidates(
                    forecast_key=f"{contract.contract_id}:{pred.pred_id}",
                    protocol_slug=entry.slug,
                    observed_at_utc=now,
                    p_champion=pred.p_model,
                    p_baseline=pred.p_baseline,
                )
        except Exception:
            pass

    return dossier_path, receipts, discrepancies, used_model


@app.command("list")
def list_protocols(vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault")) -> None:
    """List all canonical protocols in crux-vault/registry.yaml."""
    reg = load_registry(vault_dir)
    table = Table(title=f"Crux Canonical Protocol Registry ({len(reg)} protocols)")
    table.add_column("Slug", style="cyan")
    table.add_column("Chain")
    table.add_column("Tier")
    table.add_column("Token Address")
    for p in reg.values():
        table.add_row(p.slug, p.chain_id, p.tier, p.token_address)
    console.print(table)


@app.command("audit")
def audit_protocol(
    slug: str = typer.Argument(..., help="Protocol slug from crux-vault/registry.yaml"),
    query: str | None = typer.Option(None, "--query", "-q", help="Optional research prompt (passed through User-Prior Masker)"),
    llm: bool = typer.Option(False, "--llm", help="Include Venice AI (DeepSeek uncensored) forensic synthesis gated by Gate D2"),
    model: str | None = typer.Option(None, "--model", help="Override Venice model ID (default: VENICE_DEFAULT_MODEL)"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl"), help="Path to hash-chained ledger"),
    commit_forecast: bool = typer.Option(True, help="Commit typed forecast contract to isolated ledger"),
) -> None:
    """Run deterministic live forensic audit (+ optional Venice DeepSeek synthesis), Gate D2 check, and persist dossier."""
    reg = load_registry(vault_dir)
    if slug not in reg:
        console.print(f"[red]Unknown protocol slug {slug!r}. Run `crux list` to inspect registry.[/red]")
        raise typer.Exit(code=1)
    dossier_path, receipts, discrepancies, _ = asyncio.run(
        _run_audit_async(
            reg[slug],
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            raw_query=query,
            commit_forecast=commit_forecast,
            enable_llm=llm,
            llm_model=model,
        )
    )
    verified = sum(1 for r in receipts if r.status == EvidenceStatus.VERIFIED)
    console.print(f"[green]Gate D2 PASSED.[/green] Wrote {dossier_path} ({verified}/{len(receipts)} verified receipts, {len(discrepancies)} flags).")


@app.command("resolve")
def resolve_ledger(
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl"), help="Path to hash-chained ledger"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview live oracle readings for open predictions without committing"),
) -> None:
    """Evaluate due typed JSON oracle predictions and commit unconditional {0, 1} resolutions."""
    load_local_env()
    rows = asyncio.run(resolve_open_predictions(ledger_path=ledger_path, vault_dir=vault_dir, dry_run=dry_run))
    table = Table(title=f"Crux Oracle Resolver ({'DRY RUN' if dry_run else 'LIVE'})")
    table.add_column("Contract")
    table.add_column("Pred")
    table.add_column("Protocol")
    table.add_column("Due")
    table.add_column("Outcome")
    table.add_column("Note")
    for r in rows:
        table.add_row(r.contract_id, r.pred_id, r.protocol_slug, str(r.due), str(r.outcome), r.note)
    console.print(table)


@app.command("verify-ledger")
def verify_ledger(ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl"))) -> None:
    """Verify cryptographic SHA-256 hash chain integrity of the append-only forecast ledger."""
    ledger = HashChainLedger(ledger_path)
    count = ledger.verify_chain()
    console.print(f"[green]Ledger integrity verified:[/green] {count} hash-chained records intact.")


@app.command("score")
def score_ledger(ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl"))) -> None:
    """Display unconditional Brier, BSS, 10-bin ECE, and Kish N_eff calibration metrics."""
    ledger = HashChainLedger(ledger_path)
    commits, resolutions = ledger.list_commits_and_resolutions()
    res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
    resolved: list[ResolvedForecast] = []
    for c in commits:
        cid = c["contract_id"]
        slug = c["canonical_asset"]["protocol_slug"]
        for p in c.get("falsifiable_predictions", []):
            key = (cid, p["pred_id"])
            if key in res_map:
                resolved.append(
                    ResolvedForecast(
                        contract_id=cid,
                        pred_id=p["pred_id"],
                        protocol_slug=slug,
                        p_model=Decimal(str(p["p_model"])),
                        p_baseline=Decimal(str(p["p_baseline"])),
                        outcome=res_map[key],
                    )
                )
    rep = compute_calibration_report(resolved)
    console.print(
        f"Commits={len(commits)} | Resolved={rep.n_total} (Kish N_eff={rep.kish_n_eff}) | "
        f"Brier={rep.brier_model} (Baseline={rep.brier_baseline}) | BSS={rep.brier_skill_score} | ECE={rep.ece_10bin} | "
        f"Murphy(Rel={rep.murphy_reliability}, Res={rep.murphy_resolution}, Unc={rep.murphy_uncertainty})"
    )


@app.command("audit-all")
def audit_all_protocols(
    llm: bool = typer.Option(True, "--llm/--no-llm", help="Include Venice DeepSeek forensic synthesis"),
    model: str | None = typer.Option(None, "--model", help="Override Venice model ID"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl"), help="Path to hash-chained ledger"),
) -> None:
    """Run live Gate-D2-verified forensic audits across every protocol in crux-vault/registry.yaml."""
    load_local_env()
    reg = load_registry(vault_dir)
    table = Table(title=f"Crux Full-Vault Live Forensic Audit ({len(reg)} protocols)")
    table.add_column("Slug", style="cyan")
    table.add_column("Receipts (V/T)")
    table.add_column("Flags")
    table.add_column("Gate D2")
    failures = 0
    for slug, entry in reg.items():
        try:
            _, receipts, discrepancies, _ = asyncio.run(
                _run_audit_async(
                    entry,
                    vault_dir=vault_dir,
                    ledger_path=ledger_path,
                    raw_query=None,
                    commit_forecast=True,
                    enable_llm=llm,
                    llm_model=model,
                )
            )
            verified = sum(1 for r in receipts if r.status == EvidenceStatus.VERIFIED)
            table.add_row(slug, f"{verified}/{len(receipts)}", str(len(discrepancies)), "[green]PASS[/green]")
        except Exception as exc:
            failures += 1
            table.add_row(slug, "ERR", "-", f"[red]FAIL: {exc}[/red]")
    console.print(table)
    if failures:
        raise typer.Exit(code=1)


@app.command("verify-vault")
def verify_vault(
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    strict_live_ttl: bool = typer.Option(False, "--strict-live-ttl", help="Require saved receipts to be within live TTL right now"),
) -> None:
    """Re-verify every protocol dossier.md in crux-vault against its saved SHA-256 receipts via Universal Gate D2."""
    import re as _re

    reg = load_registry(vault_dir)
    passed = 0
    failed = 0
    total_metrics = 0
    total_citations = 0
    gen_ts_re = _re.compile(r"\*\*Generated \(UTC\):\*\*\s*([0-9T:\-\.+Z]+)")
    for slug in reg:
        proto_dir = vault_dir / "protocols" / slug
        dossier = proto_dir / "dossier.md"
        rcpt_dir = proto_dir / "receipts"
        if not dossier.exists():
            console.print(f"[red]MISSING DOSSIER:[/red] {slug}")
            failed += 1
            continue
        receipt_map: dict[str, EvidenceReceipt] = {}
        for rf in rcpt_dir.glob("E-*.json"):
            rcpt = EvidenceReceipt.model_validate_json(rf.read_text(encoding="utf-8"))
            receipt_map[rcpt.receipt_id] = rcpt
        md_text = dossier.read_text(encoding="utf-8")
        eval_now = None
        if not strict_live_ttl:
            m = gen_ts_re.search(md_text)
            if m:
                try:
                    eval_now = datetime.fromisoformat(m.group(1).strip().replace("Z", "+00:00"))
                except ValueError:
                    eval_now = None
        res = lint_markdown_output(md_text, receipt_map, now=eval_now)
        total_metrics += res.checked_metrics
        total_citations += res.checked_citations
        if res.passed:
            passed += 1
        else:
            failed += 1
            console.print(f"[red]GATE D2 FAIL ({slug}):[/red] {res.violations}")
    console.print(
        f"Vault Gate D2 Audit: {passed}/{len(reg)} protocols PASSED | {failed} FAILED | "
        f"checked_metrics={total_metrics} | checked_citations={total_citations}"
    )
    if failed:
        raise typer.Exit(code=1)


@app.command("court")
def run_court_command(
    slug: str = typer.Argument(..., help="Protocol slug from crux-vault/registry.yaml"),
    query: str | None = typer.Option(None, "--query", "-q", help="Optional query (passed through User-Prior Masker)"),
    bench_model: str | None = typer.Option(None, "--bench-model", help="Override blind Blue/Red bench model"),
    judge_model: str | None = typer.Option(None, "--judge-model", help="Override distinct-family Cross-Model Judge"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
) -> None:
    """Run Blind Parallel Bull vs. Bear Crux Court -> Gate D1 -> Cross-Model Judge -> Gate D2."""
    load_local_env()
    reg = load_registry(vault_dir)
    if slug not in reg:
        console.print(f"[red]Unknown protocol slug {slug!r}.[/red]")
        raise typer.Exit(code=1)
    entry = reg[slug]
    masked = mask_user_query(protocol_slug=slug, canonical_asset=entry.to_canonical_asset(), raw_user_prompt=query)
    if masked.bias_stripped:
        console.print("[yellow]User-Prior Masker stripped directional framing before dispatching Blind Benches.[/yellow]")

    async def _exec():
        receipts: list[EvidenceReceipt] = []
        discs: list[DiscrepancyRecord] = []
        if entry.chain_id.startswith("solana:"):
            r_s, d_s = await run_solana_mint_authority_audit(entry)
            receipts.append(r_s)
            discs.extend(d_s)
        else:
            r_e, d_e = await run_evm_proxy_admin_audit(entry)
            receipts.append(r_e)
            discs.extend(d_e)
        r_ec, d_ec = await run_protocol_economics_audit(entry)
        receipts.extend(r_ec)
        discs.extend(d_ec)
        r_lvr, d_lvr = await run_lvr_lp_audit(entry)
        if r_lvr is not None:
            receipts.append(r_lvr)
        discs.extend(d_lvr)
        r_lq, d_lq = await run_exit_liquidity_audit(entry)
        receipts.append(r_lq)
        discs.extend(d_lq)
        r_gh, d_gh = await run_github_governance_audit(entry)
        receipts.extend(r_gh)
        discs.extend(d_gh)

        proto_dir = vault_dir / "protocols" / slug
        rcpt_dir = proto_dir / "receipts"
        rcpt_dir.mkdir(parents=True, exist_ok=True)
        for r in receipts:
            (rcpt_dir / f"{r.receipt_id}.json").write_text(r.model_dump_json(indent=2), encoding="utf-8")
        disc_lines = [d.model_dump_json() for d in discs]
        (proto_dir / "discrepancies.jsonl").write_text(
            "\n".join(disc_lines) + ("\n" if disc_lines else ""),
            encoding="utf-8",
        )
        narratives = await collect_quarantined_narratives(entry)
        if narratives:
            (proto_dir / "narratives.json").write_text(
                json.dumps([n.model_dump(mode="json") for n in narratives], indent=2),
                encoding="utf-8",
            )

        court_res = await run_crux_court(
            entry=entry,
            masked=masked,
            receipts=receipts,
            discrepancies=discs,
            narratives=narratives,
            bench_model=bench_model,
            judge_model=judge_model,
        )
        verdict_path = proto_dir / "court_verdict.md"
        committed_to_ledger = False
        if court_res.passed_gate_d2:
            verdict_path.write_text(court_res.full_report_markdown, encoding="utf-8")
            if court_res.forecast_contract is not None:
                cdir = proto_dir / "contracts"
                cdir.mkdir(parents=True, exist_ok=True)
                (cdir / f"{court_res.forecast_contract.contract_id}.json").write_text(
                    court_res.forecast_contract.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                ledger = HashChainLedger(vault_dir / "ledger.jsonl")
                ledger.commit_contract(court_res.forecast_contract)
                committed_to_ledger = True
                try:
                    shadow = ShadowRatchetStore()
                    for pred in court_res.forecast_contract.falsifiable_predictions:
                        shadow.record_live_shadow_forecast_for_active_candidates(
                            forecast_key=f"{court_res.forecast_contract.contract_id}:{pred.pred_id}",
                            protocol_slug=slug,
                            observed_at_utc=court_res.forecast_contract.created_at_utc,
                            p_champion=pred.p_model,
                            p_baseline=pred.p_baseline,
                        )
                except Exception:
                    pass
        return verdict_path, court_res, committed_to_ledger

    verdict_path, court_res, committed_to_ledger = asyncio.run(_exec())
    console.print(
        f"[green]Crux Court Complete[/green] -> {verdict_path} | "
        f"Blue D1={court_res.blue.passed_gate_d1} | Red D1={court_res.red.passed_gate_d1} | "
        f"Judge ({court_res.judge_model}) D2={court_res.passed_gate_d2} | "
        f"LedgerCommitted={committed_to_ledger} | "
        f"Time={court_res.elapsed_sec}s | EstCost=${court_res.estimated_cost_usd:.4f}"
    )


@app.command("watch")
def watch_command(
    slugs: str | None = typer.Option(None, "--slugs", help="Comma-separated slugs (default: all in registry)"),
    once: bool = typer.Option(True, "--once/--daemon", help="Run a single sweep or continuous 24/7 loop"),
    interval_sec: int = typer.Option(300, "--interval-sec", help="Polling interval in daemon mode"),
    llm_patch: bool = typer.Option(False, "--llm-patch", help="Use Venice LLM for surgical delta briefs (still Gate D2)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Skip external Telegram/Discord webhook sends"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db"), help="Path to bi-temporal SQLite DB"),
) -> None:
    """Run Tier-0 $0-LLM Watchlist Watchdog -> Filter Pipeline -> Gate D2 Wiki Patcher -> Delta Notifier."""
    load_local_env()
    store = BiTemporalStore(db_path)
    pipeline = MaterialityFilterPipeline(store)
    slug_list = [s.strip() for s in slugs.split(",") if s.strip()] if slugs else None

    async def _one_sweep() -> None:
        summary = await execute_watch_sweep_with_actions(
            store=store,
            pipeline=pipeline,
            vault_dir=vault_dir,
            slugs=slug_list,
            llm_patch=llm_patch,
            dry_run=dry_run,
        )
        console.print(
            f"Watch sweep complete: protocols={summary.protocols} | seeded_baselines={summary.seeded_claims} | "
            f"raw_events={summary.events_generated} | admitted={summary.admitted} | "
            f"patches={summary.patches_committed} | delta_briefs_emitted={summary.alerts_sent} | "
            f"btc_24h={summary.btc_delta_pct}%"
        )

    async def _loop() -> None:
        while True:
            await _one_sweep()
            if once:
                break
            await asyncio.sleep(interval_sec)

    asyncio.run(_loop())


@app.command("claims")
def claims_command(
    slug: str = typer.Argument(..., help="Protocol slug"),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db"), help="Path to bi-temporal SQLite DB"),
) -> None:
    """Display active bi-temporal claims stored for a protocol."""
    store = BiTemporalStore(db_path)
    claims = store.list_active_claims(slug)
    table = Table(title=f"Active Bi-Temporal Claims: {slug} ({len(claims)})")
    table.add_column("Key", style="cyan")
    table.add_column("Value")
    table.add_column("Receipt")
    table.add_column("Valid From (UTC)")
    for c in claims:
        table.add_row(c.claim_key, c.claim_value, ",".join(c.receipt_ids), c.valid_from_utc.strftime("%Y-%m-%d %H:%M:%S"))
    console.print(table)


@app.command("telemetry")
def telemetry_command(
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db"), help="Path to bi-temporal SQLite DB"),
) -> None:
    """Display live watchdog $0-LLM filtering ratio and false-positive alert telemetry (Gate V6.4)."""
    store = BiTemporalStore(db_path)
    t = store.get_telemetry()
    console.print(
        f"Events={t.total_events} | Filtered@ZeroLLM={t.filtered_zero_llm} ({t.zero_llm_filter_pct}%) | "
        f"AlertsEmitted={t.emitted_alerts} | FalsePositives={t.marked_false_positive} ({t.false_positive_pct}%)"
    )


@app.command("baselines")
def baselines_command(
    query: str = typer.Option("bitcoin", "--query", "-q", help="Polymarket keyword filter"),
    currency: str = typer.Option("BTC", "--currency", help="Deribit options currency (BTC/ETH)"),
) -> None:
    """Fetch live real-money implied probability baselines from Polymarket, Kalshi, and Deribit options."""
    async def _run():
        return await asyncio.gather(
            fetch_polymarket_baseline(query=query),
            fetch_kalshi_baseline(),
            fetch_deribit_implied_prob(currency=currency),
            return_exceptions=True,
        )

    results = asyncio.run(_run())
    table = Table(title="Live Real-Money Probability Baselines (Phase 3)")
    table.add_column("Venue", style="cyan")
    table.add_column("Market ID")
    table.add_column("p_baseline")
    table.add_column("Receipt")
    table.add_column("Question")
    for res in results:
        if isinstance(res, BaseException) or res is None:
            table.add_row("unavailable", "-", "[UNVERIFIED]", "-", str(res)[:80])
        else:
            table.add_row(res.venue, res.market_id[:28], str(res.p_baseline), res.receipt.receipt_id, res.question[:70])
    console.print(table)


@app.command("contagion")
def contagion_command(
    origin: str | None = typer.Argument(None, help="Origin failure node (e.g. 'lido', 'usdc-ethereum', 'oracle:chainlink')"),
    top: bool = typer.Option(False, "--top", help="Show top systemic single-point-of-failure chokepoints"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault for shared-admin ingestion"),
) -> None:
    """Run <2s recursive DuckDB Cross-Protocol Contagion Blast-Radius Graph queries."""
    graph = ContagionGraph()
    linked = graph.ingest_vault_shared_admins(vault_dir)
    if top or not origin:
        rows = graph.top_systemic_chokepoints(limit=10)
        table = Table(title=f"Top Systemic Chokepoints (vault shared-admin links={linked})")
        table.add_column("Origin Node", style="cyan")
        table.add_column("Exposed Protocols")
        table.add_column("Cumulative Exposure")
        for node, cnt, exp in rows:
            table.add_row(node, str(cnt), f"{exp:.3f}")
        console.print(table)
        return

    hits, ms = graph.query_blast_radius(origin)
    table = Table(title=f"Contagion Blast Radius: {origin} ({len(hits)} exposed, {ms:.2f} ms)")
    table.add_column("Exposed Protocol", style="yellow")
    table.add_column("Hops")
    table.add_column("Exposure")
    table.add_column("Path")
    for h in hits:
        table.add_row(h.target_protocol, str(h.hop_depth), f"{h.compounded_exposure:.3f}", h.dependency_path)
    console.print(table)


@app.command("simulate")
def simulate_command(
    slug: str = typer.Argument(..., help="Protocol slug with saved vault receipts"),
    monthly_unlock_usd: str = typer.Option("5000000", "--monthly-unlock-usd", help="Assumed monthly unlock USD overhang"),
    horizon_days: int = typer.Option(90, "--horizon-days", help="Simulation horizon in days"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
) -> None:
    """Run deterministic 4-regime mechanism stress simulator over saved vault receipts -> CalcReceipt."""
    rcpt_dir = vault_dir / "protocols" / slug / "receipts"
    if not rcpt_dir.exists():
        console.print(f"[red]No receipts found for {slug}. Run `crux audit {slug}` first.[/red]")
        raise typer.Exit(code=1)
    receipts = [EvidenceReceipt.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(rcpt_dir.glob("E-*.json"))]
    scenarios, calc_rcpt = run_mechanism_stress_simulation(
        protocol_slug=slug,
        receipts=receipts,
        monthly_unlock_usd=monthly_unlock_usd,
        horizon_days=horizon_days,
    )
    table = Table(title=f"Deterministic Mechanism Stress Simulation: {slug} ({calc_rcpt.calc_receipt_id})")
    table.add_column("Scenario", style="cyan")
    table.add_column("Proj. Fees ($)")
    table.add_column("Unlock Sell ($)")
    table.add_column("Net Flow ($)")
    table.add_column("Est. Slippage (bps)")
    table.add_column("Flag")
    for s in scenarios:
        table.add_row(
            s.scenario_name,
            f"{s.projected_net_fees_usd:,.2f}",
            f"{s.projected_unlock_sell_usd:,.2f}",
            f"{s.net_flow_balance_usd:,.2f}",
            str(s.estimated_exit_slippage_bps),
            s.solvency_flag,
        )
    console.print(table)


@app.command("ratchet-status")
def ratchet_status_command(
    db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db"), help="Shadow ratchet SQLite DB"),
) -> None:
    """Display cumulative N_trials and registered prospective shadow playbook candidates."""
    store = ShadowRatchetStore(db_path)
    cands = store.list_candidates()
    console.print(f"Cumulative N_trials={store.get_cumulative_n_trials()} | Candidates={len(cands)}")
    for c in cands:
        resolved = len(store.get_resolved_pairs(c.candidate_id))
        console.print(f"  #{c.trial_number} {c.candidate_id} [{c.status}] created={c.created_at_utc.strftime('%Y-%m-%d')} resolved_pairs={resolved}")


@app.command("ratchet-propose")
def ratchet_propose_command(
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl")),
    db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db")),
) -> None:
    """Draft a Meta-Postmortem candidate playbook PR for prospective forward-only shadow evaluation."""
    ledger = HashChainLedger(ledger_path)
    commits, resolutions = ledger.list_commits_and_resolutions()
    res_map = {(r["contract_id"], r["pred_id"]): int(r["outcome"]) for r in resolutions}
    resolved: list[ResolvedForecast] = []
    for c in commits:
        cid = c["contract_id"]
        slug = c["canonical_asset"]["protocol_slug"]
        for p in c.get("falsifiable_predictions", []):
            if (cid, p["pred_id"]) in res_map:
                resolved.append(
                    ResolvedForecast(cid, p["pred_id"], slug, Decimal(str(p["p_model"])), Decimal(str(p["p_baseline"])), res_map[(cid, p["pred_id"])])
                )
    store = ShadowRatchetStore(db_path)
    cand, path = draft_meta_postmortem_pr(resolved_forecasts=resolved, store=store)
    console.print(f"[green]Drafted prospective shadow candidate #{cand.trial_number}:[/green] {cand.candidate_id} -> {path}")


@app.command("ratchet-evaluate")
def ratchet_evaluate_command(
    candidate_id: str | None = typer.Argument(None, help="Candidate ID (defaults to latest candidate)"),
    db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db"), help="Shadow ratchet SQLite DB"),
) -> None:
    """Evaluate a prospective shadow playbook candidate against Kish N_eff, BSS, ECE & DSR promotion gates."""
    store = ShadowRatchetStore(db_path)
    cands = store.list_candidates()
    if not cands:
        console.print("[yellow]No shadow candidates registered yet. Run `crux ratchet-propose` first.[/yellow]")
        raise typer.Exit(code=0)
    target = next((c for c in cands if c.candidate_id == candidate_id), cands[-1]) if candidate_id else cands[-1]
    pairs = store.get_resolved_pairs(target.candidate_id)
    dec = evaluate_candidate_promotion(
        candidate_id=target.candidate_id,
        pairs=pairs,
        n_trials_cumulative=store.get_cumulative_n_trials(),
    )
    status_lbl = "[green]APPROVED_FOR_HUMAN_PR[/green]" if dec.approved_for_human_pr else "[yellow]BLOCKED[/yellow]"
    console.print(
        f"Candidate {dec.candidate_id} ({status_lbl}) | resolved={dec.n_resolved} | N_trials={dec.n_trials_cumulative} | "
        f"Kish N_eff={dec.challenger_report.kish_n_eff} | BSS={dec.challenger_report.brier_skill_score} | "
        f"ECE={dec.challenger_report.ece_10bin} | DSR={dec.dsr_probability}"
    )
    for reason in dec.blocking_reasons:
        console.print(f"  - [red]BLOCK:[/red] {reason}")


@app.command("mcp-lock")
def mcp_lock_command(
    pin: str | None = typer.Option(None, "--pin", help="Probe, statically scan, and SHA-256 pin an MCP server by name"),
    lock_path: Path = typer.Option(Path("mcp-lock.json"), help="Path to mcp-lock.json"),
) -> None:
    """Inspect or live-pin external MCP servers with static injection scanning (Gate V3.4)."""
    if pin:
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        srv = (lock_data.get("servers") or {}).get(pin)
        if not srv:
            console.print(f"[red]Unknown MCP server {pin!r} in {lock_path}.[/red]")
            raise typer.Exit(code=1)
        endpoint = srv.get("endpoint")
        if not endpoint:
            console.print(f"[yellow]MCP server {pin!r} uses transport={srv.get('transport')}; stdio pinning requires local server invocation.[/yellow]")
            raise typer.Exit(code=1)
        try:
            tools = asyncio.run(probe_streamable_http_mcp_tools(endpoint))
            sha = pin_mcp_server(server_name=pin, observed_tools=tools, lock_path=lock_path)
            console.print(f"[green]Pinned {pin}[/green] | tools={len(tools)} | sha256={sha}")
        except (MCPPinError, Exception) as exc:
            console.print(f"[red]MCP lock failed (fail-closed):[/red] {exc}")
            raise typer.Exit(code=1) from exc
        return

    st = inspect_mcp_lock_status(lock_path)
    table = Table(title=f"MCP Supply-Chain Lock Status (all_pinned={st['all_pinned']})")
    table.add_column("Server", style="cyan")
    table.add_column("Transport")
    table.add_column("Lane")
    table.add_column("Pinned")
    table.add_column("Scan Status")
    for s in st["servers"]:
        table.add_row(s["name"], s["transport"], s["lane"], str(s["pinned"]), str(s["mcp_scan_status"]))
    console.print(table)


@app.command("tradoor")
def tradoor_command(
    route: str = typer.Argument("/api/catalog", help="Read-only Tradoor route (e.g. /api/catalog, /api/open-interest, /api/flow)"),
    slug: str = typer.Option("hyperliquid", "--slug", help="Protocol slug for canonical receipt binding"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
) -> None:
    """Query optional unmodified read-only Tradoor sidecar container (`TRADOOR_SIDECAR_URL`, Gate A6)."""
    reg = load_registry(vault_dir)
    if slug not in reg:
        console.print(f"[red]Unknown protocol slug {slug!r}.[/red]")
        raise typer.Exit(code=1)
    try:
        rcpt = asyncio.run(fetch_tradoor_sidecar_snapshot(entry=reg[slug], route=route))
    except TradoorBoundaryError as exc:
        console.print(f"[red]Tradoor boundary blocked:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(rcpt.model_dump_json(indent=2))


@app.command("brief")
def brief_command(
    send: bool = typer.Option(False, "--send/--preview", help="Send Morning Brief to Telegram & commit due resolutions"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl")),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db")),
    shadow_db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db")),
) -> None:
    """Generate (and optionally send to Telegram) the <=120-word Daily Morning Brief + auto-grade forecasts."""
    from .daemon.briefing import run_daily_autopilot

    res = asyncio.run(
        run_daily_autopilot(
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            db_path=db_path,
            shadow_db_path=shadow_db_path,
            send_telegram=send,
            commit_resolutions=send,
        )
    )
    console.print(res["brief_text"])
    console.print(
        f"\n[cyan]Words={res['word_count']}/120 | TelegramSent={res['sent_telegram']} | "
        f"Channels={res['channels_sent']}[/cyan]"
    )


@app.command("scan")
def scan_command(
    notify: bool = typer.Option(False, "--notify/--dry-run", help="Send instant Telegram alerts for Score >= 80 (max 3/day)"),
    llm_bear: bool = typer.Option(True, "--llm/--no-llm", help="Run 1-pass Blind Bear Gate-D2 check on Score >= 70 setups"),
    min_score: float = typer.Option(0.0, "--min-score", help="Filter displayed setups to Score >= min_score"),
    use_cache: bool = typer.Option(True, "--cache/--no-cache", help="Reuse 15-min Hyperliquid whale snapshot cache"),
    json_out: bool = typer.Option(False, "--json", help="Print raw JSON scan result"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl")),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db")),
) -> None:
    """Scan live $0 universe (235 HL perps + 3,450 DefiLlama + Snapshot/Discourse) for ranked Trade Setups."""
    from .opportunities.scorer import run_opportunity_scan

    res = asyncio.run(
        run_opportunity_scan(
            vault_dir=vault_dir,
            ledger_path=ledger_path,
            db_path=db_path,
            use_llm_bear=llm_bear,
            notify=notify,
            dry_run_notify=not notify,
            use_whale_cache=use_cache,
        )
    )
    filtered = [s for s in res.setups if s.score >= Decimal(str(min_score))]
    if json_out:
        payload = {
            "scanned_at_utc": res.scanned_at_utc,
            "btc_benchmark_price_usd": str(res.btc_benchmark_price_usd) if res.btc_benchmark_price_usd else None,
            "locked_new_count": res.locked_new_count,
            "alerts_sent_count": res.alerts_sent_count,
            "engine_meta": res.engine_meta,
            "setups": [json.loads(s.model_dump_json()) for s in filtered],
        }
        # Bypass Rich console wrapping so stdout remains strictly parseable JSON for long fields
        print(json.dumps(payload, indent=2))
        return

    table = Table(title=f"Crux Live Trade Opportunities (BTC Ref: ${res.btc_benchmark_price_usd or 'n/a'})")
    table.add_column("Score", style="bold cyan", justify="right")
    table.add_column("Setup")
    table.add_column("Asset", style="bold")
    table.add_column("Horizon")
    table.add_column("Ref Price", justify="right")
    table.add_column("Engine")
    table.add_column("Ledger")
    table.add_column("Why Now / Blind Bear Risk")

    for s in filtered[:12]:
        px = f"${s.reference_price_usd}" if s.reference_price_usd is not None else "n/a"
        lock_lbl = "LOCKED" if s.locked_in_ledger else "watch"
        bear_snip = f"\n[yellow]Bear:[/yellow] {s.bear_risk[:120]}" if s.bear_risk else ""
        table.add_row(
            str(s.score),
            s.direction.value,
            s.asset_symbol,
            s.horizon.value,
            px,
            s.primary_engine.value,
            lock_lbl,
            f"{s.why_now[:130]}{bear_snip}",
        )
    console.print(table)
    console.print(
        f"[cyan]Total={len(res.setups)} | NewlyLocked(>=70)={res.locked_new_count} | "
        f"AlertsSent(>=80)={res.alerts_sent_count} | Meta={res.engine_meta}[/cyan]"
    )


@app.command("dashboard")
def dashboard_command(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host (local-only 127.0.0.1 recommended)"),
    port: int = typer.Option(8080, "--port", help="HTTP port for the Crux Intelligence Console"),
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl")),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db")),
    shadow_db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db")),
) -> None:
    """Launch the Dark-Glass Crux v2 Intelligence Cockpit web dashboard."""
    import uvicorn

    from .dashboard.app import create_dashboard_app

    dash_app = create_dashboard_app(
        vault_dir=vault_dir,
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=shadow_db_path,
    )
    console.print(f"[green]Crux Intelligence Console running at[/green] http://{host}:{port}")
    uvicorn.run(dash_app, host=host, port=port, log_level="info")


@app.command("worker")
def worker_command(
    vault_dir: Path = typer.Option(Path("crux-vault"), help="Path to crux-vault"),
    ledger_path: Path = typer.Option(Path(".crux-runtime/ledger/ledger.jsonl")),
    db_path: Path = typer.Option(Path(".crux-runtime/crux.db")),
    shadow_db_path: Path = typer.Option(Path(".crux-runtime/shadow_ratchet.db")),
    database_url: str | None = typer.Option(None, "--database-url", help="Optional PostgreSQL/TimescaleDB DSN (defaults to CRUX_DATABASE_URL)"),
    interval_sec: int = typer.Option(300, "--interval-sec", help="Tier-0 watchdog sweep interval in seconds"),
    scan_interval_sec: int = typer.Option(900, "--scan-interval-sec", help="Opportunities scan interval in seconds"),
    scope: str = typer.Option("portfolio", "--scope", help="Watchdog scope: portfolio | all"),
    notify: bool = typer.Option(True, "--notify/--no-notify", help="Enable live Telegram/Discord alert delivery"),
    ws: bool = typer.Option(True, "--ws/--no-ws", help="Enable persistent Hyperliquid WebSocket allMids streaming"),
) -> None:
    """Run the dedicated Crux background worker (Hyperliquid WS, scanner, triggers, watchdog, Telegram poller)."""
    from .worker.main import CruxWorker

    worker = CruxWorker(
        vault_dir=vault_dir,
        ledger_path=ledger_path,
        db_path=db_path,
        shadow_db_path=shadow_db_path,
        database_url=database_url,
        watchdog_interval_sec=interval_sec,
        scan_interval_sec=scan_interval_sec,
        scope=scope,
        notify=notify,
        enable_ws=ws,
    )
    console.print(
        f"[green]Crux Dedicated Worker starting[/green] (ws={ws}, notify={notify}, scope={scope}, "
        f"scan={scan_interval_sec}s, watchdog={interval_sec}s)"
    )
    asyncio.run(worker.run())
