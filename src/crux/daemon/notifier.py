"""Telegram & Discord <=120-word Delta Brief Notifier (CRUX-13, Gate V6.4)."""

from __future__ import annotations

import asyncio
import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from ..gates.citation_linter import lint_markdown_output
from ..llm import load_local_env
from ..schemas.opportunity import OpportunitySetup
from ..schemas.receipts import EvidenceReceipt
from ..security.ssrf import safe_http_post
from ..storage.bitemporal import BiTemporalStore

MAX_DAILY_OPPORTUNITY_ALERTS = 3
MIN_INSTANT_ALERT_SCORE = Decimal("80")
TOKEN_ALERT_COOLDOWN_HOURS = 24
_OPP_ALERT_LOCK = asyncio.Lock()


@dataclass(frozen=True)
class AlertDeliveryResult:
    alert_id: str
    channels_sent: list[str]
    dry_run: bool
    word_count: int
    brief_text: str
    suppressed_reason: str | None = None


def _make_alert_id(protocol_slug: str, domain: str, brief_text: str) -> str:
    h = hashlib.sha256(f"{protocol_slug}:{domain}:{brief_text}".encode()).hexdigest()[:12]
    return f"ALT-{h}"


async def deliver_delta_brief(
    *,
    protocol_slug: str,
    domain: str,
    brief_text: str,
    receipt_ids: list[str],
    store: BiTemporalStore,
    dry_run: bool = False,
    reply_markup: dict[str, Any] | None = None,
) -> AlertDeliveryResult:
    """Deliver a Gate-D2-verified <=120-word Delta Brief via Telegram/Discord and log in alert_log."""
    load_local_env()
    words = brief_text.split()
    if len(words) > 120:
        raise ValueError(f"Delta Brief exceeded 120-word cap ({len(words)} words)")

    alert_id = _make_alert_id(protocol_slug, domain, brief_text)
    sent: list[str] = []

    if not dry_run:
        tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        tg_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if tg_token and tg_chat:
            tg_payload: dict[str, Any] = {
                "chat_id": tg_chat,
                "text": brief_text,
                "disable_web_page_preview": True,
            }
            if reply_markup:
                tg_payload["reply_markup"] = reply_markup
            resp = await safe_http_post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                allow_hosts={"api.telegram.org"},
                json_body=tg_payload,
                timeout_s=15.0,
            )
            if resp.status_code == 200:
                sent.append("telegram")

        dc_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        if dc_url:
            dc_host = (urlparse(dc_url).hostname or "").lower()
            if dc_host in {"discord.com", "discordapp.com"}:
                resp = await safe_http_post(
                    dc_url,
                    allow_hosts={"discord.com", "discordapp.com"},
                    json_body={"content": brief_text},
                    timeout_s=15.0,
                )
                if 200 <= resp.status_code < 300:
                    sent.append("discord")

    channel_label = ",".join(sent) if sent else ("dry_run" if dry_run else "console_only")
    store.record_alert(
        alert_id=alert_id,
        protocol_slug=protocol_slug,
        domain=domain,
        channel=channel_label,
        brief_text=brief_text,
        receipt_ids=receipt_ids,
        emitted_at_utc=datetime.now(timezone.utc),
    )
    return AlertDeliveryResult(
        alert_id=alert_id,
        channels_sent=sent,
        dry_run=dry_run or not sent,
        word_count=len(words),
        brief_text=brief_text,
    )


def _truncate_preserving_citation(text: str, *, max_chars: int, fallback_rid: str) -> str:
    """Truncate text cleanly at word boundary and guarantee a valid trailing `[E-xxxxxxxxxxxx]` citation."""
    clean = " ".join(text.strip().split())
    tag = f"[{fallback_rid}]"
    if len(clean) <= max_chars:
        return clean if tag in clean else f"{clean} {tag}"
    budget = max(20, max_chars - len(tag) - 5)
    cut = clean[:budget].rsplit(" ", 1)[0].rstrip(" .;,[-")
    return f"{cut}... {tag}"


_ENGINE_LABELS: dict[str, str] = {
    "hl_whales": "Hyperliquid Whales",
    "fee_breakouts": "Fee Breakout",
    "gov_catalysts": "Governance Catalyst",
    "cex_flows": "CEX Flow",
    "multi_engine": "Multi-Engine Confluence",
}


def build_opportunity_inline_keyboard(setup: OpportunitySetup) -> dict[str, Any]:
    """Build Telegram inline keyboard buttons for 1-tap Paper $1K, Bear Deep-Dive, and 24h Snooze (CRUX-30)."""
    sid = setup.setup_id[:48]
    sym = setup.asset_symbol.strip().upper()[:24]
    row: list[dict[str, Any]] = [
        {"text": "✅ Paper $1K", "callback_data": f"cb:paper:{sid}"},
        {"text": "🔍 Bear Deep-Dive", "callback_data": f"cb:bear:{sid}"},
        {"text": "🔕 Snooze 24h", "callback_data": f"cb:snooze:{sym}"},
    ]
    return {"inline_keyboard": [row]}


