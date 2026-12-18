"""Read-Only Multi-Chain Wallet Sync (Hyperliquid, EVM, Solana) & Portfolio Risk OS (CRUX-36).

Hard Security & Integrity Invariants:
- STRICTLY READ-ONLY: zero private keys, zero seed phrases, zero signing libraries, zero write RPCs.
- Public address validation checks EIP-55 checksum for EVM/HL and 32-byte decoded Ed25519 pubkey for Solana.
- 100% `decimal.Decimal` arithmetic for equity, exposure, net beta, liquidation distance, and contagion blast radius.
- Partial RPC errors or unavailable mark prices NEVER silently overwrite a valid prior portfolio snapshot with $0.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..opportunities.charts import fetch_live_hl_mark_prices
from ..opportunities.universe import RegistryBridge
from ..proxy.clients.evm_rpc import (
    decode_abi_uint256,
    encode_balance_of_calldata,
    evm_rpc_call,
    pick_working_evm_rpc,
    rpc_candidates_for,
)
from ..proxy.clients.solana_rpc import _solana_rpc_with_fallback
from ..proxy.clients.transport import proxy_aware_post
from ..ratchet.contagion_graph import ContagionGraph
from ..registry import ProtocolEntry, load_registry
from ..schemas.identity import to_checksum_address
from ..storage.factory import CruxStore

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")

_EVM_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_INDEX = {ch: idx for idx, ch in enumerate(_BASE58_ALPHABET)}
_PRIVATE_KEY_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")

_SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
_TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
_HL_INFO_URL = "https://api.hyperliquid.xyz/info"
_SUPPORTED_EVM_CHAINS: tuple[str, ...] = ("eip155:1", "eip155:42161", "eip155:10", "eip155:8453")
_STABLECOIN_SYMBOLS: frozenset[str] = frozenset(
    {"USDC", "USDT", "DAI", "USDE", "PYUSD", "FRAX", "CRVUSD", "LUSD", "GHO", "USDS", "FDUSD"}
)


def _d(raw: Any, default: Decimal = _ZERO) -> Decimal:
    if raw is None:
        return default
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else default
    try:
        v = Decimal(str(raw).strip())
        return v if v.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def _decode_base58(raw: str) -> bytes:
    """Decode strict Base58 string to raw bytes (raises ValueError on invalid characters)."""
    if not raw:
        raise ValueError("Empty Base58 string")
    num = 0
    for ch in raw:
        val = _BASE58_INDEX.get(ch)
        if val is None:
            raise ValueError(f"Invalid Base58 character: {ch!r}")
        num = num * 58 + val
    leading_zeros = 0
    for ch in raw:
        if ch == "1":
            leading_zeros += 1
        else:
            break
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num > 0 else b""
    return (b"\x00" * leading_zeros) + body


def validate_wallet_address(chain_type: str, address: str) -> str:
    """Validate and canonicalize a PUBLIC read-only wallet address (rejects private keys/mnemonics)."""
    norm_chain = chain_type.strip().lower()
    if norm_chain not in {"hyperliquid", "evm", "solana"}:
        raise ValueError(f"Unsupported chain_type {chain_type!r}; expected hyperliquid, evm, or solana")

    raw = address.strip()
    if not raw:
        raise ValueError("Wallet address cannot be empty")
    if " " in raw or "\n" in raw or "\t" in raw or _PRIVATE_KEY_RE.match(raw):
        raise ValueError(
            "Refused: Crux Wallet Sync is strictly read-only and accepts public addresses only (never paste private keys or seed phrases)."
        )

    if norm_chain in {"hyperliquid", "evm"}:
        if not _EVM_ADDR_RE.match(raw):
            raise ValueError(f"Invalid {norm_chain} public address: expected 0x followed by 40 hex characters")
        return to_checksum_address(raw)

    if not (32 <= len(raw) <= 44):
        raise ValueError("Invalid Solana public address: expected 32-byte Base58 Ed25519 public key")
    try:
        decoded = _decode_base58(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid Solana public address: {exc}") from exc
    if len(decoded) != 32:
        raise ValueError(f"Invalid Solana public address: expected 32 decoded bytes, got {len(decoded)}")
    return raw


def _resolve_symbol_and_slug(entry: ProtocolEntry) -> tuple[str, str]:
    if entry.hyperliquid_coin:
        return entry.hyperliquid_coin.upper(), entry.slug
    if entry.cex_symbol and "/" in entry.cex_symbol:
        return entry.cex_symbol.split("/", 1)[0].upper(), entry.slug
    return entry.slug.split("-", 1)[0].upper(), entry.slug


def _price_for_symbol(symbol: str, mark_prices: dict[str, Decimal]) -> Decimal:
    sym = symbol.upper()
    if sym in _STABLECOIN_SYMBOLS:
        return Decimal("1.00")
    if sym in {"WETH", "STETH", "WSTETH", "CBETH", "RETH", "WEETH"}:
        return mark_prices.get("ETH", _ZERO)
    if sym in {"WBTC", "CBBTC", "TBTC"}:
        return mark_prices.get("BTC", _ZERO)
    if sym in {"JITOSOL", "MSOL", "BSOL"}:
        return mark_prices.get("SOL", _ZERO)
    return mark_prices.get(sym, _ZERO)


async def fetch_hyperliquid_wallet_snapshot(
    address: str,
    *,
    mark_prices: dict[str, Decimal] | None = None,
    bridge: RegistryBridge | None = None,
) -> dict[str, Any]:
    """Read-only fetch of Hyperliquid clearinghouseState margin & open perp positions."""
    canonical = validate_wallet_address("hyperliquid", address)
    resp = await proxy_aware_post(
        _HL_INFO_URL,
        allow_hosts={"api.hyperliquid.xyz"},
        json_body={"type": "clearinghouseState", "user": canonical},
        timeout_s=12.0,
    )
    data = resp.data
    if resp.status_code != 200 or not isinstance(data, dict):
        raise RuntimeError(f"Unexpected Hyperliquid clearinghouseState response (HTTP {resp.status_code})")

    margin = data.get("marginSummary") or {}
    account_val = _d(margin.get("accountValue"))
    total_ntl = _d(margin.get("totalNtlPos"))
    margin_used = _d(margin.get("totalMarginUsed"))
    withdrawable = _d(data.get("withdrawable"))

    marks = mark_prices or {}
    positions: list[dict[str, Any]] = []
    for item in data.get("assetPositions") or []:
        pos = (item.get("position") if isinstance(item, dict) else None) or {}
        coin = str(pos.get("coin") or "").strip().upper()
        szi = _d(pos.get("szi"))
        if not coin or szi == _ZERO:
            continue
        side = "LONG" if szi > _ZERO else "SHORT"
        entry_px = _d(pos.get("entryPx"))
        pos_val = abs(_d(pos.get("positionValue")))
        mark_px = marks.get(coin) or (pos_val / abs(szi) if abs(szi) > _ZERO and pos_val > _ZERO else entry_px)
        upnl = _d(pos.get("unrealizedPnl"))
        liq_px_raw = pos.get("liquidationPx")
        liq_px = _d(liq_px_raw) if liq_px_raw not in (None, "", "null") else _ZERO
        lev_raw = pos.get("leverage")
        lev_val = _d(lev_raw.get("value") if isinstance(lev_raw, dict) else lev_raw, Decimal("1"))

        liq_dist_pct: Decimal | None = None
        if liq_px > _ZERO and mark_px > _ZERO:
            if side == "LONG":
                liq_dist_pct = (((mark_px - liq_px) / mark_px) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            else:
                liq_dist_pct = (((liq_px - mark_px) / mark_px) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)

        proto_slug: str | None = None
        if bridge is not None:
            ent, _ = bridge.match_hl_coin(coin)
            if ent is not None:
                proto_slug = ent.slug

        positions.append(
            {
                "symbol": coin,
                "protocol_slug": proto_slug,
                "venue": "hyperliquid",
                "chain_id": "hyperliquid:perp",
                "position_type": "perp",
                "side": side,
                "quantity": str(abs(szi)),
                "entry_price_usd": str(entry_px.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)),
                "mark_price_usd": str(mark_px.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)),
                "notional_usd": str(pos_val.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                "unrealized_pnl_usd": str(upnl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                "leverage": str(lev_val.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                "liquidation_price_usd": str(liq_px.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)) if liq_px > _ZERO else None,
                "liquidation_distance_pct": str(liq_dist_pct) if liq_dist_pct is not None else None,
            }
        )

    return {
        "chain_type": "hyperliquid",
        "address": canonical,
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
        "equity_usd": str(account_val.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "withdrawable_usd": str(withdrawable.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "total_notional_usd": str(total_ntl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "margin_used_usd": str(margin_used.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "positions": positions,
        "partial_sync": False,
        "errors": [],
    }


async def fetch_evm_wallet_snapshot(
    address: str,
    *,
    registry: dict[str, ProtocolEntry],
    mark_prices: dict[str, Decimal],
    chains: tuple[str, ...] = _SUPPORTED_EVM_CHAINS,
) -> dict[str, Any]:
    """Read-only fetch of native ETH + registry ERC-20 balances across supported EVM chains."""
    canonical = validate_wallet_address("evm", address)
    if not mark_prices:
        raise RuntimeError("Live mark prices unavailable; refusing to zero out EVM wallet valuation")

    calldata = encode_balance_of_calldata(canonical)
    positions: list[dict[str, Any]] = []
    errors: list[str] = []
    sem = asyncio.Semaphore(6)

    async def _scan_chain(chain_id: str) -> None:
        try:
            candidates, expected_cid, _ = rpc_candidates_for(chain_id)
            rpc_url_raw, _, _ = await pick_working_evm_rpc(
                chain_id, candidates=candidates, expected_chain_id=expected_cid
            )
            active_rpc = None if rpc_url_raw == "proxy" else rpc_url_raw
        except Exception as exc:
            errors.append(f"{chain_id}: {type(exc).__name__}")
            return

        # 1. Native ETH balance
        try:
            bal_resp = await evm_rpc_call(
                chain_id=chain_id,
                rpc_url=active_rpc,
                method="eth_getBalance",
                params=[canonical, "latest"],
            )
            raw_hex = bal_resp.get("result")
            wei = int(str(raw_hex), 16) if isinstance(raw_hex, str) and raw_hex.startswith("0x") else 0
            if wei > 0:
                eth_qty = Decimal(wei) / Decimal("1000000000000000000")
                eth_px = _price_for_symbol("ETH", mark_prices)
                ntl = (eth_qty * eth_px).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                if ntl >= Decimal("1.00") or eth_qty >= Decimal("0.001"):
                    positions.append(
                        {
                            "symbol": "ETH",
                            "protocol_slug": None,
                            "venue": "evm_spot",
                            "chain_id": chain_id,
                            "position_type": "spot",
                            "side": "LONG",
                            "quantity": str(eth_qty.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                            "entry_price_usd": None,
                            "mark_price_usd": str(eth_px.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                            "notional_usd": str(ntl),
                            "unrealized_pnl_usd": "0.00",
                            "leverage": "1.00",
                            "liquidation_price_usd": None,
                            "liquidation_distance_pct": None,
                        }
                    )
        except Exception as exc:
            errors.append(f"{chain_id}:eth_getBalance:{type(exc).__name__}")

        # 2. Registry ERC-20 tokens on this chain
        chain_entries = [
            e
            for e in registry.values()
            if e.chain_id == chain_id and e.token_address.startswith("0x") and len(e.token_address) == 42
        ]

        async def _check_erc20(ent: ProtocolEntry) -> None:
            async with sem:
                try:
                    call_resp = await evm_rpc_call(
                        chain_id=chain_id,
                        rpc_url=active_rpc,
                        method="eth_call",
                        params=[{"to": ent.token_address, "data": calldata}, "latest"],
                    )
                    res_hex = call_resp.get("result")
                    raw_int = decode_abi_uint256(str(res_hex) if res_hex is not None else None)
                    if not raw_int or raw_int <= 0:
                        return
                    dec_places = ent.expected_decimals if ent.expected_decimals is not None else 18
                    qty = Decimal(raw_int) / (Decimal(10) ** dec_places)
                    sym, slug = _resolve_symbol_and_slug(ent)
                    px = _price_for_symbol(sym, mark_prices)
                    ntl = (qty * px).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                    if ntl >= Decimal("1.00") or (px == _ZERO and qty > _ZERO):
                        positions.append(
                            {
                                "symbol": sym,
                                "protocol_slug": slug,
                                "venue": "evm_spot",
                                "chain_id": chain_id,
                                "position_type": "spot",
                                "side": "LONG",
                                "quantity": str(qty.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                                "entry_price_usd": None,
                                "mark_price_usd": str(px.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                                "notional_usd": str(ntl),
                                "unrealized_pnl_usd": "0.00",
                                "leverage": "1.00",
                                "liquidation_price_usd": None,
                                "liquidation_distance_pct": None,
                            }
                        )
                except Exception as exc:
                    errors.append(f"{chain_id}:{ent.slug}:{type(exc).__name__}")

        if chain_entries:
            await asyncio.gather(*(_check_erc20(e) for e in chain_entries))

    await asyncio.gather(*(_scan_chain(c) for c in chains))
    total_usd = sum((_d(p["notional_usd"]) for p in positions), _ZERO).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    return {
        "chain_type": "evm",
        "address": canonical,
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
        "equity_usd": str(total_usd),
        "withdrawable_usd": str(total_usd),
        "total_notional_usd": str(total_usd),
        "margin_used_usd": "0.00",
        "positions": positions,
        "partial_sync": bool(errors),
        "errors": errors,
    }


async def fetch_solana_wallet_snapshot(
    address: str,
    *,
    registry: dict[str, ProtocolEntry],
    mark_prices: dict[str, Decimal],
) -> dict[str, Any]:
    """Read-only fetch of native SOL + SPL & Token-2022 balances mapped to registry protocols."""
    canonical = validate_wallet_address("solana", address)
    if not mark_prices:
        raise RuntimeError("Live mark prices unavailable; refusing to zero out Solana wallet valuation")

    positions: list[dict[str, Any]] = []
    errors: list[str] = []

    mint_map: dict[str, ProtocolEntry] = {
        e.token_address: e
        for e in registry.values()
        if e.chain_id.startswith("solana:") and not e.token_address.startswith("native:")
    }

    # 1. Native SOL balance
    try:
        bal_resp, _ = await _solana_rpc_with_fallback("getBalance", [canonical])
        lamports = int(((bal_resp.get("result") or {}).get("value")) or 0)
        if lamports > 0:
            sol_qty = Decimal(lamports) / Decimal("1000000000")
            sol_px = _price_for_symbol("SOL", mark_prices)
            ntl = (sol_qty * sol_px).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            if ntl >= Decimal("1.00") or sol_qty >= Decimal("0.01"):
                positions.append(
                    {
                        "symbol": "SOL",
                        "protocol_slug": None,
                        "venue": "solana_spot",
                        "chain_id": "solana:mainnet-beta",
                        "position_type": "spot",
                        "side": "LONG",
                        "quantity": str(sol_qty.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                        "entry_price_usd": None,
                        "mark_price_usd": str(sol_px.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                        "notional_usd": str(ntl),
                        "unrealized_pnl_usd": "0.00",
                        "leverage": "1.00",
                        "liquidation_price_usd": None,
                        "liquidation_distance_pct": None,
                    }
                )
    except Exception as exc:
        errors.append(f"solana:getBalance:{type(exc).__name__}")

    # 2. SPL Token & Token-2022 balances (covers PYUSD-Solana and future Token-2022 assets)
    for prog_label, program_id in (("spl", _SPL_TOKEN_PROGRAM), ("token2022", _TOKEN_2022_PROGRAM)):
        try:
            tok_resp, _ = await _solana_rpc_with_fallback(
                "getTokenAccountsByOwner",
                [canonical, {"programId": program_id}, {"encoding": "jsonParsed"}],
            )
            accounts = ((tok_resp.get("result") or {}).get("value")) or []
            for acc in accounts:
                info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
                mint = str(info.get("mint") or "")
                tok_amt = info.get("tokenAmount") or {}
                ui_amt = _d(tok_amt.get("uiAmountString") or tok_amt.get("uiAmount"))
                if not mint or ui_amt <= _ZERO:
                    continue
                ent = mint_map.get(mint)
                if ent is None:
                    continue
                sym, slug = _resolve_symbol_and_slug(ent)
                px = _price_for_symbol(sym, mark_prices)
                ntl = (ui_amt * px).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                if ntl >= Decimal("1.00") or px == _ZERO:
                    positions.append(
                        {
                            "symbol": sym,
                            "protocol_slug": slug,
                            "venue": "solana_spot",
                            "chain_id": "solana:mainnet-beta",
                            "position_type": "spot",
                            "side": "LONG",
                            "quantity": str(ui_amt.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                            "entry_price_usd": None,
                            "mark_price_usd": str(px.quantize(_Q4, rounding=ROUND_HALF_EVEN)),
                            "notional_usd": str(ntl),
                            "unrealized_pnl_usd": "0.00",
                            "leverage": "1.00",
                            "liquidation_price_usd": None,
                            "liquidation_distance_pct": None,
                        }
                    )
        except Exception as exc:
            errors.append(f"solana:{prog_label}:{type(exc).__name__}")

    total_usd = sum((_d(p["notional_usd"]) for p in positions), _ZERO).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    return {
        "chain_type": "solana",
        "address": canonical,
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
        "equity_usd": str(total_usd),
        "withdrawable_usd": str(total_usd),
        "total_notional_usd": str(total_usd),
        "margin_used_usd": "0.00",
        "positions": positions,
        "partial_sync": bool(errors),
        "errors": errors,
    }


async def sync_single_wallet(
    *,
    store: CruxStore,
    wallet: dict[str, Any],
    vault_dir: Path,
    mark_prices: dict[str, Decimal] | None = None,
) -> dict[str, Any]:
    """Fetch read-only balances/positions for one linked wallet and persist snapshot safely.

    Never overwrites a previously complete snapshot with a partial/failed RPC read, and binds
    persistence to `expected_created_at_utc` so deleted/replaced wallet links cannot be clobbered.
    """
    reg = load_registry(vault_dir)
    bridge = RegistryBridge.from_registry(reg)
    marks = mark_prices if mark_prices is not None else await fetch_live_hl_mark_prices(use_cache=True)
    chain_type = str(wallet["chain_type"]).lower()
    addr = str(wallet["address"])

    if chain_type == "hyperliquid":
        snap = await fetch_hyperliquid_wallet_snapshot(addr, mark_prices=marks, bridge=bridge)
    elif chain_type == "evm":
        snap = await fetch_evm_wallet_snapshot(addr, registry=reg, mark_prices=marks)
    elif chain_type == "solana":
        snap = await fetch_solana_wallet_snapshot(addr, registry=reg, mark_prices=marks)
    else:
        raise ValueError(f"Unsupported chain_type: {chain_type}")

    if snap.get("errors"):
        has_prior = isinstance(wallet.get("snapshot"), dict)
        if has_prior or not snap.get("positions"):
            raise RuntimeError(
                f"Partial/failed RPC read ({len(snap['errors'])} errors: {', '.join(snap['errors'][:3])}); preserved prior snapshot"
            )

    return store.update_wallet_snapshot(
        str(wallet["wallet_id"]),
        snap,
        expected_created_at_utc=str(wallet["created_at_utc"]),
    )


async def sync_all_wallets(
    *,
    store: CruxStore,
    vault_dir: Path,
    wallet_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Concurrently sync all linked read-only wallets (or one wallet_id), isolating per-wallet errors."""
    wallets = store.list_wallet_links()
    if wallet_id is not None:
        wallets = [w for w in wallets if w["wallet_id"] == wallet_id]
    if not wallets:
        return store.list_wallet_links(), []

    marks = store.get_live_mark_prices(max_age_sec=120)
    if not marks:
        try:
            marks = await fetch_live_hl_mark_prices(use_cache=True)
        except Exception:
            marks = {}

    errors: list[str] = []
    results = await asyncio.gather(
        *(sync_single_wallet(store=store, wallet=w, vault_dir=vault_dir, mark_prices=marks) for w in wallets),
        return_exceptions=True,
    )
    for w, res in zip(wallets, results, strict=True):
        if isinstance(res, BaseException):
            errors.append(f"{w['label']} ({w['chain_type']}): {type(res).__name__}: {str(res)[:140]}")

    return store.list_wallet_links(), errors


