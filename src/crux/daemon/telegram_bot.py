"""Interactive Telegram Co-Pilot Callback & Command Handler (CRUX-30).

Hard Security Invariants:
- Fail-closed sender verification: only executes actions from the configured `TELEGRAM_CHAT_ID`.
- All monetary figures use exact Decimal formatting; zero floats.
- Supports both webhook dispatch (`POST /api/telegram/webhook`) and worker polling (`poll_telegram_updates_once`).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from ..gates.citation_linter import lint_markdown_output
from ..llm import load_local_env
from ..opportunities.charts import fetch_live_hl_mark_prices, parse_invalidation_price_decimal
from ..opportunities.paper_trader import auto_log_paper_trades, get_paper_size_usd
from ..opportunities.universe import make_canonical_asset_for_signal, to_decimal
from ..schemas.identity import CanonicalAsset
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus
from ..security.ssrf import safe_http_get, safe_http_post
from ..storage.bitemporal import BiTemporalStore, compute_trade_pnl_decimal

_SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest() if Path(__file__).exists() else "0" * 64


def _authorized_chat_id() -> str:
    load_local_env()
    return os.getenv("TELEGRAM_CHAT_ID", "").strip()


def _make_copilot_receipt(
    *,
    store: BiTemporalStore,
    slug: str,
    source_id: str,
    metrics: dict[str, str],
    now: datetime,
) -> EvidenceReceipt:
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_bytes = json.dumps({"source_id": source_id, "metrics": metrics}, sort_keys=True).encode("utf-8")
    rid, psha = EvidenceReceipt.make_receipt_id(raw_bytes, "telegram_bot.py", now_iso)
    asset = make_canonical_asset_for_signal(entry=None, fallback_slug=slug.lower(), chain_id="perp:hyperliquid")
    rcpt = EvidenceReceipt(
        receipt_id=rid,
        canonical_asset=asset,
        verifier_name="telegram_bot.py",
        script_sha256=_SCRIPT_SHA,
        source_id=source_id,
        block_or_bar_ts=now_iso,
        observed_at_utc=now,
        status=EvidenceStatus.VERIFIED,
        freshness_ttl_sec=3600,
        raw_payload_sha256=psha,
        extracted_metrics=metrics,
    )
    store.upsert_receipt(rcpt)
    return rcpt


def _hydrate_stored_receipts(store: BiTemporalStore, receipt_ids: list[str], *, now: datetime) -> dict[str, EvidenceReceipt]:
    """Load persisted EvidenceReceipts from SQLite for Gate D2 verification of cited setup critiques."""
    out: dict[str, EvidenceReceipt] = {}
    for rid in receipt_ids:
        row = store.get_receipt_by_id(rid)
        if not row:
            continue
        try:
            obs_dt = datetime.fromisoformat(str(row["observed_at_utc"]).replace("Z", "+00:00"))
            if obs_dt.tzinfo is None:
                obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            obs_dt = now
        # Respect Gate V1.3 maximum receipt TTL (7 days = 604800s)
        ttl_sec = 604800
        raw_metrics = row.get("extracted_metrics")
        extracted = {str(k): str(v) for k, v in raw_metrics.items()} if isinstance(raw_metrics, dict) else {}
        try:
            status = EvidenceStatus(str(row.get("status") or "VERIFIED"))
        except ValueError:
            status = EvidenceStatus.UNVERIFIED
        try:
            canonical = CanonicalAsset(
                protocol_slug=str(row.get("protocol_slug") or "unknown"),
                chain_id=str(row.get("chain_id") or "perp:hyperliquid"),
                token_address=str(row.get("token_address") or ""),
            )
        except Exception:
            canonical = make_canonical_asset_for_signal(
                entry=None,
                fallback_slug=str(row.get("protocol_slug") or "unknown"),
                chain_id="perp:hyperliquid",
            )
        out[rid] = EvidenceReceipt(
            receipt_id=rid,
            canonical_asset=canonical,
            verifier_name=str(row.get("verifier_name") or "unknown"),
            script_sha256=_SCRIPT_SHA,
            source_id=f"stored:{rid}",
            block_or_bar_ts=obs_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            observed_at_utc=obs_dt,
            status=status,
            freshness_ttl_sec=ttl_sec,
            raw_payload_sha256=str(row.get("raw_payload_sha256") or ("0" * 64)),
            extracted_metrics=extracted,
        )
    return out


async def _send_telegram_reply(
    chat_id: str,
    text: str,
    *,
    receipt_store: dict[str, EvidenceReceipt],
    now: datetime,
    dry_run: bool = False,
) -> tuple[bool, list[str]]:
    """Fail-closed Universal Gate D2 verified Telegram Co-Pilot sender."""
    lint = lint_markdown_output(text, receipt_store, now=now)
    if not lint.passed:
        return False, [f"L{v.line_no}:{v.code}:{v.message}" for v in lint.violations]
    if dry_run:
        return True, []
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not tg_token or not chat_id:
        return False, ["telegram_credentials_missing"]
    try:
        resp = await safe_http_post(
            f"https://api.telegram.org/bot{tg_token}/sendMessage",
            allow_hosts={"api.telegram.org"},
            json_body={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
            timeout_s=12.0,
        )
        return resp.status_code == 200, ([] if resp.status_code == 200 else [f"http_{resp.status_code}"])
    except Exception as exc:
        return False, [type(exc).__name__]


async def _answer_callback_query(callback_id: str, text: str, *, dry_run: bool = False) -> None:
    if dry_run or not callback_id:
        return
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not tg_token:
        return
    try:
        await safe_http_post(
            f"https://api.telegram.org/bot{tg_token}/answerCallbackQuery",
            allow_hosts={"api.telegram.org"},
            json_body={"callback_query_id": callback_id, "text": text[:190]},
            timeout_s=8.0,
        )
    except Exception:
        pass


async def _build_pnl_summary_text(
    store: BiTemporalStore, *, now: datetime
) -> tuple[str, dict[str, EvidenceReceipt]]:
    trades = store.list_journal_trades(status=None, limit=0)
    open_trades = [t for t in trades if t["status"] == "OPEN"]
    closed_trades = [t for t in trades if t["status"] == "CLOSED"]
    marks = await fetch_live_hl_mark_prices(use_cache=True) if open_trades else {}

    realized = Decimal("0.00")
    unrealized = Decimal("0.00")
    wins = 0
    for t in closed_trades:
        rp = to_decimal(t.get("realized_pnl_usd"))
        realized += rp
        if to_decimal(t.get("realized_pnl_pct")) > Decimal("0"):
            wins += 1
    for t in open_trades:
        if t.get("tp1_realized_usd") is not None:
            realized += to_decimal(t.get("tp1_realized_usd"))
        px = marks.get(str(t["asset_symbol"]).upper())
        if px and px > Decimal("0"):
            sz = to_decimal(t.get("remaining_size_usd") or t.get("size_usd"))
            _, u_usd = compute_trade_pnl_decimal(
                direction=str(t["direction"]),
                entry_price_usd=to_decimal(t["entry_price_usd"]),
                exit_or_mark_price_usd=px,
                size_usd=sz if sz > Decimal("0") else None,
            )
            if u_usd is not None:
                unrealized += u_usd

    realized_q = realized.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    unreal_q = unrealized.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    total_q = (realized_q + unreal_q).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    def _fmt(v: Decimal) -> str:
        s = "+" if v > Decimal("0") else ("-" if v < Decimal("0") else "")
        return f"{s}${abs(v):,.2f}"

    wr_dec = (
        ((Decimal(wins) / Decimal(len(closed_trades))) * Decimal("100")).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_EVEN
        )
        if closed_trades
        else None
    )
    wr = f"{wr_dec}%" if wr_dec is not None else "n/a"
    metrics: dict[str, str] = {
        "total_pnl_usd": str(total_q),
        "total_pnl_abs_usd": str(abs(total_q)),
        "realized_pnl_usd": str(realized_q),
        "realized_pnl_abs_usd": str(abs(realized_q)),
        "unrealized_pnl_usd": str(unreal_q),
        "unrealized_pnl_abs_usd": str(abs(unreal_q)),
        "closed_count": str(len(closed_trades)),
        "open_count": str(len(open_trades)),
        "wins_count": str(wins),
    }
    if wr_dec is not None:
        metrics["win_rate_pct"] = str(wr_dec)
    rcpt = _make_copilot_receipt(
        store=store,
        slug="journal",
        source_id="telegram_copilot:pnl",
        metrics=metrics,
        now=now,
    )
    text = (
        f"📊 CRUX JOURNAL PNL [{rcpt.receipt_id}]\n"
        f"Total Net: {_fmt(total_q)} [{rcpt.receipt_id}]\n"
        f"Realized (Closed): {_fmt(realized_q)} ({wins}/{len(closed_trades)} wins · {wr}) [{rcpt.receipt_id}]\n"
        f"Open Live: {_fmt(unreal_q)} ({len(open_trades)} open positions) [{rcpt.receipt_id}]"
    )
    return text, {rcpt.receipt_id: rcpt}


async def handle_telegram_update(
    update: dict[str, Any],
    *,
    store: BiTemporalStore,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process one Telegram callback_query or slash command strictly from the authorized chat ID."""
    ref_now = now or datetime.now(timezone.utc)
    auth_chat = _authorized_chat_id()
    if not auth_chat:
        return {"status": "ignored", "reason": "telegram_chat_id_not_configured"}

    # 1. Handle inline button callback_query (`cb:paper:<sid>`, `cb:bear:<sid>`, `cb:snooze:<sym>`)
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
        chat_id = str(((msg.get("chat") or {}).get("id")) if isinstance(msg, dict) else "").strip()
        if chat_id != auth_chat:
            return {"status": "forbidden", "reason": "unauthorized_chat_id"}

        data = str(cb.get("data") or "").strip()
        parts = data.split(":", 2)
        if len(parts) != 3 or parts[0] != "cb":
            await _answer_callback_query(cb_id, "Unknown action.", dry_run=dry_run)
            return {"status": "ignored", "reason": "malformed_callback"}

        action, target = parts[1], parts[2].strip()
        if action == "paper":
            setup = store.get_opportunity_setup_by_id(target)
            if setup is None:
                reply = f"⚠️ Setup {target} not found."
                await _answer_callback_query(cb_id, "Setup not found", dry_run=dry_run)
                await _send_telegram_reply(chat_id, reply, receipt_store={}, now=ref_now, dry_run=dry_run)
                return {"status": "not_found", "action": "paper", "reply": reply}
            marks = await fetch_live_hl_mark_prices(use_cache=True)
            opened = auto_log_paper_trades(
                store=store,
                setups=[setup],
                live_mark_prices=marks,
                min_score=Decimal("50"),
                size_usd=get_paper_size_usd(),
                max_open=30,
                max_same_direction=15,
                enforce_quarantine=False,
                now=ref_now,
            )
            receipt_map: dict[str, EvidenceReceipt] = {}
            if opened:
                tr = opened[0]
                rcpt = _make_copilot_receipt(
                    store=store,
                    slug=str(tr["asset_symbol"]),
                    source_id=f"telegram_copilot:paper:{tr['trade_id']}",
                    metrics={
                        "entry_price_usd": str(tr["entry_price_usd"]),
                        "size_usd": str(tr.get("size_usd") or "0"),
                        "invalidation_price_usd": str(tr.get("invalidation_price_usd") or "0"),
                        "tp1_price_usd": str(tr.get("tp1_price_usd") or "0"),
                        "target_price_usd": str(tr.get("target_price_usd") or "0"),
                    },
                    now=ref_now,
                )
                receipt_map[rcpt.receipt_id] = rcpt
                reply = (
                    f"✅ Logged Paper Trade: {tr['asset_symbol']} {tr['direction']} @ ${tr['entry_price_usd']} "
                    f"(Size ${tr['size_usd']} · Stop ${tr['invalidation_price_usd']} · TP1 ${tr.get('tp1_price_usd')} · TP2 ${tr['target_price_usd']}) [{rcpt.receipt_id}]"
                )
            else:
                reply = f"ℹ️ {setup['asset_symbol']} ({target}) is already in your open journal or expired."
            sent_ok, violations = await _send_telegram_reply(
                chat_id, reply, receipt_store=receipt_map, now=ref_now, dry_run=dry_run
            )
            if not sent_ok and violations and violations[0].startswith("L"):
                await _answer_callback_query(cb_id, "Blocked by Gate D2", dry_run=dry_run)
                return {"status": "blocked_gate_d2", "action": "paper", "violations": violations}
            await _answer_callback_query(cb_id, "Paper trade processed", dry_run=dry_run)
            return {"status": "ok", "action": "paper", "opened": len(opened), "reply": reply}

        if action == "bear":
            setup = store.get_opportunity_setup_by_id(target)
            receipt_map = {}
            if setup is None:
                reply = f"⚠️ Setup {target} not found."
            else:
                receipt_map = _hydrate_stored_receipts(store, list(setup.get("receipt_ids") or []), now=ref_now)
                inv = (setup.get("invalidation") or {}).get("condition") or "n/a"
                bear = setup.get("bear_risk") or "No Blind Bear critique persisted yet."
                metrics_snap: dict[str, str] = {"score": str(setup["score"])}
                if setup.get("reference_price_usd") is not None:
                    metrics_snap["reference_price_usd"] = str(setup["reference_price_usd"])
                raw_m = setup.get("metrics")
                if isinstance(raw_m, dict):
                    for k, v in raw_m.items():
                        metrics_snap[str(k)] = str(v)
                ref_px_d = to_decimal(setup.get("reference_price_usd"), default=Decimal("0"))
                parsed_stop = parse_invalidation_price_decimal(
                    inv, reference_price_usd=ref_px_d if ref_px_d > Decimal("0") else None
                )
                if parsed_stop:
                    metrics_snap["parsed_stop_price_usd"] = parsed_stop
                    if ref_px_d > Decimal("0"):
                        buf_pct = ((abs(ref_px_d - Decimal(parsed_stop)) / ref_px_d) * Decimal("100")).quantize(
                            Decimal("0.1"), rounding=ROUND_HALF_EVEN
                        )
                        metrics_snap["parsed_stop_buffer_pct"] = str(buf_pct)
                rcpt = _make_copilot_receipt(
                    store=store,
                    slug=str(setup["asset_symbol"]),
                    source_id=f"telegram_copilot:bear:{target}",
                    metrics=metrics_snap,
                    now=ref_now,
                )
                receipt_map[rcpt.receipt_id] = rcpt
                extra: list[str] = []
                if setup.get("unlock_warning"):
                    extra.append(f"Unlock: {setup['unlock_warning']}")
                if setup.get("cex_flow_shadow_note"):
                    extra.append(f"CEX Flow: {setup['cex_flow_shadow_note']}")
                traps = setup.get("traps_detected") or []
                if traps:
                    extra.append(f"Traps: {', '.join(traps)}")
                reply = (
                    f"🔍 BEAR DEEP-DIVE — {setup['asset_symbol']} ({setup['direction']} · Score {setup['score']}) [{rcpt.receipt_id}]\n"
                    f"Bear Risk: {bear}\n"
                    f"Invalidation: {inv} [{rcpt.receipt_id}]"
                    + ("\n" + "\n".join(extra) if extra else "")
                )
            sent_ok, violations = await _send_telegram_reply(
                chat_id, reply, receipt_store=receipt_map, now=ref_now, dry_run=dry_run
            )
            if not sent_ok and violations and violations[0].startswith("L"):
                await _answer_callback_query(cb_id, "Blocked by Gate D2", dry_run=dry_run)
                return {"status": "blocked_gate_d2", "action": "bear", "violations": violations}
            await _answer_callback_query(cb_id, "Sent Bear deep-dive", dry_run=dry_run)
            return {"status": "ok", "action": "bear", "reply": reply}

        if action == "snooze":
            sym = target.upper()
            aid = f"SNZ-{hashlib.sha256(f'{sym}:{ref_now.isoformat()}'.encode()).hexdigest()[:12]}"
            # Record with channel="snooze" so 24h cooldown suppresses alerts WITHOUT consuming the 3/day cap!
            store.record_alert(
                alert_id=aid,
                protocol_slug=sym,
                domain="opportunity_alert",
                channel="snooze",
                brief_text=f"Snoozed {sym} alerts for 24h via Telegram Co-Pilot.",
                receipt_ids=[],
                emitted_at_utc=ref_now,
            )
            reply = f"🔕 Snoozed instant {sym} alerts for 24 hours."
            await _answer_callback_query(cb_id, f"Snoozed {sym} 24h", dry_run=dry_run)
            await _send_telegram_reply(chat_id, reply, receipt_store={}, now=ref_now, dry_run=dry_run)
            return {"status": "ok", "action": "snooze", "symbol": sym, "reply": reply}

    # 2. Handle slash commands (`/pnl`, `/top`, `/status`)
    message = update.get("message")
    if isinstance(message, dict):
        chat_id = str(((message.get("chat") or {}).get("id")) if isinstance(message.get("chat"), dict) else "").strip()
        if chat_id != auth_chat:
            return {"status": "forbidden", "reason": "unauthorized_chat_id"}
        text = str(message.get("text") or "").strip()
        cmd = text.split()[0].lower().split("@")[0] if text else ""
        if cmd == "/pnl":
            reply, receipt_map = await _build_pnl_summary_text(store, now=ref_now)
            sent_ok, violations = await _send_telegram_reply(
                chat_id, reply, receipt_store=receipt_map, now=ref_now, dry_run=dry_run
            )
            if not sent_ok and violations and violations[0].startswith("L"):
                return {"status": "blocked_gate_d2", "command": "/pnl", "violations": violations}
            return {"status": "ok", "command": "/pnl", "reply": reply}
        if cmd in {"/top", "/status"}:
            top = store.list_opportunity_setups(status="OPEN", min_score=Decimal("70"), limit=5)
            receipt_map = {}
            if not top:
                reply = "📡 CRUX STATUS: No Score >= 70 setups open right now."
            else:
                snap_metrics = {f"score_{idx}": str(s["score"]) for idx, s in enumerate(top)}
                snap_metrics["open_top_count"] = str(len(top))
                rcpt = _make_copilot_receipt(
                    store=store,
                    slug="opportunities",
                    source_id=f"telegram_copilot:{cmd.lstrip('/')}",
                    metrics=snap_metrics,
                    now=ref_now,
                )
                receipt_map[rcpt.receipt_id] = rcpt
                lines = [f"📡 CRUX TOP SETUPS (Score ≥70) [{rcpt.receipt_id}]:"]
                for s in top:
                    lines.append(
                        f"• {s['asset_symbol']} {s['direction']} — Score {s['score']} ({s['primary_engine']}, {s['horizon']}) [{rcpt.receipt_id}]"
                    )
                reply = "\n".join(lines)
            sent_ok, violations = await _send_telegram_reply(
                chat_id, reply, receipt_store=receipt_map, now=ref_now, dry_run=dry_run
            )
            if not sent_ok and violations and violations[0].startswith("L"):
                return {"status": "blocked_gate_d2", "command": cmd, "violations": violations}
            return {"status": "ok", "command": cmd, "reply": reply}

    return {"status": "ignored", "reason": "no_actionable_event"}


