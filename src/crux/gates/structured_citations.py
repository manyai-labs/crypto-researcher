"""Structured-Citation LLM Pipeline (CRUX-34) — Zero Numeric Drift & Zero Boilerplate Degradation.

Instead of asking LLMs to copy raw dollar/percentage/bps numbers verbatim into free-form prose
(where rounding or formatting slips fail Universal Gate D1/D2), the LLM emits strict typed JSON
containing conceptual claims plus `(receipt_id, metric_key)` references.

Deterministic Python code then looks up every exact `Decimal` metric directly from the frozen
`EvidenceReceipt.extracted_metrics` store, formats it with 0.000% numeric drift, appends exact
`[E-xxxxxxxxxxxx]` tags (plus `[UNVERIFIED]` for UNVERIFIED receipts), and verifies the final
rendered output through `lint_markdown_output` fail-closed.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from .citation_linter import LintResult, lint_markdown_output

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_RECEIPT_ID_RE = re.compile(r"^E-[a-f0-9]{12}$")


class MetricCitation(BaseModel):
    """Typed pointer to a single verified metric inside a frozen EvidenceReceipt."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    receipt_id: str = Field(..., min_length=14, max_length=16)
    metric_key: str = Field(..., min_length=1, max_length=96)
    label: str = Field(default="", max_length=64)


class StructuredClaim(BaseModel):
    """Single analytical claim backed by 1+ typed receipt metric references."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim: str = Field(..., min_length=12, max_length=320)
    citations: list[MetricCitation] = Field(default_factory=list, max_length=4)


class StructuredBearOutput(BaseModel):
    """Structured JSON contract for 1-pass Blind Bear counter-thesis (`bear_check.py`)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claims: list[StructuredClaim] = Field(..., min_length=1, max_length=2)


class StructuredBenchOutput(BaseModel):
    """Structured JSON contract for Blind Blue / Red Court benches (`crux_court.py`)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claims: list[StructuredClaim] = Field(..., min_length=1, max_length=5)


class StructuredJudgeOutput(BaseModel):
    """Structured JSON contract for Cross-Model Judge verdict (`crux_court.py`)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    consensus_facts: list[StructuredClaim] = Field(..., min_length=1, max_length=5)
    unresolved_cruxes: list[StructuredClaim] = Field(default_factory=list, max_length=3)
    falsifiable_watch: list[StructuredClaim] = Field(default_factory=list, max_length=4)


def strip_llm_wrappers(raw: str) -> str:
    """Strip `<think>...</think>` reasoning blocks and outer whitespace."""
    return _THINK_RE.sub("", raw or "").strip()


def extract_json_object(raw: str) -> dict[str, Any] | None:
    """Robustly extract the first valid JSON object from an LLM response (handles think blocks & fences)."""
    cleaned = strip_llm_wrappers(raw)
    if not cleaned:
        return None
    fenced = _CODE_FENCE_RE.search(cleaned)
    candidates = [fenced.group(1).strip()] if fenced else []
    candidates.append(cleaned)
    decoder = json.JSONDecoder()
    for text in candidates:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        # Scan for first `{` and decode a single top-level JSON object
        start = text.find("{")
        while start != -1:
            try:
                obj, _ = decoder.raw_decode(text, start)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
            start = text.find("{", start + 1)
    return None


def _humanize_metric_key(metric_key: str) -> str:
    label = metric_key.replace("_usd", "").replace("_bps", "").replace("_pct", "").replace("_", " ").strip()
    return label or metric_key


def format_verified_metric_value(metric_key: str, raw_value: str) -> str:
    """Format a receipt's stored value with exact Decimal fidelity (0.000% drift against Gate D2)."""
    key_l = metric_key.strip().lower()
    raw_s = str(raw_value).strip()
    try:
        dec = Decimal(raw_s)
        if not dec.is_finite():
            return raw_s
    except InvalidOperation:
        return raw_s

    if key_l.endswith("_usd") or key_l in {"mark_price", "reference_price", "price"}:
        abs_d = abs(dec)
        sign = "-" if dec < 0 else ""
        if abs_d >= Decimal("1"):
            return f"{sign}${abs_d:,.2f}"
        # Preserve exact significant digits for sub-dollar token prices to stay within 0.5% tolerance
        plain = format(abs_d.normalize(), "f")
        return f"{sign}${plain}"
    if key_l.endswith("_bps"):
        return f"{dec} bps"
    if key_l.endswith("_pct"):
        return f"{dec}%"
    return raw_s


def render_structured_claim(
    claim: StructuredClaim,
    receipt_store: dict[str, EvidenceReceipt],
    *,
    now: datetime | None = None,
) -> tuple[str | None, bool]:
    """Deterministically resolve citations from `receipt_store` and render one exact line.

    Returns `(rendered_line_or_None, has_verified_citation)`.
    Rejects claims that reference unknown receipts, unknown metric keys, or stale VERIFIED receipts.
    """
    ref_now = now or datetime.now(timezone.utc)
    text = " ".join(claim.claim.strip().split())
    if not text:
        return None, False

    rendered_chunks: list[str] = []
    used_rids: list[str] = []
    any_unverified = False
    has_verified = False

    for cite in claim.citations:
        rid = cite.receipt_id.strip().strip("[]")
        if not _RECEIPT_ID_RE.match(rid):
            return None, False
        rcpt = receipt_store.get(rid)
        if rcpt is None:
            return None, False
        if rcpt.status == EvidenceStatus.UNVERIFIED:
            any_unverified = True
            if rid not in used_rids:
                used_rids.append(rid)
            continue
        if not rcpt.is_fresh(now=ref_now):
            return None, False
        key = cite.metric_key.strip()
        if key not in rcpt.extracted_metrics:
            return None, False
        formatted = format_verified_metric_value(key, rcpt.extracted_metrics[key])
        label = cite.label.strip() or _humanize_metric_key(key)
        rendered_chunks.append(f"{label} {formatted} [{rid}]")
        has_verified = True
        if rid not in used_rids:
            used_rids.append(rid)

    # Trim trailing punctuation cleanly before attaching verified evidence clause
    base = text.rstrip(". ")
    if rendered_chunks:
        line = f"{base} ({'; '.join(rendered_chunks)})."
    elif used_rids:
        tags = " ".join(f"[{r}]" for r in used_rids)
        line = f"{base} {tags}."
    else:
        line = f"{base}."

    if any_unverified and "[UNVERIFIED]" not in line:
        line = f"[UNVERIFIED] {line}"

    return line, has_verified


