"""Live $0 Universe Discovery & Fail-Closed Canonical Symbol Bridging (Hyperliquid + DefiLlama).

Hard Invariants:
- 100% Decimal arithmetic (ZERO float calls).
- Fail-closed exact symbol/slug matching: NEVER fuzzy-guess colliding tickers across feeds.
- Unmatched HL perps carry `LinkageStatus.PERP_ONLY_UNLINKED` explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from ..proxy.clients.transport import proxy_aware_get, proxy_aware_post
from ..registry import ProtocolEntry
from ..schemas.identity import CanonicalAsset
from ..schemas.opportunity import LinkageStatus

DEFAULT_MIN_HL_DAY_VOL_USD = Decimal("5000000")
DEFAULT_MIN_HL_DEPTH_2PCT_USD = Decimal("150000")
DEFAULT_MIN_FEES_7D_USD = Decimal("250000")


def to_decimal(raw: Any, default: Decimal = Decimal("0")) -> Decimal:
    """Safely parse any JSON scalar into exact Decimal without passing through float."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, Decimal):
        return raw
    s = str(raw).strip()
    if not s or s.lower() in {"nan", "inf", "-inf", "none", "null"}:
        return default
    try:
        return Decimal(s)
    except InvalidOperation:
        return default


@dataclass(frozen=True)
class HyperliquidPerpMarket:
    coin: str
    mark_price_usd: Decimal
    prev_day_price_usd: Decimal
    change_24h_pct: Decimal
    day_volume_usd: Decimal
    open_interest_usd: Decimal
    funding_8h_bps: Decimal
    max_leverage: int


@dataclass(frozen=True)
class DefiLlamaFeeProtocol:
    canonical_slug: str
    raw_slugs: tuple[str, ...]
    name: str
    module: str
    category: str
    chains: tuple[str, ...]
    fees_24h_usd: Decimal
    fees_7d_usd: Decimal
    fees_prior_7d_usd: Decimal
    fees_30d_usd: Decimal


@dataclass(frozen=True)
class RegistryBridge:
    """Fail-closed exact lookup tables built from crux-vault/registry.yaml."""

    by_slug: dict[str, ProtocolEntry]
    by_hl_coin: dict[str, ProtocolEntry]
    by_defillama_slug: dict[str, ProtocolEntry]
    by_unique_cex_base: dict[str, ProtocolEntry]
    ambiguous_symbols: frozenset[str]

    @classmethod
    def from_registry(cls, reg: dict[str, ProtocolEntry]) -> RegistryBridge:
        by_hl_coin: dict[str, ProtocolEntry] = {}
        by_defillama_slug: dict[str, ProtocolEntry] = {}
        cex_buckets: dict[str, list[ProtocolEntry]] = {}

        for slug, entry in reg.items():
            if entry.hyperliquid_coin:
                coin_key = entry.hyperliquid_coin.strip().upper()
                if coin_key not in by_hl_coin:
                    by_hl_coin[coin_key] = entry
            if entry.defillama_slug:
                by_defillama_slug[entry.defillama_slug.strip().lower()] = entry
            by_defillama_slug.setdefault(slug.strip().lower(), entry)
            if entry.cex_symbol and "/" in entry.cex_symbol and not entry.is_lst_lrt and entry.tier != "control_benchmark":
                base = entry.cex_symbol.split("/", 1)[0].strip().upper()
                cex_buckets.setdefault(base, []).append(entry)

        by_unique_cex_base: dict[str, ProtocolEntry] = {}
        ambiguous: set[str] = set()
        for sym, entries in cex_buckets.items():
            if len(entries) == 1:
                by_unique_cex_base[sym] = entries[0]
            else:
                ambiguous.add(sym)

        return cls(
            by_slug=dict(reg),
            by_hl_coin=by_hl_coin,
            by_defillama_slug=by_defillama_slug,
            by_unique_cex_base=by_unique_cex_base,
            ambiguous_symbols=frozenset(ambiguous),
        )

    def match_hl_coin(self, coin: str) -> tuple[ProtocolEntry | None, LinkageStatus]:
        """Fail-closed match of a Hyperliquid perp ticker to a verified registry entry."""
        key = coin.strip().upper()
        if key in self.by_hl_coin:
            return self.by_hl_coin[key], LinkageStatus.REGISTRY_VERIFIED
        if key in self.by_unique_cex_base and key not in self.ambiguous_symbols:
            return self.by_unique_cex_base[key], LinkageStatus.REGISTRY_VERIFIED
        return None, LinkageStatus.PERP_ONLY_UNLINKED

    def match_defillama_protocol(self, proto: DefiLlamaFeeProtocol) -> tuple[ProtocolEntry | None, LinkageStatus]:
        """Fail-closed match of a DefiLlama fee protocol to a verified registry entry."""
        candidates = [proto.canonical_slug.lower(), proto.module.lower(), *[s.lower() for s in proto.raw_slugs]]
        for key in candidates:
            if key and key in self.by_defillama_slug:
                return self.by_defillama_slug[key], LinkageStatus.REGISTRY_VERIFIED
        return None, LinkageStatus.DEFI_ONLY_UNLINKED


