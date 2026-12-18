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
from .citation_linter import _METRIC_RE, LintResult, lint_markdown_output

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_RECEIPT_ID_RE = re.compile(r"^E-[a-f0-9]{12}$")
_INLINE_TAG_RE = re.compile(r"\[(?:UNVERIFIED|E-[a-f0-9]{12})\]", re.IGNORECASE)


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

    claims: list[StructuredClaim] = Field(..., min_length=1, max_length=4)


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


def looks_like_structured_json(raw: str) -> bool:
    """Detect whether an LLM response was intended as structured JSON (including fenced or malformed JSON).

    Used to guarantee rejected structured JSON NEVER falls through into the free-form Markdown fallback.
    """
    cleaned = strip_llm_wrappers(raw)
    if not cleaned:
        return False
    if cleaned.startswith("{") or cleaned.startswith("```"):
        return True
    if _CODE_FENCE_RE.search(cleaned) is not None:
        return True
    return extract_json_object(cleaned) is not None


def _humanize_metric_key(metric_key: str) -> str:
    label = metric_key.replace("_usd", "").replace("_bps", "").replace("_pct", "").replace("_", " ").strip()
    return label or metric_key


def _contains_forbidden_prose_tokens(text: str) -> bool:
    """Fail-closed guard: reject raw metrics, `[UNVERIFIED]`, `[E-...]`, code fences, or Markdown headings in free text."""
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("#") or "```" in stripped:
        return True
    if _INLINE_TAG_RE.search(stripped) is not None:
        return True
    if _METRIC_RE.search(stripped) is not None:
        return True
    return False


def format_verified_metric_value(metric_key: str, raw_value: str) -> str:
    """Format a receipt's stored value with exact Decimal fidelity (0.000% drift, zero silent rounding)."""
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
        plain = format(abs_d.normalize(), "f")
        if "." in plain:
            int_part, frac_part = plain.split(".", 1)
        else:
            int_part, frac_part = plain, ""
        grouped_int = f"{int(int_part):,}"
        if abs_d >= Decimal("1"):
            if len(frac_part) < 2:
                frac_part = frac_part.ljust(2, "0")
            return f"{sign}${grouped_int}.{frac_part}"
        return f"{sign}${grouped_int}.{frac_part}" if frac_part else f"{sign}${grouped_int}.00"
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
    Fail-closed guards:
    - Rejects `claim` or `label` containing raw metrics (`$`, `%`, `bps`), `[UNVERIFIED]`, `[E-...]`, `#`, or fences.
    - Rejects unknown `receipt_id`, unknown `metric_key`, or stale VERIFIED receipts.
    - Preserves unverified `[E-...]` tags alongside verified metric citations in mixed-citation claims.
    """
    ref_now = now or datetime.now(timezone.utc)
    text = " ".join(claim.claim.strip().split())
    if _contains_forbidden_prose_tokens(text):
        return None, False

    rendered_chunks: list[str] = []
    unverified_rids: list[str] = []
    has_verified = False

    for cite in claim.citations:
        rid = cite.receipt_id.strip().strip("[]")
        if not _RECEIPT_ID_RE.match(rid):
            return None, False
        rcpt = receipt_store.get(rid)
        if rcpt is None:
            return None, False
        if rcpt.status == EvidenceStatus.UNVERIFIED:
            if rid not in unverified_rids:
                unverified_rids.append(rid)
            continue
        if not rcpt.is_fresh(now=ref_now):
            return None, False
        key = cite.metric_key.strip()
        if key not in rcpt.extracted_metrics:
            return None, False
        raw_label = " ".join(cite.label.strip().split())
        if raw_label and _contains_forbidden_prose_tokens(raw_label):
            return None, False
        formatted = format_verified_metric_value(key, rcpt.extracted_metrics[key])
        label = raw_label or _humanize_metric_key(key)
        rendered_chunks.append(f"{label} {formatted} [{rid}]")
        has_verified = True

    base = text.rstrip(". ")
    unv_tags = " ".join(f"[{r}]" for r in unverified_rids)
    if rendered_chunks and unv_tags:
        line = f"{base} ({'; '.join(rendered_chunks)}; {unv_tags})."
    elif rendered_chunks:
        line = f"{base} ({'; '.join(rendered_chunks)})."
    elif unv_tags:
        line = f"{base} {unv_tags}."
    else:
        line = f"{base}."

    if unverified_rids:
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
    max_chars: int = 460,
) -> tuple[str | None, LintResult]:
    """Parse `StructuredBearOutput` JSON, resolve exact Decimal metrics, enforce whole-claim char budget, and lint."""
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

    # Whole-claim length budget — NEVER slice mid-claim or mid-citation
    if not rendered_lines or len(rendered_lines[0]) > max_chars:
        return None, LintResult(passed=False)
    assembled = rendered_lines[0]
    for extra in rendered_lines[1:]:
        candidate_join = f"{assembled} {extra}"
        if len(candidate_join) <= max_chars:
            assembled = candidate_join

    lint = lint_markdown_output(assembled, receipt_store, now=ref_now)
    if not lint.passed:
        return None, lint
    return assembled, lint


def parse_and_render_structured_bench(
    raw_llm_output: str,
    *,
    heading: str,
    receipt_store: dict[str, EvidenceReceipt],
    now: datetime | None = None,
) -> tuple[str | None, LintResult]:
    """Parse `StructuredBenchOutput` JSON for Blind Blue/Red Benches and verify fail-closed with Gate D1."""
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
            return None, LintResult(passed=False)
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
    """Parse `StructuredJudgeOutput` JSON and render exact 3-section Markdown verified fail-closed by Gate D2.

    Enforces:
    - Every `consensus_facts` item MUST carry at least one fresh VERIFIED receipt citation.
    - Any rejected claim in any section fails the entire structured parse (triggering Judge retry).
    - Intentionally empty `unresolved_cruxes` emits non-bulleted prose so downstream parsers never emit fake cruxes.
    """
    ref_now = now or datetime.now(timezone.utc)
    obj = extract_json_object(raw_llm_output)
    if obj is None:
        return None, LintResult(passed=False)
    try:
        parsed = StructuredJudgeOutput.model_validate(obj)
    except ValidationError:
        return None, LintResult(passed=False)

    def _render_section(items: list[StructuredClaim], *, require_verified: bool = False) -> list[str] | None:
        out: list[str] = []
        for item in items:
            line, has_verified = render_structured_claim(item, receipt_store, now=ref_now)
            if line is None:
                return None
            if require_verified and not has_verified:
                return None
            out.append(f"- {line}")
        return out

    consensus = _render_section(parsed.consensus_facts, require_verified=True)
    cruxes = _render_section(parsed.unresolved_cruxes, require_verified=False)
    watch = _render_section(parsed.falsifiable_watch, require_verified=False)
    if consensus is None or cruxes is None or watch is None or not consensus:
        return None, LintResult(passed=False)

    sections = [
        "### Consensus Verified Facts",
        *consensus,
        "",
        "### Unresolved Empirical Cruxes (Disagree-or-Commit)",
        *(cruxes if cruxes else ["None identified beyond cited receipts."]),
        "",
        "### Falsifiable 30-Day Resolution Watch",
        *(watch if watch else ["Monitor verified on-chain and market receipts over the next 30-day window."]),
    ]
    rendered = "\n".join(sections).strip()
    lint = lint_markdown_output(rendered, receipt_store, now=ref_now)
    if not lint.passed:
        return None, lint
    return rendered, lint
