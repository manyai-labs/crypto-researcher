"""Fast 1-Pass Blind Bear Adversarial Counter-Thesis (Structured-Citation Gate D2, CRUX-34).

Runs on `Score >= 70` setups to answer one question sharply:
"How do you lose money on this exact setup?"
Uses Structured-Citation JSON (`StructuredBearOutput`) so the LLM selects `(receipt_id, metric_key)`
references and Python injects exact verified Decimal metrics with 0.000% drift under Gate D2,
banning lazy macro boilerplate ("crypto is volatile", "DYOR", "market conditions").
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal

from ..gates.citation_linter import lint_markdown_output
from ..gates.structured_citations import (
    build_receipt_metric_catalog,
    looks_like_structured_json,
    parse_and_render_structured_bear,
    strip_llm_wrappers,
)
from ..llm import BudgetExceededError, chat_completion
from ..schemas.opportunity import LinkageStatus, OpportunitySetup, SetupDirection
from ..schemas.receipts import EvidenceReceipt

_BANNED_BOILERPLATE_RE = re.compile(
    r"\b(?:crypto\s+is\s+(?:highly\s+)?volatile|do\s+your\s+own\s+research|dyor|not\s+financial\s+advice|"
    r"always\s+manage\s+(?:your\s+)?risk|market\s+conditions\s+could\s+change|past\s+performance\s+is\s+not)\b",
    re.IGNORECASE,
)


def build_deterministic_bear_risk(setup: OpportunitySetup) -> str:
    """Zero-LLM fail-closed Bear counter-thesis citing ONLY verified setup metrics & receipt IDs."""
    rid = setup.receipt_ids[0]
    m = setup.metrics
    reasons: list[str] = []

    if setup.linkage_status == LinkageStatus.PERP_ONLY_UNLINKED:
        reasons.append(
            f"Perp-only unlinked asset: on-chain tokenomics/admin controls are unverified; signal relies solely on perp positioning [{rid}]."
        )
    if setup.traps_detected:
        reasons.append(f"Forensic trap flags active ({', '.join(setup.traps_detected[:2])}) [{rid}].")

    if "hl_funding_8h_bps" in m:
        f_bps = m["hl_funding_8h_bps"]
        if setup.direction == SetupDirection.LONG:
            reasons.append(
                f"Crowded positioning unwind risk: 8h funding sits at {f_bps} bps and whale books can flip intraday without warning [{rid}]."
            )
        else:
            reasons.append(
                f"Short-squeeze blow-off risk: elevated {f_bps} bps funding can stay extreme during momentum squeezes before mean-reverting [{rid}]."
            )
    elif "fees_7d_usd" in m:
        fees_fmt = f"{Decimal(m['fees_7d_usd']):,.2f}"
        reasons.append(
            f"Temporary fee spike risk: ${fees_fmt} in 7d fees can revert sharply if incentive farming or one-off volatility fades [{rid}]."
        )
    elif "catalyst_type" in m:
        reasons.append(
            f"Governance execution lag: {m['catalyst_type'].replace('_', ' ')} proposals frequently stall on quorum, delegate pushback, or timelock delays [{rid}]."
        )

    if not reasons:
        reasons.append(f"Liquidity and execution risk: {setup.invalidation.condition} [{rid}].")

    return " ".join(reasons[:2])[:420]


async def run_blind_bear_check(
    setup: OpportunitySetup,
    *,
    receipt_store: dict[str, EvidenceReceipt],
    use_llm: bool = True,
) -> tuple[str, bool]:
    """Run 1-pass Structured-Citation Blind Bear counter-thesis under Universal Gate D2.

    Returns `(bear_risk_text, passed_gate_d2)`.
    """
    deterministic = build_deterministic_bear_risk(setup)
    now = datetime.now(timezone.utc)
    if not use_llm:
        lint = lint_markdown_output(deterministic, receipt_store, now=now)
        return deterministic, lint.passed

    linked_receipts = [receipt_store[r] for r in setup.receipt_ids if r in receipt_store]
    catalog = build_receipt_metric_catalog(linked_receipts) if linked_receipts else "(no verified receipt metrics)"
    system_prompt = (
        "You are a ruthless Blind Bear short-seller reviewing a proposed crypto trade setup. "
        "Return ONLY valid JSON matching:\n"
        '{"claims": [{"claim": "<concise risk mechanism WITHOUT typing raw $, %, or bps numbers>", '
        '"citations": [{"receipt_id": "E-xxxxxxxxxxxx", "metric_key": "<exact key from catalog>", "label": "<short label>"}]}]}\n'
        "RULES:\n"
        "1. Emit 1 or 2 concrete counter-thesis claims (total under 50 words).\n"
        "2. Do NOT type raw dollar amounts, percentages, or bps figures in `claim`; pass exact `receipt_id` + `metric_key` in `citations` so the renderer injects verified numbers verbatim.\n"
        "3. NEVER write generic disclaimers like 'crypto is volatile', 'market conditions could change', 'DYOR', or 'manage risk'.\n"
        "4. Focus on structural flaws: whale exit liquidity, temporary fee-spike decay, funding blow-offs, unverified contracts, or governance defeat."
    )
    user_prompt = (
        f"Asset: {setup.display_name} ({setup.asset_symbol})\n"
        f"Proposed Direction: {setup.direction.value} | Horizon: {setup.horizon.value}\n"
        f"Linkage: {setup.linkage_status.value}\n"
        f"Thesis: {setup.why_now}\n"
        f"Invalidation: {setup.invalidation.condition}\n"
        f"Known Traps: {', '.join(setup.traps_detected) if setup.traps_detected else 'none'}\n"
        f"Verified Receipt Metric Catalog:\n{catalog}\n\n"
        "Return JSON now:"
    )

    try:
        resp = await chat_completion(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.1,
            max_tokens=260,
        )
        # Classify response once: rejected structured JSON MUST NOT fall through to Markdown fallback
        if looks_like_structured_json(resp.content):
            structured_txt, structured_lint = parse_and_render_structured_bear(
                resp.content, receipt_store, now=now, max_chars=460
            )
            if (
                structured_txt
                and structured_lint.passed
                and len(structured_txt) >= 25
                and not _BANNED_BOILERPLATE_RE.search(structured_txt)
            ):
                return structured_txt, True
        else:
            # Backward-compatible plain prose fallback: enforce char budget BEFORE Gate D2 lint (zero post-lint slicing)
            candidate = " ".join(strip_llm_wrappers(resp.content).split())
            if (
                candidate
                and 25 <= len(candidate) <= 460
                and not _BANNED_BOILERPLATE_RE.search(candidate)
            ):
                lint = lint_markdown_output(candidate, receipt_store, now=now)
                if lint.passed:
                    return candidate, True
    except (BudgetExceededError, RuntimeError, Exception):
        pass

    lint_fb = lint_markdown_output(deterministic, receipt_store, now=now)
    return deterministic, lint_fb.passed