def make_canonical_asset_for_signal(
    *,
    entry: ProtocolEntry | None,
    fallback_slug: str,
    chain_id: str = "perp:hyperliquid",
) -> CanonicalAsset:
    """Create a valid CanonicalAsset whether the asset is in registry.yaml or auto-discovered."""
    if entry is not None:
        return entry.to_canonical_asset()
    clean_slug = "".join(ch if (ch.isalnum() or ch == "-") else "-" for ch in fallback_slug.lower()).strip("-") or "unknown"
    native_sym = "".join(ch for ch in fallback_slug.upper() if ch.isalnum() or ch in {"_", "-"})[:16]
    if len(native_sym) < 2:
        native_sym = (native_sym + "XX")[:2]
    return CanonicalAsset(
        protocol_slug=clean_slug[:64],
        chain_id=chain_id,
        token_address=f"native:{native_sym}",
    )


def build_venue_links(*, hl_coin: str | None = None, entry: ProtocolEntry | None = None) -> dict[str, str]:
    """Build 1-click non-custodial execution venue links (Hyperliquid, Tradoor, Jupiter)."""
    links: dict[str, str] = {}
    coin = hl_coin or (entry.hyperliquid_coin if entry is not None else None)
    if coin:
        links["hyperliquid"] = f"https://app.hyperliquid.xyz/trade/{coin.strip().upper()}"
    if entry is not None:
        td = entry.to_canonical_asset().tradoor_deep_link
        if td:
            links["tradoor"] = td
        if entry.chain_id == "solana:mainnet-beta" and entry.token_address and not entry.token_address.startswith("native:"):
            links["jupiter"] = f"https://jup.ag/swap/USDC-{entry.token_address}"
        elif entry.defillama_slug:
            links["defillama"] = f"https://defillama.com/protocol/{entry.defillama_slug}"
    return links