def build_receipt_metric_catalog(receipts: list[EvidenceReceipt], *, max_metrics_per_receipt: int = 12) -> str:
    """Format available `(receipt_id, metric_key)` inventory for structured JSON LLM prompts."""
    lines: list[str] = []
    for r in receipts:
        if r.status == EvidenceStatus.UNVERIFIED:
            lines.append(f"- {r.receipt_id} [UNVERIFIED] ({r.verifier_name}): {r.failure_reason or 'unverified'}")
            continue
        keys = sorted(r.extracted_metrics.keys())[:max_metrics_per_receipt]
        pairs = ", ".join(f"{k}={r.extracted_metrics[k]}" for k in keys)
        lines.append(f"- {r.receipt_id} [VERIFIED] ({r.verifier_name}): {pairs}")
    return "\n".join(lines)


def parse_and_render_structured_bear(
    raw_llm_output: str,
    receipt_store: dict[str, EvidenceReceipt],
    *,
    now: datetime | None = None,
) -> tuple[str | None, LintResult]:
    """Parse `StructuredBearOutput` JSON, resolve exact Decimal metrics, and verify with Gate D2."""
    ref_now = now or datetime.now(timezone.utc)
    obj = extract_json_object(raw_llm_output)
    if obj is None:
        return None, LintResult(passed=False)
    try:
        parsed = StructuredBearOutput.model_validate(obj)
    except ValidationError:
        return None, LintResult(passed=False)

    rendered_lines: list[str] = []
    for claim in parsed.claims:
        line, _ = render_structured_claim(claim, receipt_store, now=ref_now)
        if line is None:
            return None, LintResult(passed=False)
        rendered_lines.append(line)

    candidate = " ".join(rendered_lines)[:460]
    lint = lint_markdown_output(candidate, receipt_store, now=ref_now)
    if not lint.passed or not candidate:
        return None, lint
    return candidate, lint


def parse_and_render_structured_bench(
    raw_llm_output: str,
    *,
    heading: str,
    receipt_store: dict[str, EvidenceReceipt],
    now: datetime | None = None,
) -> tuple[str | None, LintResult]:
    """Parse `StructuredBenchOutput` JSON for Blind Blue/Red Benches and verify with Gate D1."""
    ref_now = now or datetime.now(timezone.utc)
    obj = extract_json_object(raw_llm_output)
    if obj is None:
        return None, LintResult(passed=False)
    try:
        parsed = StructuredBenchOutput.model_validate(obj)
    except ValidationError:
        return None, LintResult(passed=False)

    bullets: list[str] = []
    for claim in parsed.claims:
        line, _ = render_structured_claim(claim, receipt_store, now=ref_now)
        if line is None:
            continue
        bullets.append(f"- {line}")

    if not bullets:
        return None, LintResult(passed=False)
    rendered = f"### {heading}\n" + "\n".join(bullets)
    lint = lint_markdown_output(rendered, receipt_store, now=ref_now)
    if not lint.passed:
        return None, lint
    return rendered, lint


def parse_and_render_structured_judge(
    raw_llm_output: str,
    *,
    receipt_store: dict[str, EvidenceReceipt],
    now: datetime | None = None,
) -> tuple[str | None, LintResult]:
    """Parse `StructuredJudgeOutput` JSON and render exact 3-section Markdown verified by Gate D2."""
    ref_now = now or datetime.now(timezone.utc)
    obj = extract_json_object(raw_llm_output)
    if obj is None:
        return None, LintResult(passed=False)
    try:
        parsed = StructuredJudgeOutput.model_validate(obj)
    except ValidationError:
        return None, LintResult(passed=False)

    def _render_section(items: list[StructuredClaim]) -> list[str]:
        out: list[str] = []
        for item in items:
            line, _ = render_structured_claim(item, receipt_store, now=ref_now)
            if line is not None:
                out.append(f"- {line}")
        return out

    consensus = _render_section(parsed.consensus_facts)
    if not consensus:
        return None, LintResult(passed=False)
    cruxes = _render_section(parsed.unresolved_cruxes)
    watch = _render_section(parsed.falsifiable_watch)

    sections = [
        "### Consensus Verified Facts",
        *consensus,
        "",
        "### Unresolved Empirical Cruxes (Disagree-or-Commit)",
        *(cruxes if cruxes else ["- No unresolved material empirical divergence beyond cited receipts."]),
        "",
        "### Falsifiable 30-Day Resolution Watch",
        *(watch if watch else ["- Monitor verified on-chain and market receipts over the next 30-day window."]),
    ]
    rendered = "\n".join(sections).strip()
    lint = lint_markdown_output(rendered, receipt_store, now=ref_now)
    if not lint.passed:
        return None, lint
    return rendered, lint