def format_opportunity_alert_brief(setup: OpportunitySetup) -> str:
    """Format a plain-English, Gate-D2-safe <=120-word Telegram Setup Card ping."""
    rid = setup.receipt_ids[0]
    px = f"${setup.reference_price_usd} [{rid}]" if setup.reference_price_usd is not None else "n/a"
    link = next(iter(setup.venue_links.values()), "")
    eng_lbl = _ENGINE_LABELS.get(setup.primary_engine.value, setup.primary_engine.value)
    icon = "🟢" if "LONG" in setup.direction.value else ("🔴" if "SHORT" in setup.direction.value else "🟡")
    why = _truncate_preserving_citation(setup.why_now, max_chars=170, fallback_rid=rid)
    bear_src = setup.bear_risk or "Review invalidation trigger before sizing."
    bear = _truncate_preserving_citation(bear_src, max_chars=150, fallback_rid=rid)
    inv = _truncate_preserving_citation(setup.invalidation.condition, max_chars=110, fallback_rid=rid)
    lines = [
        f"{icon} CRUX SETUP — {setup.asset_symbol} ({setup.direction.value})",
        f"Score: {setup.score}/100 · Horizon: {setup.horizon.value} · Signal: {eng_lbl}",
        f"Ref Price: {px}",
        f"Why now: {why}",
        f"Main risk: {bear}",
        f"Exit / Invalidation: {inv}",
    ]
    if link:
        lines.append(f"Trade / Chart: {link}")
    # Trim optional lines cleanly if total words > 118 without ever splitting citation tags or losing newlines
    while len("\n".join(lines).split()) > 118 and len(lines) > 3:
        lines.pop()
    return "\n".join(lines)


async def deliver_opportunity_alert(
    *,
    setup: OpportunitySetup,
    store: BiTemporalStore,
    receipt_store: dict[str, EvidenceReceipt] | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> AlertDeliveryResult:
    """Deliver instant Telegram ping ONLY for Score >= 80, Gate D2 verified, 3/day cap + 24h cooldown."""
    ref_now = now or datetime.now(timezone.utc)
    day_utc = ref_now.strftime("%Y-%m-%d")
    brief_text = format_opportunity_alert_brief(setup)
    alert_id = _make_alert_id(setup.asset_symbol, "opportunity_alert", setup.setup_id)

    if setup.score < MIN_INSTANT_ALERT_SCORE:
        return AlertDeliveryResult(
            alert_id=alert_id,
            channels_sent=[],
            dry_run=True,
            word_count=len(brief_text.split()),
            brief_text=brief_text,
            suppressed_reason=f"score_below_80:{setup.score}",
        )

    # Mandatory Universal Gate D2 fail-closed check on final formatted alert text before any external send
    if not setup.bear_gate_d2_passed:
        return AlertDeliveryResult(
            alert_id=alert_id,
            channels_sent=[],
            dry_run=True,
            word_count=len(brief_text.split()),
            brief_text=brief_text,
            suppressed_reason="gate_d2_bear_not_verified",
        )
    if receipt_store is not None:
        lint = lint_markdown_output(brief_text, receipt_store, now=ref_now)
        if not lint.passed:
            return AlertDeliveryResult(
                alert_id=alert_id,
                channels_sent=[],
                dry_run=True,
                word_count=len(brief_text.split()),
                brief_text=brief_text,
                suppressed_reason=f"gate_d2_failed:{lint.violations[0].code}",
            )

    # Atomic check-and-record under async lock; live sends exclude dry-run/console_only from cap & cooldown
    async with _OPP_ALERT_LOCK:
        sent_today = store.count_opportunity_alerts_today(day_utc=day_utc, include_dry_run=dry_run)
        if sent_today >= MAX_DAILY_OPPORTUNITY_ALERTS:
            return AlertDeliveryResult(
                alert_id=alert_id,
                channels_sent=[],
                dry_run=True,
                word_count=len(brief_text.split()),
                brief_text=brief_text,
                suppressed_reason=f"daily_cap_reached:{sent_today}/{MAX_DAILY_OPPORTUNITY_ALERTS}",
            )

        if store.has_recent_token_opportunity_alert(
            setup.asset_symbol,
            hours=TOKEN_ALERT_COOLDOWN_HOURS,
            now=ref_now,
            include_dry_run=dry_run,
        ):
            return AlertDeliveryResult(
                alert_id=alert_id,
                channels_sent=[],
                dry_run=True,
                word_count=len(brief_text.split()),
                brief_text=brief_text,
                suppressed_reason=f"token_24h_cooldown:{setup.asset_symbol}",
            )

        return await deliver_delta_brief(
            protocol_slug=setup.asset_symbol.upper(),
            domain="opportunity_alert",
            brief_text=brief_text,
            receipt_ids=list(setup.receipt_ids),
            store=store,
            dry_run=dry_run,
            reply_markup=build_opportunity_inline_keyboard(setup),
        )