def parse_hyperliquid_meta_and_ctxs(
    payload: Any,
    *,
    min_day_vol_usd: Decimal = DEFAULT_MIN_HL_DAY_VOL_USD,
) -> tuple[dict[str, HyperliquidPerpMarket], list[HyperliquidPerpMarket], Decimal | None]:
    """Deterministically parse Hyperliquid `metaAndAssetCtxs` into Decimal-exact market records."""
    if not isinstance(payload, list) or len(payload) < 2:
        return {}, [], None
    universe = (payload[0] or {}).get("universe") or []
    ctxs = payload[1] or []
    all_markets: dict[str, HyperliquidPerpMarket] = {}
    liquid_markets: list[HyperliquidPerpMarket] = []

    for idx, meta in enumerate(universe):
        if idx >= len(ctxs) or not isinstance(meta, dict) or not isinstance(ctxs[idx], dict):
            continue
        if meta.get("isDelisted"):
            continue
        coin = str(meta.get("name") or "").strip().upper()
        if not coin:
            continue
        ctx = ctxs[idx]
        mark_px = to_decimal(ctx.get("markPx") or ctx.get("midPx"))
        prev_px = to_decimal(ctx.get("prevDayPx"))
        if mark_px <= Decimal("0"):
            continue
        chg_pct = (
            (((mark_px - prev_px) / prev_px) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
            if prev_px > Decimal("0")
            else Decimal("0.00")
        )
        day_vol = to_decimal(ctx.get("dayNtlVlm")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        oi_coins = to_decimal(ctx.get("openInterest"))
        oi_usd = (oi_coins * mark_px).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        funding_1h = to_decimal(ctx.get("funding"))
        funding_8h_bps = (funding_1h * Decimal("8") * Decimal("10000")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        max_lev = int(meta.get("maxLeverage") or 1)

        mkt = HyperliquidPerpMarket(
            coin=coin,
            mark_price_usd=mark_px.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN),
            prev_day_price_usd=prev_px.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN),
            change_24h_pct=chg_pct,
            day_volume_usd=day_vol,
            open_interest_usd=oi_usd,
            funding_8h_bps=funding_8h_bps,
            max_leverage=max_lev,
        )
        all_markets[coin] = mkt
        if day_vol >= min_day_vol_usd:
            liquid_markets.append(mkt)

    liquid_markets.sort(key=lambda m: m.day_volume_usd, reverse=True)
    btc_px = all_markets["BTC"].mark_price_usd if "BTC" in all_markets else None
    return all_markets, liquid_markets, btc_px


async def fetch_hyperliquid_perp_universe(
    *,
    min_day_vol_usd: Decimal = DEFAULT_MIN_HL_DAY_VOL_USD,
) -> tuple[dict[str, HyperliquidPerpMarket], list[HyperliquidPerpMarket], Decimal | None, bytes]:
    """Fetch all ~235 Hyperliquid perpetual markets in one $0 keyless POST."""
    resp = await proxy_aware_post(
        "https://api.hyperliquid.xyz/info",
        allow_hosts={"api.hyperliquid.xyz"},
        json_body={"type": "metaAndAssetCtxs"},
        timeout_s=15.0,
    )
    if resp.status_code != 200 or not isinstance(resp.data, list):
        raise RuntimeError(f"Hyperliquid metaAndAssetCtxs HTTP {resp.status_code}")
    all_mkts, liq_mkts, btc_px = parse_hyperliquid_meta_and_ctxs(resp.data, min_day_vol_usd=min_day_vol_usd)
    return all_mkts, liq_mkts, btc_px, resp.content


def parse_defillama_fee_overview(
    payload: Any,
    *,
    min_7d_fees_usd: Decimal = DEFAULT_MIN_FEES_7D_USD,
) -> tuple[list[DefiLlamaFeeProtocol], list[DefiLlamaFeeProtocol]]:
    """Aggregate DefiLlama `/overview/fees` cleanly by parentProtocol (avoiding v2/v3 double-counting)."""
    if not isinstance(payload, dict):
        return [], []
    raw_protocols = payload.get("protocols") or []
    if not isinstance(raw_protocols, list):
        return [], []

    grouped: dict[str, dict[str, Any]] = {}
    for item in raw_protocols:
        if not isinstance(item, dict):
            continue
        raw_slug = str(item.get("slug") or "").strip().lower()
        module = str(item.get("module") or "").strip().lower()
        parent_raw = str(item.get("parentProtocol") or "").strip().lower()
        parent_slug = parent_raw.removeprefix("parent#") if parent_raw.startswith("parent#") else ""
        canonical = parent_slug or raw_slug or module
        if not canonical:
            continue

        f24 = max(Decimal("0"), to_decimal(item.get("total24h")))
        f7 = max(Decimal("0"), to_decimal(item.get("total7d")))
        f14to7 = max(Decimal("0"), to_decimal(item.get("total14dto7d")))
        f30 = max(Decimal("0"), to_decimal(item.get("total30d")))
        chains = [str(c) for c in (item.get("chains") or []) if c]

        bucket = grouped.get(canonical)
        if bucket is None:
            grouped[canonical] = {
                "canonical_slug": canonical,
                "raw_slugs": {raw_slug} if raw_slug else set(),
                "name": str(item.get("displayName") or item.get("name") or canonical),
                "module": module or canonical,
                "category": str(item.get("category") or "DeFi"),
                "chains": set(chains),
                "fees_24h_usd": f24,
                "fees_7d_usd": f7,
                "fees_prior_7d_usd": f14to7,
                "fees_30d_usd": f30,
                "top_sub_7d": f7,
            }
        else:
            if raw_slug:
                bucket["raw_slugs"].add(raw_slug)
            bucket["chains"].update(chains)
            bucket["fees_24h_usd"] += f24
            bucket["fees_7d_usd"] += f7
            bucket["fees_prior_7d_usd"] += f14to7
            bucket["fees_30d_usd"] += f30
            if f7 > bucket["top_sub_7d"]:
                bucket["top_sub_7d"] = f7
                bucket["name"] = str(item.get("displayName") or item.get("name") or bucket["name"])
                bucket["category"] = str(item.get("category") or bucket["category"])

    all_protos: list[DefiLlamaFeeProtocol] = []
    liquid_protos: list[DefiLlamaFeeProtocol] = []
    for b in grouped.values():
        p = DefiLlamaFeeProtocol(
            canonical_slug=str(b["canonical_slug"]),
            raw_slugs=tuple(sorted(b["raw_slugs"])),
            name=str(b["name"]),
            module=str(b["module"]),
            category=str(b["category"]),
            chains=tuple(sorted(b["chains"])),
            fees_24h_usd=b["fees_24h_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
            fees_7d_usd=b["fees_7d_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
            fees_prior_7d_usd=b["fees_prior_7d_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
            fees_30d_usd=b["fees_30d_usd"].quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
        )
        all_protos.append(p)
        if p.fees_7d_usd >= min_7d_fees_usd:
            liquid_protos.append(p)

    liquid_protos.sort(key=lambda x: x.fees_7d_usd, reverse=True)
    return all_protos, liquid_protos


async def fetch_defillama_fee_universe(
    *,
    min_7d_fees_usd: Decimal = DEFAULT_MIN_FEES_7D_USD,
) -> tuple[list[DefiLlamaFeeProtocol], list[DefiLlamaFeeProtocol], bytes]:
    """Fetch all ~3,450 DeFi fee-generating protocols in one $0 keyless GET."""
    resp = await proxy_aware_get(
        "https://api.llama.fi/overview/fees",
        allow_hosts={"api.llama.fi"},
        params={"excludeTotalDataChart": "true", "excludeTotalDataChartBreakdown": "true"},
        timeout_s=25.0,
    )
    if resp.status_code != 200 or not isinstance(resp.data, dict):
        raise RuntimeError(f"DefiLlama overview/fees HTTP {resp.status_code}")
    all_p, liq_p = parse_defillama_fee_overview(resp.data, min_7d_fees_usd=min_7d_fees_usd)
    return all_p, liq_p, resp.content


# --- CRUX-29: Dynamic 235-Perp Universe Auto-Bridge (Fail-Closed DefiLlama Protocol Catalog) ---
_DYNAMIC_CATALOG_CACHE_KEY = "defillama_protocol_catalog_v2"
_DYNAMIC_CATALOG_TTL_SEC = 86400  # 24 hours
_NON_PROTOCOL_BASE_SYMBOLS = frozenset({"BTC", "ETH", "SOL", "USDT", "USDC", "DAI", "FDUSD", "USDE"})


@dataclass(frozen=True)
class DynamicProtocolMeta:
    symbol: str
    defillama_slug: str
    name: str
    category: str
    tvl_usd: Decimal
    chains: tuple[str, ...]
    gecko_id: str | None = None
    child_slugs: tuple[str, ...] = ()

    @property
    def slug_candidates(self) -> tuple[str, ...]:
        """Ordered unique DefiLlama slug candidates (canonical parent slug first, then original child slugs)."""
        return tuple(dict.fromkeys([self.defillama_slug, *self.child_slugs]))


@dataclass(frozen=True)
class DynamicProtocolCatalog:
    """Fail-closed dynamic ticker -> DefiLlama protocol bridge covering all liquid HL perps."""

    by_symbol: dict[str, DynamicProtocolMeta]
    ambiguous_symbols: frozenset[str]

    def match_symbol(self, symbol: str) -> DynamicProtocolMeta | None:
        sym = symbol.strip().upper()
        if not sym or sym in _NON_PROTOCOL_BASE_SYMBOLS or sym in self.ambiguous_symbols:
            return None
        return self.by_symbol.get(sym)


def parse_defillama_protocol_catalog(payload: Any) -> DynamicProtocolCatalog:
    """Build a strictly fail-closed symbol -> DefiLlama slug map (rejects any multi-protocol ticker collision)."""
    if not isinstance(payload, list):
        return DynamicProtocolCatalog(by_symbol={}, ambiguous_symbols=frozenset())

    buckets: dict[str, list[DynamicProtocolMeta]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            raw_sym = str(item.get("symbol") or "").strip().upper()
            slug = str(item.get("slug") or "").strip().lower()
            if not raw_sym or raw_sym in {"-", "NONE", "N/A"} or not slug:
                continue
            if len(raw_sym) > 16 or not all(ch.isalnum() or ch in {"_", "-"} for ch in raw_sym):
                continue
            parent_raw = str(item.get("parentProtocol") or "").strip().lower()
            canonical_slug = parent_raw.removeprefix("parent#") if parent_raw.startswith("parent#") else slug
            tvl = max(Decimal("0"), to_decimal(item.get("tvl")))
            raw_chains = item.get("chains")
            chains = (
                tuple(sorted({str(c) for c in raw_chains if isinstance(c, str) and c.strip()}))
                if isinstance(raw_chains, list)
                else ()
            )
            gecko = str(item.get("gecko_id") or "").strip().lower() or None
            child_slugs = (slug,) if slug != canonical_slug else ()
            meta = DynamicProtocolMeta(
                symbol=raw_sym,
                defillama_slug=canonical_slug,
                name=str(item.get("name") or canonical_slug),
                category=str(item.get("category") or "DeFi"),
                tvl_usd=tvl.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN),
                chains=chains,
                gecko_id=gecko,
                child_slugs=child_slugs,
            )
            buckets.setdefault(raw_sym, []).append(meta)
        except Exception:
            continue

    by_symbol: dict[str, DynamicProtocolMeta] = {}
    ambiguous: set[str] = set()
    for sym, items in buckets.items():
        # Unify sibling protocol versions sharing the exact same canonical parent slug (e.g. aave-v2 & aave-v3 -> aave)
        dedup: dict[str, DynamicProtocolMeta] = {}
        child_slugs_by_canonical: dict[str, list[str]] = {}
        for m in items:
            c_list = child_slugs_by_canonical.setdefault(m.defillama_slug, [])
            for cs in m.child_slugs:
                if cs and cs not in c_list:
                    c_list.append(cs)
            prev = dedup.get(m.defillama_slug)
            if prev is None or m.tvl_usd > prev.tvl_usd:
                dedup[m.defillama_slug] = m
        uniq = sorted(dedup.values(), key=lambda x: x.tvl_usd, reverse=True)
        if len(uniq) == 1:
            winner = uniq[0]
            if winner.tvl_usd >= Decimal("1000000") or winner.gecko_id:
                merged_children = tuple(child_slugs_by_canonical.get(winner.defillama_slug, []))
                by_symbol[sym] = DynamicProtocolMeta(
                    symbol=winner.symbol,
                    defillama_slug=winner.defillama_slug,
                    name=winner.name,
                    category=winner.category,
                    tvl_usd=winner.tvl_usd,
                    chains=winner.chains,
                    gecko_id=winner.gecko_id,
                    child_slugs=merged_children,
                )
        elif len(uniq) >= 2:
            # Strict fail-closed policy: never guess identity by TVL dominance across distinct protocols
            ambiguous.add(sym)

    return DynamicProtocolCatalog(by_symbol=by_symbol, ambiguous_symbols=frozenset(ambiguous))


async def fetch_defillama_protocol_catalog(
    *,
    store: Any | None = None,
    use_cache: bool = True,
) -> DynamicProtocolCatalog:
    """Fetch & 24h-cache DefiLlama `/protocols` catalog for dynamic 235-perp auto-bridging ($0)."""
    import json
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    if use_cache and store is not None:
        raw = store.get_state(_DYNAMIC_CATALOG_CACHE_KEY)
        if raw:
            try:
                doc = json.loads(raw)
                ts = datetime.fromisoformat(str(doc["cached_at_utc"]))
                if now - ts <= timedelta(seconds=_DYNAMIC_CATALOG_TTL_SEC):
                    by_sym: dict[str, DynamicProtocolMeta] = {}
                    for sym, v in (doc.get("by_symbol") or {}).items():
                        by_sym[sym] = DynamicProtocolMeta(
                            symbol=sym,
                            defillama_slug=str(v["defillama_slug"]),
                            name=str(v["name"]),
                            category=str(v["category"]),
                            tvl_usd=to_decimal(v["tvl_usd"]),
                            chains=tuple(v.get("chains") or ()),
                            gecko_id=v.get("gecko_id"),
                            child_slugs=tuple(v.get("child_slugs") or ()),
                        )
                    return DynamicProtocolCatalog(
                        by_symbol=by_sym,
                        ambiguous_symbols=frozenset(doc.get("ambiguous_symbols") or ()),
                    )
            except Exception:
                pass

    try:
        resp = await proxy_aware_get(
            "https://api.llama.fi/protocols",
            allow_hosts={"api.llama.fi"},
            timeout_s=25.0,
        )
        if resp.status_code == 200 and isinstance(resp.data, list):
            cat = parse_defillama_protocol_catalog(resp.data)
            if store is not None and cat.by_symbol:
                payload = {
                    "cached_at_utc": now.isoformat(),
                    "by_symbol": {
                        sym: {
                            "defillama_slug": m.defillama_slug,
                            "name": m.name,
                            "category": m.category,
                            "tvl_usd": str(m.tvl_usd),
                            "chains": list(m.chains),
                            "gecko_id": m.gecko_id,
                            "child_slugs": list(m.child_slugs),
                        }
                        for sym, m in cat.by_symbol.items()
                    },
                    "ambiguous_symbols": sorted(cat.ambiguous_symbols),
                }
                store.set_state(_DYNAMIC_CATALOG_CACHE_KEY, json.dumps(payload, sort_keys=True))
            return cat
    except Exception:
        pass
    return DynamicProtocolCatalog(by_symbol={}, ambiguous_symbols=frozenset())
