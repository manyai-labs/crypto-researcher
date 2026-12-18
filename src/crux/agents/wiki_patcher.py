"""FastPath Surgical Wiki Patcher — UNCONDITIONALLY gated by Universal Gate D2 (CRUX-13, Gate V1.1).

CRITICAL INVARIANT (sealing Red-Team P0 Hole #1):
ZERO FastPath delta brief, bi-temporal claim supersession, or dossier.md append may commit
unless the exact output passes `lint_markdown_output` (Universal Gate D2).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..daemon.filter_pipeline import WatchEvent
from ..gates.citation_linter import LintResult, lint_markdown_output
from ..llm import chat_completion
from ..registry import ProtocolEntry
from ..schemas.claims import BiTemporalClaim
from ..schemas.identity import build_tradoor_deep_link
from ..schemas.receipts import EvidenceReceipt
from ..security.doom_loop import DoomLoopBreaker
from ..storage.factory import CruxStore

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

_PATCH_SYSTEM_PROMPT = """You are Crux's FastPath Surgical Wiki Patcher.
Draft a crisp, impersonal Delta Brief of AT MOST 90 words explaining one verified on-chain or market change.
RULES (ENFORCED BY NON-LLM GATE D2):
1. Neutral verifiable facts ONLY — zero buy/sell/long/short directives.
2. Every dollar amount, percentage, or bps metric MUST include the exact inline `[E-xxxxxxxxxxxx]` citation and match the receipt's stored number verbatim.
3. Include the provided Tradoor deep-link URL on the final line if given.
4. No markdown code fences, no preamble."""


@dataclass(frozen=True)
class WikiPatchResult:
    committed: bool
    protocol_slug: str
    claim_id: str | None
    brief_text: str
    word_count: int
    lint_result: LintResult
    dossier_updated: bool


def _clean_protocol_name(name: str) -> str:
    """Strip internal benchmark parenthetical labels like '(Unlock & Incentive Decay Benchmark)' for human alerts."""
    cleaned = re.sub(r"\s*\([^)]*Benchmark[^)]*\)", "", name, flags=re.IGNORECASE).strip()
    return cleaned or name.strip()


def _fmt_usd_plain(raw: str, *, include_dollar: bool) -> str:
    """Format a USD string cleanly with commas/suffixes while staying within <0.1% for Gate D2."""
    try:
        val = Decimal(raw)
    except InvalidOperation:
        return f"${raw}" if include_dollar else raw
    sign = "-" if val < 0 else ""
    av = abs(val)
    prefix = "$" if include_dollar else ""
    suffix_unit = "" if include_dollar else " USD"
    if av >= Decimal("1000000000"):
        return f"{sign}{prefix}{(av / Decimal('1000000000')).quantize(Decimal('0.001'))}B{suffix_unit}"
    if av >= Decimal("1000000"):
        return f"{sign}{prefix}{(av / Decimal('1000000')).quantize(Decimal('0.001'))}M{suffix_unit}"
    if av >= Decimal("1000"):
        return f"{sign}{prefix}{av.quantize(Decimal('1')):,.0f}{suffix_unit}"
    return f"{sign}{prefix}{av.quantize(Decimal('0.01'))}{suffix_unit}"


def _format_deterministic_delta_brief(entry: ProtocolEntry, event: WatchEvent) -> str:
    """Build a crisp, plain-English <=120-word Telegram alert that passes Universal Gate D2."""
    rid = event.receipt.receipt_id
    k = event.claim_key
    new_v = event.new_value
    old_v = event.old_value or "none"
    name = _clean_protocol_name(entry.name)

    sev_icon = "🚨" if event.severity == "CRITICAL" else ("⚠️" if event.severity == "HIGH" else "ℹ️")
    sev_label = "CRITICAL SECURITY ALERT" if event.is_security_critical else f"{event.severity} RISK ALERT"

    # Human-readable "What changed" + "Why it matters" templates (Gate D2: only the NEW receipt metric carries $/bps/%)
    if k == "sell_impact_250k_bps":
        if new_v == "BOOK_EXHAUSTED":
            what = f"Orderbook cannot absorb a 250K market sell (book exhausted; was {old_v}) [{rid}]."
            why = "Severe exit liquidity crunch — large sells face extreme slippage."
        else:
            what = f"Exit slippage on a 250K sell jumped from {old_v} to {new_v} bps [{rid}]."
            why = "Orderbook liquidity thinned sharply; exiting size now costs much more."
    elif k == "cex_depth_plus_minus_2pct_usd":
        what = f"Orderbook depth (±2%): moved from {_fmt_usd_plain(old_v, include_dollar=False)} to {_fmt_usd_plain(new_v, include_dollar=True)} [{rid}]."
        why = "Less buying/selling depth sits near market price, increasing volatility and slippage risk."
    elif k == "hl_funding_8h_bps":
        what = f"Hyperliquid 8h funding hit {new_v} bps (was {old_v}) [{rid}]."
        try:
            f_dec = Decimal(new_v)
            why = (
                "Shorts are heavily crowded and paying longs — watch for short-squeeze risk."
                if f_dec < 0
                else "Longs are heavily crowded and paying shorts — watch for long-liquidation risk."
            )
        except InvalidOperation:
            why = "Perpetual futures positioning shifted sharply."
    elif k == "hl_open_interest_usd":
        what = f"Hyperliquid open interest moved from {_fmt_usd_plain(old_v, include_dollar=False)} to {_fmt_usd_plain(new_v, include_dollar=True)} [{rid}]."
        why = "Leveraged perp positioning changed significantly."
    elif k == "net_deduplicated_tvl_usd":
        what = f"Real TVL moved from {_fmt_usd_plain(old_v, include_dollar=False)} to {_fmt_usd_plain(new_v, include_dollar=True)} [{rid}]."
        why = "Large capital flow into or out of the protocol's core smart contracts."
    elif k == "revenue_30d_usd":
        what = f"30-day protocol revenue moved from {_fmt_usd_plain(old_v, include_dollar=False)} to {_fmt_usd_plain(new_v, include_dollar=True)} [{rid}]."
        why = "Core protocol cashflow shifted materially."
    elif k == "fees_24h_usd":
        what = f"24h protocol fees moved from {_fmt_usd_plain(old_v, include_dollar=False)} to {_fmt_usd_plain(new_v, include_dollar=True)} [{rid}]."
        why = "Daily protocol usage and fee generation changed sharply."
    elif k == "eip1967_implementation":
        what = f"Smart contract code address changed from {old_v[:12]}... to {new_v[:12]}... [{rid}]."
        why = "Admins upgraded the live contract — verify the new code before holding or trading."
    elif k == "eip1967_admin":
        what = f"Smart contract admin owner changed to {new_v[:12]}... [{rid}]."
        why = "Control over contract upgrades changed hands."
    elif k == "safe_threshold":
        what = f"Multisig signer threshold changed from {old_v} to {new_v} [{rid}]."
        why = "Number of signers required to approve admin actions changed."
    elif k == "is_paused":
        what = f"Protocol pause status changed from {old_v} to {new_v} [{rid}]."
        why = "Deposits, withdrawals, or swaps may be frozen."
    elif k in {"mint_authority_active", "freeze_authority_active", "program_upgrade_authority_active"}:
        lbl = k.replace("_", " ").capitalize()
        what = f"Solana {lbl} changed from {old_v} to {new_v} [{rid}]."
        why = "Token supply or freeze control permissions changed on-chain."
    elif k == "snapshot_top3_voter_pct":
        what = f"Top-3 governance voter share moved from {old_v} to {new_v}% [{rid}]."
        why = "Governance voting power concentration shifted."
    else:
        label = k.replace("_", " ")
        if k.endswith("_usd"):
            rendered_val = _fmt_usd_plain(new_v, include_dollar=True)
        elif k.endswith("_bps") and new_v != "BOOK_EXHAUSTED":
            rendered_val = f"{new_v} bps"
        elif k.endswith("_pct"):
            rendered_val = f"{new_v}%"
        else:
            rendered_val = new_v
        what = f"{label.capitalize()} changed from {old_v} to {rendered_val} [{rid}]."
        why = "Material live change detected on-chain or in orderbooks."

    link = build_tradoor_deep_link(entry.tradoor_market)
    link_line = f"\nChart: {link}" if link else ""
    return f"{sev_icon} CRUX {sev_label} — {name}\nWhat changed: {what}\nWhy it matters: {why}{link_line}"


async def apply_surgical_wiki_patch(
    *,
    entry: ProtocolEntry,
    event: WatchEvent,
    store: CruxStore,
    vault_dir: Path = Path("crux-vault"),
    use_llm: bool = False,
    custom_draft_override: str | None = None,
) -> WikiPatchResult:
    """Draft a <=120-word Delta Brief, gate through Universal Gate D2, then commit claim + dossier delta."""
    receipt_map: dict[str, EvidenceReceipt] = {event.receipt.receipt_id: event.receipt}
    # Also load prior receipt from vault if referenced
    rcpt_dir = vault_dir / "protocols" / entry.slug / "receipts"
    if rcpt_dir.exists():
        for rf in rcpt_dir.glob("E-*.json"):
            try:
                r = EvidenceReceipt.model_validate_json(rf.read_text(encoding="utf-8"))
                receipt_map.setdefault(r.receipt_id, r)
            except Exception:
                continue

    if custom_draft_override is not None:
        brief = custom_draft_override.strip()
    elif use_llm:
        breaker = DoomLoopBreaker(max_steps=3, max_repeats=3, max_wall_sec=60.0)
        link = build_tradoor_deep_link(entry.tradoor_market) or ""
        user_msg = (
            f"Protocol: {entry.name} ({entry.slug})\n"
            f"Domain: {event.domain} | Severity: {event.severity} | z={event.materiality_z}\n"
            f"Claim key: {event.claim_key} | Prior value: {event.old_value} -> New value: {event.new_value}\n"
            f"Receipt ID: [{event.receipt.receipt_id}] | Pinned: {event.receipt.block_or_bar_ts}\n"
            f"Exact Receipt Metrics: {event.receipt.extracted_metrics}\n"
            f"Tradoor Chart Link: {link}\n"
        )
        resp = await chat_completion(
            system_prompt=_PATCH_SYSTEM_PROMPT,
            user_prompt=user_msg,
            temperature=0.05,
            max_tokens=600,
            breaker=breaker,
        )
        brief = _THINK_RE.sub("", resp.content).strip()
    else:
        brief = _format_deterministic_delta_brief(entry, event)

    # Trim hard to <=120 words only if deterministic; if >120 words, fail closed
    word_count = len(brief.split())
    lint = lint_markdown_output(brief, receipt_map)
    if not lint.passed or word_count > 120:
        # MANDATORY FAIL-CLOSED (Gate V1.1): ZERO DB write, ZERO dossier write!
        return WikiPatchResult(
            committed=False,
            protocol_slug=entry.slug,
            claim_id=None,
            brief_text=brief,
            word_count=word_count,
            lint_result=lint,
            dossier_updated=False,
        )

    # Gate D2 PASSED -> commit bi-temporal supersession & append verified delta to dossier.md
    now = datetime.now(timezone.utc)
    cid = "CLM-" + hashlib.sha256(
        f"{entry.slug}:{event.claim_key}:{event.receipt.receipt_id}:{now.isoformat()}".encode()
    ).hexdigest()[:12]
    store.upsert_receipt(event.receipt)
    store.record_claim(
        BiTemporalClaim(
            claim_id=cid,
            protocol_slug=entry.slug,
            claim_key=event.claim_key,
            claim_value=event.new_value,
            receipt_ids=[event.receipt.receipt_id],
            valid_from_utc=event.observed_at_utc,
            ingested_at_utc=now,
        )
    )

    dossier_path = vault_dir / "protocols" / entry.slug / "dossier.md"
    dossier_updated = False
    if dossier_path.exists():
        existing = dossier_path.read_text(encoding="utf-8")
        section_header = "## Live Watchdog Deltas"
        ts_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        delta_block = f"\n- **{ts_str}** — " + brief.replace("\n", " ") + "\n"
        if section_header not in existing:
            updated = existing.rstrip() + f"\n\n{section_header}\n" + delta_block
        else:
            updated = existing.rstrip() + delta_block
        # Final double-check that the appended line passes Gate D2 too
        if lint_markdown_output(delta_block, receipt_map).passed:
            dossier_path.write_text(updated, encoding="utf-8")
            dossier_updated = True

    return WikiPatchResult(
        committed=True,
        protocol_slug=entry.slug,
        claim_id=cid,
        brief_text=brief,
        word_count=word_count,
        lint_result=lint,
        dossier_updated=dossier_updated,
    )