def extract_held_symbols(wallets: list[dict[str, Any]]) -> list[str]:
    """Return sorted distinct asset symbols currently present across synced wallet snapshots."""
    syms: set[str] = set()
    for w in wallets:
        snap = w.get("snapshot")
        if not isinstance(snap, dict):
            continue
        for pos in snap.get("positions") or []:
            if isinstance(pos, dict) and pos.get("symbol"):
                syms.add(str(pos["symbol"]).strip().upper())
    return sorted(syms)


def compute_portfolio_risk_summary(
    *,
    wallets: list[dict[str, Any]],
    vault_dir: Path,
    active_setups: list[dict[str, Any]] | None = None,
    pinned_slugs: list[str] | None = None,
) -> dict[str, Any]:
    """Compute 100% Decimal Portfolio Risk OS metrics: Net Beta, Liquidation Proximity, Unlocks, Contagion Blast Radius."""
    total_equity = _ZERO
    long_exp = _ZERO
    short_exp = _ZERO
    total_upnl = _ZERO
    synced_count = 0

    all_positions: list[dict[str, Any]] = []
    exposure_by_symbol: dict[str, Decimal] = {}
    exposure_by_slug: dict[str, Decimal] = {}
    liquidation_alerts: list[dict[str, Any]] = []

    for w in wallets:
        snap = w.get("snapshot")
        if not isinstance(snap, dict):
            continue
        synced_count += 1
        total_equity += _d(snap.get("equity_usd"))
        for pos in snap.get("positions") or []:
            if not isinstance(pos, dict):
                continue
            ntl = abs(_d(pos.get("notional_usd")))
            side = str(pos.get("side") or "LONG").upper()
            upnl = _d(pos.get("unrealized_pnl_usd"))
            sym = str(pos.get("symbol") or "").upper()
            slug = pos.get("protocol_slug")

            total_upnl += upnl
            if side == "SHORT":
                short_exp += ntl
            else:
                long_exp += ntl

            if sym:
                exposure_by_symbol[sym] = exposure_by_symbol.get(sym, _ZERO) + ntl
            if slug:
                exposure_by_slug[str(slug)] = exposure_by_slug.get(str(slug), _ZERO) + ntl

            enriched = dict(pos)
            enriched["wallet_id"] = w["wallet_id"]
            enriched["wallet_label"] = w["label"]
            all_positions.append(enriched)

            liq_dist_raw = pos.get("liquidation_distance_pct")
            if liq_dist_raw is not None:
                liq_dist = _d(liq_dist_raw, Decimal("999"))
                if liq_dist < Decimal("15.0"):
                    liquidation_alerts.append(
                        {
                            "wallet_label": w["label"],
                            "symbol": sym,
                            "side": side,
                            "notional_usd": str(ntl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                            "mark_price_usd": pos.get("mark_price_usd"),
                            "liquidation_price_usd": pos.get("liquidation_price_usd"),
                            "liquidation_distance_pct": str(liq_dist.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                            "severity": "critical" if liq_dist < Decimal("7.5") else "warn",
                        }
                    )

    gross_exp = (long_exp + short_exp).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    net_exp = (long_exp - short_exp).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    denom = total_equity if total_equity > _ZERO else gross_exp
    net_beta_pct = ((net_exp / denom) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN) if denom > _ZERO else _ZERO
    leverage_ratio = (gross_exp / total_equity).quantize(_Q2, rounding=ROUND_HALF_EVEN) if total_equity > _ZERO else _ZERO

    concentration_alerts: list[dict[str, Any]] = []
    if gross_exp > _ZERO:
        for sym, sym_ntl in sorted(exposure_by_symbol.items(), key=lambda kv: kv[1], reverse=True):
            if sym in _STABLECOIN_SYMBOLS:
                continue
            share_pct = ((sym_ntl / gross_exp) * _HUNDRED).quantize(_Q2, rounding=ROUND_HALF_EVEN)
            if share_pct >= Decimal("35.0"):
                concentration_alerts.append(
                    {
                        "symbol": sym,
                        "notional_usd": str(sym_ntl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                        "share_pct": str(share_pct),
                        "severity": "critical" if share_pct >= Decimal("60.0") else "warn",
                    }
                )

    unlock_overlaps: list[dict[str, Any]] = []
    seen_unlock_syms: set[str] = set()
    for setup in active_setups or []:
        sym = str(setup.get("asset_symbol") or "").upper()
        days_away = setup.get("unlock_days_away")
        if (
            sym
            and sym in exposure_by_symbol
            and sym not in seen_unlock_syms
            and isinstance(days_away, int)
            and days_away <= 30
        ):
            seen_unlock_syms.add(sym)
            unlock_overlaps.append(
                {
                    "symbol": sym,
                    "held_notional_usd": str(exposure_by_symbol[sym].quantize(_Q2, rounding=ROUND_HALF_EVEN)),
                    "unlock_days_away": days_away,
                    "unlock_pct_supply": setup.get("unlock_pct_supply"),
                    "unlock_warning": setup.get("unlock_warning"),
                }
            )

    held_slugs = set(exposure_by_slug.keys()) | set(pinned_slugs or [])
    contagion_blast: list[dict[str, Any]] = []
    if held_slugs:
        graph: ContagionGraph | None = None
        try:
            graph = ContagionGraph(":memory:")
            graph.ingest_vault_shared_admins(vault_dir)
            origin_candidates = [
                str(r[0])
                for r in graph.conn.execute(
                    "SELECT DISTINCT source_node FROM contagion_edges ORDER BY source_node"
                ).fetchall()
            ]
            for origin in origin_candidates:
                hits, _ = graph.query_blast_radius(origin, max_hops=3)
                affected = [h for h in hits if h.target_protocol in held_slugs]
                if not affected:
                    continue
                at_risk_usd = sum(
                    (exposure_by_slug.get(h.target_protocol, _ZERO) * Decimal(str(h.compounded_exposure)) for h in affected),
                    _ZERO,
                ).quantize(_Q2, rounding=ROUND_HALF_EVEN)
                contagion_blast.append(
                    {
                        "origin_node": origin,
                        "affected_count": len(affected),
                        "affected_protocols": sorted({h.target_protocol for h in affected}),
                        "weighted_exposure_at_risk_usd": str(at_risk_usd),
                        "max_hop": max(h.hop_depth for h in affected),
                    }
                )
            contagion_blast.sort(
                key=lambda x: (Decimal(x["weighted_exposure_at_risk_usd"]), x["affected_count"]),
                reverse=True,
            )
        except Exception:
            contagion_blast = []
        finally:
            if graph is not None:
                graph.conn.close()

    all_positions.sort(key=lambda p: _d(p.get("notional_usd")), reverse=True)
    liquidation_alerts.sort(key=lambda a: _d(a["liquidation_distance_pct"]))

    return {
        "wallet_count": len(wallets),
        "synced_wallet_count": synced_count,
        "total_equity_usd": str(total_equity.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "gross_exposure_usd": str(gross_exp),
        "long_exposure_usd": str(long_exp.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "short_exposure_usd": str(short_exp.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "net_exposure_usd": str(net_exp),
        "net_beta_pct": str(net_beta_pct),
        "leverage_ratio": str(leverage_ratio),
        "total_unrealized_pnl_usd": str(total_upnl.quantize(_Q2, rounding=ROUND_HALF_EVEN)),
        "liquidation_alerts": liquidation_alerts,
        "concentration_alerts": concentration_alerts,
        "unlock_overlaps": unlock_overlaps,
        "contagion_blast_radius": contagion_blast[:8],
        "positions": all_positions[:40],
    }
