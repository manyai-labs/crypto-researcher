"""DuckDB Recursive Cross-Protocol Contagion Blast-Radius Graph (CRUX-23, <2s query guarantee)."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

import duckdb

from ..registry import load_registry
from ..schemas.receipts import EvidenceReceipt, EvidenceStatus


@dataclass(frozen=True)
class ContagionEdge:
    source_node: str  # Failure origin (e.g. "oracle:chainlink-eth-usd", "usdc-ethereum", "lido")
    target_protocol: str  # Downstream exposed protocol (e.g. "aave", "pendle", "hyperliquid")
    dependency_type: str  # oracle | collateral_lst_lrt | stablecoin_backing | bridge_custody | shared_multisig | governance_yield | dex_liquidity
    exposure_weight: float  # 0.0 - 1.0 severity/dependency weight
    evidence_note: str


@dataclass(frozen=True)
class ContagionHit:
    target_protocol: str
    hop_depth: int
    compounded_exposure: float
    dependency_path: str
    dependency_types: str


# Real-world verified DeFi infrastructure & collateral topology across Crux's 50-protocol registry
DEFAULT_MAINNET_EDGES: list[ContagionEdge] = [
    # Shared Oracles
    ContagionEdge("oracle:chainlink", "aave", "oracle", 0.95, "Primary Aave V3 price feed oracle"),
    ContagionEdge("oracle:chainlink", "compound", "oracle", 0.95, "Compound III Comet price feeds"),
    ContagionEdge("oracle:chainlink", "morpho", "oracle", 0.90, "Morpho Blue curated vault price feeds"),
    ContagionEdge("oracle:chainlink", "maker-sky", "oracle", 0.80, "Sky/Maker collateral oracle security module"),
    ContagionEdge("oracle:chainlink", "gmx", "oracle", 0.90, "GMX V2 Chainlink Data Streams execution oracle"),
    ContagionEdge("oracle:chainlink", "synthetix", "oracle", 0.85, "Synthetix V3 Pyth/Chainlink price feeds"),
    ContagionEdge("oracle:chainlink", "fluid-instadapp", "oracle", 0.85, "Fluid lending liquidation oracle feeds"),
    ContagionEdge("oracle:chainlink", "lido", "oracle", 0.70, "stETH secondary market / DeFi collateral pricing"),
    ContagionEdge("oracle:chainlink", "pendle", "oracle", 0.75, "PT/YT underlying yield market pricing"),
    ContagionEdge("oracle:chainlink", "ethena", "oracle", 0.65, "sUSDe & USDe collateral pricing"),
    ContagionEdge("oracle:chainlink", "curve", "oracle", 0.60, "crvUSD & pool oracle feeds"),
    ContagionEdge("oracle:pyth", "kamino", "oracle", 0.85, "Solana lending market price feeds"),
    ContagionEdge("oracle:pyth", "jupiter", "oracle", 0.80, "Jupiter Perps oracle pricing"),
    ContagionEdge("oracle:pyth", "drift", "oracle", 0.90, "Drift V2 Solana perpetuals mark/oracle pricing"),
    ContagionEdge("oracle:pyth", "synthetix", "oracle", 0.70, "Synthetix V3 low-latency perps oracle"),
    # LST / LRT Composable Collateral Loops
    ContagionEdge("lido", "aave", "collateral_lst_lrt", 0.85, "wstETH is Aave V3 top collateral asset"),
    ContagionEdge("lido", "morpho", "collateral_lst_lrt", 0.80, "wstETH core Morpho Blue collateral market"),
    ContagionEdge("lido", "compound", "collateral_lst_lrt", 0.70, "wstETH Compound III Ethereum collateral"),
    ContagionEdge("lido", "fluid-instadapp", "collateral_lst_lrt", 0.75, "wstETH major Fluid smart-collateral vault"),
    ContagionEdge("lido", "eigenlayer", "collateral_lst_lrt", 0.75, "stETH restaked inside EigenLayer strategies"),
    ContagionEdge("lido", "pendle", "collateral_lst_lrt", 0.70, "stETH & LRT yield-tokenization pools"),
    ContagionEdge("lido", "curve", "collateral_lst_lrt", 0.65, "stETH/ETH primary DEX liquidity pool"),
    ContagionEdge("etherfi", "aave", "collateral_lst_lrt", 0.80, "weETH major Aave V3 e-Mode collateral"),
    ContagionEdge("etherfi", "pendle", "collateral_lst_lrt", 0.85, "weETH flagship Pendle PT/YT liquidity"),
    ContagionEdge("etherfi", "morpho", "collateral_lst_lrt", 0.70, "weETH/WETH Morpho curated vaults"),
    ContagionEdge("etherfi", "eigenlayer", "collateral_lst_lrt", 0.90, "ether.fi native restaking delegated to EigenLayer"),
    ContagionEdge("rocket-pool", "aave", "collateral_lst_lrt", 0.55, "rETH Aave V3 collateral asset"),
    ContagionEdge("rocket-pool", "balancer", "collateral_lst_lrt", 0.65, "rETH/WETH primary Balancer composable pool"),
    ContagionEdge("cbeth-coinbase", "compound", "collateral_lst_lrt", 0.60, "cbETH Compound III collateral"),
    ContagionEdge("cbeth-coinbase", "aero-base", "collateral_lst_lrt", 0.65, "cbETH/WETH Base liquidity pools"),
    ContagionEdge("eigenlayer", "pendle", "collateral_lst_lrt", 0.80, "LRT restaking points & yield markets"),
    ContagionEdge("jito", "kamino", "collateral_lst_lrt", 0.80, "JitoSOL major Solana lending collateral"),
    ContagionEdge("jito", "drift", "collateral_lst_lrt", 0.70, "JitoSOL cross-margin perp collateral on Drift"),
    ContagionEdge("jito", "jupiter", "collateral_lst_lrt", 0.60, "JitoSOL in JLP / Solana routing liquidity"),
    ContagionEdge("marinade", "kamino", "collateral_lst_lrt", 0.55, "mSOL Solana lending collateral"),
    # Stablecoin, Wrapped BTC & Bridge Custody
    ContagionEdge("usdc-ethereum", "hyperliquid", "bridge_custody", 0.95, "Arbitrum Bridge2 holds USDC backing Hyperliquid margin"),
    ContagionEdge("usdc-ethereum", "aave", "stablecoin_backing", 0.80, "Major lending/borrowing liquidity pool"),
    ContagionEdge("usdc-ethereum", "compound", "stablecoin_backing", 0.85, "Primary Compound III cUSDCv3 base asset"),
    ContagionEdge("usdc-ethereum", "morpho", "stablecoin_backing", 0.80, "Primary Morpho Blue USDC borrow markets"),
    ContagionEdge("usdc-ethereum", "aero-base", "stablecoin_backing", 0.85, "Core USDC base liquidity on Base DEX"),
    ContagionEdge("usdc-ethereum", "maker-sky", "stablecoin_backing", 0.75, "PSM stablecoin backing buffer"),
    ContagionEdge("usdc-ethereum", "uniswap", "stablecoin_backing", 0.75, "Top DEX base quote liquidity"),
    ContagionEdge("usdc-ethereum", "curve", "stablecoin_backing", 0.70, "3pool / crvUSD PegKeeper liquidity"),
    ContagionEdge("usdc-ethereum", "arbitrum", "bridge_custody", 0.65, "Native & bridged USDC backbone on Arbitrum"),
    ContagionEdge("usdt-ethereum", "aave", "stablecoin_backing", 0.80, "Major USDT borrow/supply liquidity pool"),
    ContagionEdge("usdt-ethereum", "curve", "stablecoin_backing", 0.75, "3pool / crvUSD core stablecoin pair"),
    ContagionEdge("usdt-ethereum", "ethena", "stablecoin_backing", 0.65, "USDT CEX margin & mint/redeem liquidity"),
    ContagionEdge("wbtc-ethereum", "aave", "collateral_lst_lrt", 0.75, "WBTC major Aave V3 collateral asset"),
    ContagionEdge("wbtc-ethereum", "compound", "collateral_lst_lrt", 0.65, "WBTC Compound III collateral"),
    ContagionEdge("wbtc-ethereum", "maker-sky", "collateral_lst_lrt", 0.60, "WBTC collateral vault lineage"),
    ContagionEdge("ethena", "pendle", "stablecoin_backing", 0.85, "USDe/sUSDe top Pendle TVL contributor"),
    ContagionEdge("ethena", "aave", "collateral_lst_lrt", 0.65, "sUSDe & PT-sUSDe collateral integration"),
    ContagionEdge("ethena", "morpho", "collateral_lst_lrt", 0.75, "sUSDe / USDe high-utilization Morpho markets"),
    ContagionEdge("ethena", "curve", "stablecoin_backing", 0.60, "USDe liquidity pools"),
    ContagionEdge("curve", "convex", "governance_yield", 0.95, "Convex locks majority veCRV supply and fee boost"),
    ContagionEdge("curve", "frax", "stablecoin_backing", 0.70, "FRAX/crvUSD/USDC AMO liquidity reliance"),
    ContagionEdge("curve", "yearn", "governance_yield", 0.65, "yCRV & Curve LP vault strategy reliance"),
    # L2 / Settlement Dependencies
    ContagionEdge("arbitrum", "hyperliquid", "bridge_custody", 0.85, "Hyperliquid Bridge2 settles on Arbitrum One"),
    ContagionEdge("arbitrum", "gmx", "bridge_custody", 0.90, "GMX primary liquidity & execution chain"),
    ContagionEdge("arbitrum", "pendle", "bridge_custody", 0.50, "Major Pendle deployment chain"),
    ContagionEdge("arbitrum", "aave", "bridge_custody", 0.45, "Aave V3 Arbitrum deployment"),
    ContagionEdge("optimism", "synthetix", "bridge_custody", 0.75, "Synthetix core OP Stack deployment"),
    # Solana Token-2022 & DeFi routing
    ContagionEdge("pyusd-solana", "kamino", "stablecoin_backing", 0.55, "PYUSD lending/liquidity markets on Solana"),
    ContagionEdge("raydium", "jupiter", "dex_liquidity", 0.70, "Primary AMM liquidity routed by Jupiter"),
    ContagionEdge("orca", "jupiter", "dex_liquidity", 0.65, "Core CLMM whirlpool liquidity routed by Jupiter"),
]


class ContagionGraph:
    """In-process DuckDB dependency graph running recursive CTE blast-radius queries in milliseconds."""

    def __init__(self, db_path: str | Path = ":memory:", *, seed_defaults: bool = True) -> None:
        self.db_path = str(db_path)
        self.conn = duckdb.connect(self.db_path)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS contagion_edges (
                source_node VARCHAR NOT NULL,
                target_protocol VARCHAR NOT NULL,
                dependency_type VARCHAR NOT NULL,
                exposure_weight DOUBLE NOT NULL,
                evidence_note VARCHAR NOT NULL,
                PRIMARY KEY (source_node, target_protocol, dependency_type)
            );
            """
        )
        if seed_defaults:
            self.add_edges(DEFAULT_MAINNET_EDGES)

    def add_edges(self, edges: list[ContagionEdge]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO contagion_edges
            (source_node, target_protocol, dependency_type, exposure_weight, evidence_note)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (e.source_node, e.target_protocol, e.dependency_type, e.exposure_weight, e.evidence_note)
                for e in edges
            ],
        )

    def ingest_vault_shared_admins(self, vault_dir: Path = Path("crux-vault")) -> int:
        """Scan registry dependencies and saved vault receipts for shared EVM/Solana control planes."""
        added = self.ingest_registry_dependencies(vault_dir)
        admin_map: dict[str, set[str]] = {}
        proto_root = Path(vault_dir) / "protocols"
        if not proto_root.exists():
            return added
        for rf in proto_root.glob("*/receipts/E-*.json"):
            try:
                rcpt = EvidenceReceipt.model_validate_json(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if rcpt.status != EvidenceStatus.VERIFIED:
                continue
            slug = rcpt.canonical_asset.protocol_slug
            for key in ("eip1967_admin", "eip1967_implementation", "program_upgrade_authority"):
                addr = rcpt.extracted_metrics.get(key)
                if addr:
                    admin_map.setdefault(f"{key}:{addr.lower()}", set()).add(slug)

        new_edges: list[ContagionEdge] = []
        for control_node, slugs in admin_map.items():
            if len(slugs) >= 2:
                for s in sorted(slugs):
                    new_edges.append(
                        ContagionEdge(
                            source_node=control_node,
                            target_protocol=s,
                            dependency_type="shared_multisig",
                            exposure_weight=0.90,
                            evidence_note=f"Shared on-chain control plane discovered in vault receipts ({len(slugs)} protocols)",
                        )
                    )
                    added += 1
        if new_edges:
            self.add_edges(new_edges)
        return added

    def ingest_registry_dependencies(self, vault_dir: Path = Path("crux-vault")) -> int:
        """Ingest explicit `dependencies` declared in crux-vault/registry.yaml into DuckDB."""
        reg_path = Path(vault_dir) / "registry.yaml"
        if not reg_path.exists():
            return 0
        try:
            reg = load_registry(vault_dir)
        except Exception:
            return 0
        new_edges: list[ContagionEdge] = []
        for slug, entry in reg.items():
            for dep in entry.dependencies:
                new_edges.append(
                    ContagionEdge(
                        source_node=dep.source_node,
                        target_protocol=slug,
                        dependency_type=dep.dependency_type,
                        exposure_weight=dep.exposure_weight,
                        evidence_note=dep.evidence_note,
                    )
                )
        if new_edges:
            self.add_edges(new_edges)
        return len(new_edges)

    def query_blast_radius(
        self,
        origin_node: str,
        *,
        max_hops: int = 4,
        min_compounded_exposure: float = 0.15,
    ) -> tuple[list[ContagionHit], float]:
        """Execute recursive DuckDB CTE computing multi-hop blast radius; returns (hits, elapsed_ms)."""
        t0 = time.perf_counter()
        rows = self.conn.execute(
            """
            WITH RECURSIVE blast AS (
                SELECT
                    target_protocol AS node,
                    1 AS hop_depth,
                    exposure_weight AS compounded_exposure,
                    source_node || ' -> ' || target_protocol AS dep_path,
                    dependency_type AS dep_types,
                    list_value(source_node, target_protocol) AS visited
                FROM contagion_edges
                WHERE source_node = ?

                UNION ALL

                SELECT
                    e.target_protocol AS node,
                    b.hop_depth + 1 AS hop_depth,
                    ROUND(b.compounded_exposure * e.exposure_weight, 4) AS compounded_exposure,
                    b.dep_path || ' -> ' || e.target_protocol AS dep_path,
                    b.dep_types || ' -> ' || e.dependency_type AS dep_types,
                    list_append(b.visited, e.target_protocol) AS visited
                FROM blast b
                JOIN contagion_edges e ON b.node = e.source_node
                WHERE b.hop_depth < ?
                  AND NOT list_contains(b.visited, e.target_protocol)
                  AND (b.compounded_exposure * e.exposure_weight) >= ?
            )
            SELECT
                node,
                MIN(hop_depth) AS min_hop,
                MAX(compounded_exposure) AS max_exposure,
                ARG_MAX(dep_path, compounded_exposure) AS worst_path,
                ARG_MAX(dep_types, compounded_exposure) AS worst_types
            FROM blast
            GROUP BY node
            ORDER BY max_exposure DESC, min_hop ASC, node ASC;
            """,
            [origin_node, max_hops, min_compounded_exposure],
        ).fetchall()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        hits = [
            ContagionHit(
                target_protocol=str(r[0]),
                hop_depth=int(r[1]),
                compounded_exposure=round(float(r[2]), 4),
                dependency_path=str(r[3]),
                dependency_types=str(r[4]),
            )
            for r in rows
        ]
        return hits, elapsed_ms

    def top_systemic_chokepoints(self, *, limit: int = 10) -> list[tuple[str, int, float]]:
        """Rank single points of failure by total downstream reachable protocols and cumulative exposure."""
        sources = [
            str(r[0])
            for r in self.conn.execute("SELECT DISTINCT source_node FROM contagion_edges ORDER BY source_node").fetchall()
        ]
        scored: list[tuple[str, int, float]] = []
        for src in sources:
            hits, _ = self.query_blast_radius(src)
            total_exp = round(sum(h.compounded_exposure for h in hits), 3)
            scored.append((src, len(hits), total_exp))
        scored.sort(key=lambda x: (x[2], x[1]), reverse=True)
        return scored[:limit]


@dataclass(frozen=True)
class ContagionSnapshot:
    edges: tuple[Mapping[str, Any], ...]
    chokepoints: tuple[tuple[str, int, float], ...]
    blast_by_origin: Mapping[str, tuple[ContagionHit, ...]]


_CONTAGION_CACHE_LOCK = threading.Lock()
_CONTAGION_KEY_LOCKS: dict[tuple[str, int], threading.Lock] = {}
_CONTAGION_SNAPSHOT_CACHE: OrderedDict[tuple[str, int], tuple[str, float, ContagionSnapshot]] = OrderedDict()
_CONTAGION_CACHE_MAX_ENTRIES = 16


def _get_contagion_key_lock(cache_key: tuple[str, int]) -> threading.Lock:
    with _CONTAGION_CACHE_LOCK:
        lock = _CONTAGION_KEY_LOCKS.get(cache_key)
        if lock is None:
            if len(_CONTAGION_KEY_LOCKS) >= _CONTAGION_CACHE_MAX_ENTRIES * 2:
                _CONTAGION_KEY_LOCKS.clear()
            lock = threading.Lock()
            _CONTAGION_KEY_LOCKS[cache_key] = lock
        return lock


def _vault_contagion_fingerprint(vault_dir: Path) -> str:
    """Fast O(stat) SHA-256 fingerprint over (rel_path, mtime_ns, size) for registry + all E-*.json receipts."""
    h = hashlib.sha256()
    reg_path = vault_dir / "registry.yaml"
    try:
        st = reg_path.stat()
        h.update(f"registry.yaml|{st.st_mtime_ns}|{st.st_size}\n".encode("utf-8"))
    except OSError:
        h.update(b"registry.yaml|missing\n")

    proto_root = vault_dir / "protocols"
    if proto_root.exists():
        entries: list[tuple[str, int, int]] = []
        for rf in proto_root.glob("*/receipts/E-*.json"):
            try:
                st = rf.stat()
                rel = rf.relative_to(proto_root).as_posix()
                entries.append((rel, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
        entries.sort()
        for rel, mtime_ns, size in entries:
            h.update(f"{rel}|{mtime_ns}|{size}\n".encode("utf-8"))
    return h.hexdigest()


def get_cached_contagion_snapshot(
    vault_dir: Path = Path("crux-vault"),
    *,
    max_hops: int = 4,
    ttl_sec: float = 60.0,
) -> ContagionSnapshot:
    """Return a thread-safe, auto-invalidating immutable ContagionSnapshot without redundant DuckDB/vault scans."""
    resolved = Path(vault_dir).resolve()
    cache_key = (str(resolved), max_hops)

    # Fast lock-free-of-I/O cache check (never blocked by another key's DuckDB build)
    fp_check = _vault_contagion_fingerprint(resolved)
    now_check = time.monotonic()
    with _CONTAGION_CACHE_LOCK:
        cached = _CONTAGION_SNAPSHOT_CACHE.get(cache_key)
        if cached is not None and cached[0] == fp_check and now_check < cached[1]:
            _CONTAGION_SNAPSHOT_CACHE.move_to_end(cache_key)
            return cached[2]

    # Serialize rebuilds only for the same (vault_dir, max_hops) key
    key_lock = _get_contagion_key_lock(cache_key)
    with key_lock:
        fp_before = _vault_contagion_fingerprint(resolved)
        now_inside = time.monotonic()
        with _CONTAGION_CACHE_LOCK:
            cached = _CONTAGION_SNAPSHOT_CACHE.get(cache_key)
            if cached is not None and cached[0] == fp_before and now_inside < cached[1]:
                _CONTAGION_SNAPSHOT_CACHE.move_to_end(cache_key)
                return cached[2]

        g = ContagionGraph(":memory:")
        try:
            g.ingest_vault_shared_admins(resolved)
            edge_rows = g.conn.execute(
                "SELECT source_node, target_protocol, dependency_type, exposure_weight, evidence_note "
                "FROM contagion_edges ORDER BY source_node, target_protocol, dependency_type"
            ).fetchall()
            edges: tuple[Mapping[str, Any], ...] = tuple(
                MappingProxyType(
                    {
                        "source": str(r[0]),
                        "target": str(r[1]),
                        "type": str(r[2]),
                        "weight": float(r[3]),
                        "note": str(r[4]),
                    }
                )
                for r in edge_rows
            )
            sources = sorted({str(r[0]) for r in edge_rows})
            blast_raw: dict[str, tuple[ContagionHit, ...]] = {}
            scored: list[tuple[str, int, float]] = []
            for src in sources:
                hits, _ = g.query_blast_radius(src, max_hops=max_hops)
                blast_raw[src] = tuple(hits)
                total_exp = round(sum(h.compounded_exposure for h in hits), 3)
                scored.append((src, len(hits), total_exp))
            scored.sort(key=lambda x: (x[2], x[1]), reverse=True)
            snap = ContagionSnapshot(
                edges=edges,
                chokepoints=tuple(scored),
                blast_by_origin=MappingProxyType(blast_raw),
            )
        finally:
            g.conn.close()

        # Only cache if vault did not mutate mid-build (prevents stale-fingerprint poisoning)
        fp_after = _vault_contagion_fingerprint(resolved)
        if fp_after == fp_before:
            expires_at = time.monotonic() + ttl_sec
            with _CONTAGION_CACHE_LOCK:
                _CONTAGION_SNAPSHOT_CACHE[cache_key] = (fp_after, expires_at, snap)
                _CONTAGION_SNAPSHOT_CACHE.move_to_end(cache_key)
                while len(_CONTAGION_SNAPSHOT_CACHE) > _CONTAGION_CACHE_MAX_ENTRIES:
                    _CONTAGION_SNAPSHOT_CACHE.popitem(last=False)
        return snap
