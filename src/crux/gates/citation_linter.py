"""Universal Gate D (D1 Pre-Judge & D2 Universal Output/Commit Linter — Gates V1.1, V1.3).

Non-LLM fail-closed linter gating BOTH FastPath (wiki patches/alerts) AND DeepPath (audits/courts).
Every numeric metric in prose MUST cite a fresh EvidenceReceipt (`[E-<12hex>]`) whose stored
Decimal value matches within +-0.5%, and any reference to an UNVERIFIED receipt MUST emit `[UNVERIFIED]`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from ..schemas.receipts import EvidenceReceipt, EvidenceStatus

# Matches dollar figures ($1.48B, -$20.00, $3,850,000.00), percentages (18.4% — excluding ±2% / +-2% band labels), or bps (94.2 bps)
_METRIC_RE = re.compile(
    r"(?P<full>"
    r"(?P<dollar>(?<![0-9A-Za-z])(?:(?<!\+)-)?\$\s*[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[KMBTkmbt])?)"
    r"|(?P<pct>(?<!\+-)(?<!±)(?<![0-9A-Za-z])(?:(?<!\+)-)?[0-9][0-9,]*(?:\.[0-9]+)?\s*%)"
    r"|(?P<bps>(?<![0-9A-Za-z])(?:(?<!\+)-)?[0-9][0-9,]*(?:\.[0-9]+)?\s*bps\b)"
    r")"
)
_RECEIPT_TAG_RE = re.compile(r"\[(E-[a-f0-9]{12})\]")
_SUFFIX_MULT = {
    "k": Decimal("1000"),
    "m": Decimal("1000000"),
    "b": Decimal("1000000000"),
    "t": Decimal("1000000000000"),
}


@dataclass(frozen=True)
class LintViolation:
    line_no: int
    code: str
    message: str


@dataclass
class LintResult:
    passed: bool
    violations: list[LintViolation] = field(default_factory=list)
    checked_metrics: int = 0
    checked_citations: int = 0


def _parse_prose_number(token: str) -> Decimal | None:
    cleaned = token.strip().replace(",", "").replace("$", "").replace("%", "")
    cleaned = re.sub(r"\s*bps$", "", cleaned, flags=re.IGNORECASE).strip()
    if not cleaned:
        return None
    mult = Decimal("1")
    if cleaned[-1].lower() in _SUFFIX_MULT:
        mult = _SUFFIX_MULT[cleaned[-1].lower()]
        cleaned = cleaned[:-1].strip()
    try:
        return Decimal(cleaned) * mult
    except InvalidOperation:
        return None


def _matches_any_receipt_metric(value: Decimal, receipts: list[EvidenceReceipt], tol: Decimal = Decimal("0.005")) -> bool:
    for r in receipts:
        for raw_val in r.extracted_metrics.values():
            try:
                rv = Decimal(raw_val)
            except InvalidOperation:
                continue
            # Direct match or ratio-to-percentage match (e.g. 0.42 vs 42%)
            for candidate in (rv, rv * Decimal("100")):
                if candidate == 0 and value == 0:
                    return True
                if candidate != 0 and abs(value - candidate) / abs(candidate) <= tol:
                    return True
    return False


def lint_markdown_output(
    markdown: str,
    receipt_store: dict[str, EvidenceReceipt],
    *,
    now: datetime | None = None,
    tolerance: Decimal = Decimal("0.005"),
) -> LintResult:
    """Fail-closed Universal Gate D verification across every line of draft markdown."""
    violations: list[LintViolation] = []
    checked_metrics = 0
    checked_citations = 0

    for idx, line in enumerate(markdown.splitlines(), start=1):
        stripped = line.strip()
        # Skip headings, code fence markers, and markdown table separators
        if not stripped or stripped.startswith("#") or stripped.startswith("```") or set(stripped) <= {"|", "-", ":", " "}:
            continue

        tags = _RECEIPT_TAG_RE.findall(line)
        resolved: list[EvidenceReceipt] = []
        for rid in tags:
            checked_citations += 1
            rcpt = receipt_store.get(rid)
            if rcpt is None:
                violations.append(LintViolation(idx, "UNKNOWN_RECEIPT", f"Citation [{rid}] not found in receipt store"))
                continue
            if rcpt.status == EvidenceStatus.UNVERIFIED:
                if "[UNVERIFIED]" not in line:
                    violations.append(
                        LintViolation(idx, "MISSING_UNVERIFIED_TAG", f"Line cites UNVERIFIED receipt [{rid}] without verbatim [UNVERIFIED]")
                    )
                continue
            if not rcpt.is_fresh(now=now):
                violations.append(
                    LintViolation(idx, "STALE_RECEIPT", f"Receipt [{rid}] exceeded freshness_ttl_sec ({rcpt.freshness_ttl_sec}s)")
                )
                continue
            resolved.append(rcpt)

        # Every numeric metric on the line must be backed by a fresh VERIFIED receipt (or marked [UNVERIFIED])
        for match in _METRIC_RE.finditer(line):
            checked_metrics += 1
            if "[UNVERIFIED]" in line:
                continue
            if not resolved:
                violations.append(
                    LintViolation(idx, "UNCITED_METRIC", f"Numeric metric {match.group('full')!r} has no fresh VERIFIED [E-...] citation")
                )
                continue
            val = _parse_prose_number(match.group("full"))
            if val is None or not _matches_any_receipt_metric(val, resolved, tol=tolerance):
                violations.append(
                    LintViolation(
                        idx,
                        "METRIC_DRIFT",
                        f"Metric {match.group('full')!r} deviates >{tolerance*100:.1f}% from cited receipts {[r.receipt_id for r in resolved]}",
                    )
                )

    return LintResult(
        passed=len(violations) == 0,
        violations=violations,
        checked_metrics=checked_metrics,
        checked_citations=checked_citations,
    )