async def poll_telegram_updates_once(
    *,
    store: BiTemporalStore,
    dry_run: bool = False,
) -> int:
    """Non-blocking single poll of Telegram `getUpdates` for interactive buttons when webhook isn't set."""
    load_local_env()
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not tg_token or not _authorized_chat_id():
        return 0
    raw_offset = store.get_state("telegram_last_update_id")
    offset = int(raw_offset) + 1 if raw_offset and raw_offset.isdigit() else 0
    try:
        resp = await safe_http_get(
            f"https://api.telegram.org/bot{tg_token}/getUpdates",
            allow_hosts={"api.telegram.org"},
            params={"offset": str(offset), "timeout": "0", "limit": "20"},
            timeout_s=8.0,
        )
        if resp.status_code != 200:
            return 0
        body = resp.json()
        updates = body.get("result") if isinstance(body, dict) else []
        if not isinstance(updates, list) or not updates:
            return 0
        processed = 0
        max_uid = offset - 1
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = int(upd.get("update_id") or 0)
            if uid > max_uid:
                max_uid = uid
            await handle_telegram_update(upd, store=store, dry_run=dry_run)
            processed += 1
        if max_uid >= 0:
            store.set_state("telegram_last_update_id", str(max_uid))
        return processed
    except Exception:
        return 0
