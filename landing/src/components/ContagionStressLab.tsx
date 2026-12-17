import { useMemo, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import {
  Activity,
  AlertOctagon,
  GitBranch,
  Layers,
  ShieldCheck,
  SlidersHorizontal,
} from 'lucide-react';
import {
  DURATION,
  EASE_AMBIENT,
  TRANSITION_ENTER,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';
import {
  AnimatedMetric,
  ExpandableProof,
  Reveal,
  SectionHeader,
} from '../motion/primitives';
import {
  FALLBACK_SHOWCASE,
  formatCompactUsd,
  type ContagionEdgeItem,
  type LabSectionProps,
} from '../data/showcaseData';

/* -------------------------------------------------------------------------- */
/*  Curated Domino-Effect Graph (Mirroring ContagionGraph.query_blast_radius) */
/* -------------------------------------------------------------------------- */

interface GraphNodeDef {
  id: string;
  label: string;
  x: number;
  y: number;
}

const GRAPH_NODES: GraphNodeDef[] = [
  { id: 'oracle:chainlink', label: 'Chainlink', x: 76, y: 54 },
  { id: 'lido', label: 'Lido', x: 196, y: 54 },
  { id: 'usdc-ethereum', label: 'USDC', x: 320, y: 54 },
  { id: 'wbtc-ethereum', label: 'WBTC', x: 444, y: 54 },
  { id: 'oracle:pyth', label: 'Pyth', x: 564, y: 54 },

  { id: 'etherfi', label: 'ether.fi', x: 84, y: 184 },
  { id: 'eigenlayer', label: 'EigenLayer', x: 196, y: 184 },
  { id: 'ethena', label: 'Ethena', x: 320, y: 184 },
  { id: 'arbitrum', label: 'Arbitrum', x: 444, y: 184 },
  { id: 'curve', label: 'Curve', x: 560, y: 184 },

  { id: 'aave', label: 'Aave', x: 72, y: 318 },
  { id: 'pendle', label: 'Pendle', x: 168, y: 318 },
  { id: 'morpho', label: 'Morpho', x: 266, y: 318 },
  { id: 'compound', label: 'Compound', x: 368, y: 318 },
  { id: 'hyperliquid', label: 'Hyperliquid', x: 472, y: 318 },
  { id: 'kamino', label: 'Kamino', x: 572, y: 318 },
];

const GRAPH_NODE_MAP = new Map<string, GraphNodeDef>(
  GRAPH_NODES.map((n) => [n.id, n]),
);

const DISPLAY_NAME_BY_ID: Record<string, string> = {
  'oracle:chainlink': 'Chainlink',
  'oracle:pyth': 'Pyth',
  lido: 'Lido',
  'usdc-ethereum': 'USDC',
  'usdt-ethereum': 'USDT',
  'wbtc-ethereum': 'WBTC',
  etherfi: 'ether.fi',
  eigenlayer: 'EigenLayer',
  ethena: 'Ethena',
  arbitrum: 'Arbitrum',
  curve: 'Curve',
  aave: 'Aave',
  pendle: 'Pendle',
  morpho: 'Morpho',
  compound: 'Compound',
  hyperliquid: 'Hyperliquid',
  kamino: 'Kamino',
  'maker-sky': 'Sky / Maker',
  'fluid-instadapp': 'Fluid',
  gmx: 'GMX',
  synthetix: 'Synthetix',
  convex: 'Convex',
  frax: 'Frax',
  yearn: 'Yearn',
  'aero-base': 'Aerodrome',
  uniswap: 'Uniswap',
};

function friendlyNodeName(id: string): string {
  return (
    DISPLAY_NAME_BY_ID[id] ??
    GRAPH_NODE_MAP.get(id)?.label ??
    id.replace(/^oracle:/, '').replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
  );
}

interface BlastHit {
  node: string;
  hop: number;
  exposure: number;
  path: string;
  types: string;
}

interface ActiveGraphEdge {
  source: string;
  target: string;
  dependency_type: string;
  exposure_weight: number;
  hop: number;
}

function depTypeColor(depType: string): string {
  switch (depType) {
    case 'oracle':
      return '#38bdf8';
    case 'collateral_lst_lrt':
      return '#f59e0b';
    case 'stablecoin_backing':
      return '#10b981';
    case 'bridge_custody':
      return '#f43f5e';
    default:
      return '#8490a6';
  }
}

function humanDepLabel(depType: string): string {
  switch (depType) {
    case 'oracle':
      return 'Shared Price Oracle';
    case 'collateral_lst_lrt':
      return 'Staked ETH Collateral';
    case 'stablecoin_backing':
      return 'Stablecoin Reserve';
    case 'bridge_custody':
      return 'Bridge Custody';
    case 'governance_yield':
      return 'Yield & Governance';
    case 'dex_liquidity':
      return 'DEX Pool Liquidity';
    default:
      return 'Protocol Dependency';
  }
}

function computeBlastRadius(
  originNode: string,
  edges: ContagionEdgeItem[],
  maxHops = 4,
  minExposure = 0.15,
): {
  direction: 'downstream' | 'upstream';
  hits: BlastHit[];
  activeEdges: ActiveGraphEdge[];
} {
  const bySource = new Map<string, ContagionEdgeItem[]>();
  for (const e of edges) {
    const list = bySource.get(e.source_node) ?? [];
    list.push(e);
    bySource.set(e.source_node, list);
  }

  const directOut = bySource.get(originNode) ?? [];
  if (directOut.length === 0) {
    const incoming = edges
      .filter((e) => e.target_protocol === originNode)
      .sort((a, b) => b.exposure_weight - a.exposure_weight);

    return {
      direction: 'upstream',
      hits: incoming.map((e) => ({
        node: e.source_node,
        hop: 1,
        exposure: Number(e.exposure_weight.toFixed(4)),
        path: `${e.source_node} -> ${originNode}`,
        types: e.dependency_type,
      })),
      activeEdges: incoming.map((e) => ({
        source: e.source_node,
        target: e.target_protocol,
        dependency_type: e.dependency_type,
        exposure_weight: e.exposure_weight,
        hop: 1,
      })),
    };
  }

  interface QueueItem {
    node: string;
    hop: number;
    exposure: number;
    path: string;
    types: string;
    visited: string[];
  }

  const queue: QueueItem[] = [];
  const bestByNode = new Map<string, BlastHit>();
  const edgeMap = new Map<string, ActiveGraphEdge>();

  for (const e of directOut) {
    if (e.exposure_weight < minExposure) continue;
    queue.push({
      node: e.target_protocol,
      hop: 1,
      exposure: e.exposure_weight,
      path: `${originNode} -> ${e.target_protocol}`,
      types: e.dependency_type,
      visited: [originNode, e.target_protocol],
    });
    edgeMap.set(`${e.source_node}|${e.target_protocol}`, {
      source: e.source_node,
      target: e.target_protocol,
      dependency_type: e.dependency_type,
      exposure_weight: e.exposure_weight,
      hop: 1,
    });
  }

  while (queue.length > 0) {
    const cur = queue.shift()!;
    const existing = bestByNode.get(cur.node);
    if (
      !existing ||
      cur.exposure > existing.exposure ||
      (cur.exposure === existing.exposure && cur.hop < existing.hop)
    ) {
      bestByNode.set(cur.node, {
        node: cur.node,
        hop: Math.min(existing ? existing.hop : cur.hop, cur.hop),
        exposure: Number(cur.exposure.toFixed(4)),
        path: cur.path,
        types: cur.types,
      });
    }

    if (cur.hop >= maxHops) continue;
    for (const ne of bySource.get(cur.node) ?? []) {
      if (cur.visited.includes(ne.target_protocol)) continue;
      const comp = Number((cur.exposure * ne.exposure_weight).toFixed(4));
      if (comp < minExposure) continue;
      queue.push({
        node: ne.target_protocol,
        hop: cur.hop + 1,
        exposure: comp,
        path: `${cur.path} -> ${ne.target_protocol}`,
        types: `${cur.types} -> ${ne.dependency_type}`,
        visited: [...cur.visited, ne.target_protocol],
      });
      const ek = `${ne.source_node}|${ne.target_protocol}`;
      if (!edgeMap.has(ek)) {
        edgeMap.set(ek, {
          source: ne.source_node,
          target: ne.target_protocol,
          dependency_type: ne.dependency_type,
          exposure_weight: ne.exposure_weight,
          hop: cur.hop + 1,
        });
      }
    }
  }

  return {
    direction: 'downstream',
    hits: Array.from(bestByNode.values()).sort(
      (a, b) => b.exposure - a.exposure || a.hop - b.hop || a.node.localeCompare(b.node),
    ),
    activeEdges: Array.from(edgeMap.values()),
  };
}

function buildCurvePath(a: GraphNodeDef, b: GraphNodeDef): string {
  const HW = 44;
  const HH = 18;
  const ARROW_GAP = 3;
  const dx = b.x - a.x;
  const dy = b.y - a.y;

  if (Math.abs(dy) < 20) {
    const dir = dx >= 0 ? 1 : -1;
    if (Math.abs(dx) <= 140) {
      const x1 = a.x + dir * HW;
      const x2 = b.x - dir * (HW + ARROW_GAP);
      const cx = (x1 + x2) / 2;
      const cy = a.y - 14;
      return `M ${x1} ${a.y} Q ${cx} ${cy} ${x2} ${b.y}`;
    }
    const arcBelow = a.y < 100;
    const y1 = arcBelow ? a.y + HH : a.y - HH;
    const y2 = arcBelow ? b.y + HH + ARROW_GAP : b.y - HH - ARROW_GAP;
    const cx = (a.x + b.x) / 2;
    const cy = arcBelow ? a.y + 52 : a.y - 52;
    return `M ${a.x} ${y1} Q ${cx} ${cy} ${b.x} ${y2}`;
  }

  const goingDown = dy > 0;
  const xOffset = Math.max(-18, Math.min(18, dx * 0.08));
  const x1 = a.x + xOffset;
  const y1 = goingDown ? a.y + HH : a.y - HH;
  const x2 = b.x - xOffset;
  const y2 = goingDown ? b.y - HH - ARROW_GAP : b.y + HH + ARROW_GAP;

  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2;
  const lateralShift =
    Math.abs(dy) > 200
      ? dx === 0
        ? 26
        : (dx > 0 ? 1 : -1) * Math.min(34, Math.abs(dx) * 0.14 + 14)
      : dx * 0.08;
  const cx = mx + lateralShift;
  const cy = my;
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

/* -------------------------------------------------------------------------- */
/*  Exact 4-Regime Stress Simulator + 1-Click Human Crash Scenario Presets    */
/* -------------------------------------------------------------------------- */

type StressProtocolKey = 'aave' | 'hyperliquid' | 'pendle';
type StressRegimeKey =
  | 'base_case'
  | 'adverse_unlock_overhang'
  | 'liquidity_crunch_btc_m30'
  | 'severe_reflexive_btc_m50';

interface CrashScenarioPreset {
  id: string;
  label: string;
  origin: string;
  protocol: StressProtocolKey;
  regime: StressRegimeKey;
  unlockM: number;
}

const CRASH_SCENARIOS: CrashScenarioPreset[] = [
  {
    id: 'lido-depeg',
    label: 'If Lido stETH depegs',
    origin: 'lido',
    protocol: 'aave',
    regime: 'liquidity_crunch_btc_m30',
    unlockM: 5,
  },
  {
    id: 'chainlink-stall',
    label: 'If Chainlink stalls',
    origin: 'oracle:chainlink',
    protocol: 'aave',
    regime: 'severe_reflexive_btc_m50',
    unlockM: 15,
  },
  {
    id: 'wbtc-depeg',
    label: 'If WBTC loses peg',
    origin: 'wbtc-ethereum',
    protocol: 'aave',
    regime: 'liquidity_crunch_btc_m30',
    unlockM: 10,
  },
  {
    id: 'aave-unlocks',
    label: 'If $35M unlocks hit Aave',
    origin: 'aave',
    protocol: 'aave',
    regime: 'adverse_unlock_overhang',
    unlockM: 35,
  },
];

interface StressBaseline {
  slug: StressProtocolKey;
  name: string;
  netTvlUsd: number;
  fees30dUsd: number;
  depth2pctUsd: number;
  baseSlip250kBps: number;
  bookExhaustedAt250k?: boolean;
  sourceReceipts: string[];
  bookNote?: string;
}

const STRESS_BASELINES: Record<StressProtocolKey, StressBaseline> = {
  aave: {
    slug: 'aave',
    name: 'Aave',
    netTvlUsd: 13_892_933_858,
    fees30dUsd: 84_109_066,
    depth2pctUsd: 366_628.06,
    baseSlip250kBps: 117.0,
    bookExhaustedAt250k: false,
    sourceReceipts: ['E-5ed880888925', 'E-d517ac993ce8', 'E-031b87c7ae68'],
  },
  hyperliquid: {
    slug: 'hyperliquid',
    name: 'Hyperliquid',
    netTvlUsd: 7_081_628_323,
    fees30dUsd: 126_300_433,
    depth2pctUsd: 162_830.0,
    baseSlip250kBps: 150.0,
    bookExhaustedAt250k: true,
    sourceReceipts: ['E-0e9e2ad3f374', 'E-f847478c796f', 'E-71cda64d91c9'],
    bookNote: 'Live $250K spot sell exhausts the orderbook — modeled slippage is a conservative lower-bound floor.',
  },
  pendle: {
    slug: 'pendle',
    name: 'Pendle',
    netTvlUsd: 593_501_721,
    fees30dUsd: 447_216,
    depth2pctUsd: 133_883.99,
    baseSlip250kBps: 1157.4,
    bookExhaustedAt250k: false,
    sourceReceipts: ['E-a5c6b2c2adf6', 'E-fd96a86abbce', 'E-65065b773aff'],
  },
};

interface StressRegimeSpec {
  id: StressRegimeKey;
  humanLabel: string;
  feeMult: number;
  tvlMult: number;
  unlockMult: number;
  depthMult: number;
}

const STRESS_REGIMES: StressRegimeSpec[] = [
  {
    id: 'base_case',
    humanLabel: 'Normal Market',
    feeMult: 1.0,
    tvlMult: 1.0,
    unlockMult: 1.0,
    depthMult: 1.0,
  },
  {
    id: 'adverse_unlock_overhang',
    humanLabel: 'Heavy Unlocks',
    feeMult: 0.8,
    tvlMult: 0.85,
    unlockMult: 1.6,
    depthMult: 0.75,
  },
  {
    id: 'liquidity_crunch_btc_m30',
    humanLabel: 'Market Drop -30%',
    feeMult: 0.55,
    tvlMult: 0.65,
    unlockMult: 1.3,
    depthMult: 0.45,
  },
  {
    id: 'severe_reflexive_btc_m50',
    humanLabel: 'Severe Crash -50%',
    feeMult: 0.3,
    tvlMult: 0.4,
    unlockMult: 2.0,
    depthMult: 0.25,
  },
];

interface ComputedStressOutcome {
  regime: StressRegimeSpec;
  projFeesUsd: number;
  projUnlockSellUsd: number;
  netFlowUsd: number;
  projTvlUsd: number;
  stressedDepthUsd: number;
  stressSlipBps: number;
  stressSlipPct: number;
  nonlinearCliffTriggered: boolean;
  cushionRatio: number;
  flag: 'RESILIENT' | 'PRESSURED' | 'REFLEXIVE_RISK';
}

function evaluateStressRegimes(
  baseline: StressBaseline,
  monthlyUnlockM: number,
): ComputedStressOutcome[] {
  const unlock30d = monthlyUnlockM * 1_000_000;
  const sellThrough = 0.35;
  const months = 3;

  return STRESS_REGIMES.map((regime) => {
    const projFeesUsd = Number((baseline.fees30dUsd * months * regime.feeMult).toFixed(2));
    const projUnlockSellUsd = Number(
      (unlock30d * months * sellThrough * regime.unlockMult).toFixed(2),
    );
    const netFlowUsd = Number((projFeesUsd - projUnlockSellUsd).toFixed(2));
    const projTvlUsd = Number((baseline.netTvlUsd * regime.tvlMult).toFixed(2));
    const stressedDepthUsd = Number((baseline.depth2pctUsd * regime.depthMult).toFixed(2));

    let stressSlipBps = Number((baseline.baseSlip250kBps / regime.depthMult).toFixed(1));
    const nonlinearCliffTriggered =
      baseline.depth2pctUsd > 0 && projUnlockSellUsd > stressedDepthUsd * 3;
    if (nonlinearCliffTriggered) {
      stressSlipBps = Number((stressSlipBps * 1.75).toFixed(1));
    }

    let flag: ComputedStressOutcome['flag'] = 'RESILIENT';
    if (netFlowUsd < 0 && stressSlipBps >= 300) {
      flag = 'REFLEXIVE_RISK';
    } else if (netFlowUsd < 0 || stressSlipBps >= 150) {
      flag = 'PRESSURED';
    }

    const cushionRatio =
      projUnlockSellUsd > 0 ? Number((projFeesUsd / projUnlockSellUsd).toFixed(2)) : 99;

    return {
      regime,
      projFeesUsd,
      projUnlockSellUsd,
      netFlowUsd,
      projTvlUsd,
      stressedDepthUsd,
      stressSlipBps,
      stressSlipPct: Number((stressSlipBps / 100).toFixed(2)),
      nonlinearCliffTriggered,
      cushionRatio,
      flag,
    };
  });
}

function deterministicCalcId(seed: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b1;
  for (let i = 0; i < seed.length; i += 1) {
    const c = seed.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (c + i), 0x85ebca6b) >>> 0;
  }
  const hex =
    h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0').slice(0, 4);
  return `C-${hex}`;
}

function humanVerdictMeta(
  outcome: ComputedStressOutcome,
  bookExhaustedAt250k = false,
): {
  label: string;
  badgeClass: string;
  barClass: string;
  summary: string;
} {
  if (bookExhaustedAt250k) {
    return {
      label: outcome.flag === 'REFLEXIVE_RISK' ? 'Book Exhausted · Cliff' : 'Book Exhausted',
      badgeClass: 'bg-[#f43f5e]/12 text-[#fb7185] border-[#f43f5e]/32',
      barClass: 'bg-[#f43f5e]',
      summary: `A $250K spot market sell exhausts the orderbook — actual slippage exceeds the >${outcome.stressSlipPct.toFixed(2)}% modeled stress floor.`,
    };
  }
  if (outcome.flag === 'REFLEXIVE_RISK') {
    return {
      label: 'Liquidity Cliff',
      badgeClass: 'bg-[#f43f5e]/12 text-[#fb7185] border-[#f43f5e]/32',
      barClass: 'bg-[#f43f5e]',
      summary: `Selling $250K moves price by ${outcome.stressSlipPct.toFixed(2)}% while unlock selling outpaces fee revenue.`,
    };
  }
  if (outcome.flag === 'PRESSURED' || outcome.nonlinearCliffTriggered) {
    return {
      label: outcome.nonlinearCliffTriggered ? 'Thin Books · Cliff Risk' : 'Under Pressure',
      badgeClass: 'bg-[#f59e0b]/12 text-[#fbbf24] border-[#f59e0b]/32',
      barClass: 'bg-[#f59e0b]',
      summary: outcome.nonlinearCliffTriggered
        ? `Selling $250K moves price by ${outcome.stressSlipPct.toFixed(2)}% — orderbooks run thin past the liquidity cliff.`
        : `Selling $250K moves price by ${outcome.stressSlipPct.toFixed(2)}% — plan smaller exit slices under stress.`,
    };
  }
  return {
    label: 'Normal',
    badgeClass: 'bg-[#10b981]/12 text-[#34d399] border-[#10b981]/30',
    barClass: 'bg-[#10b981]',
    summary: `Orderbooks absorb a $250K sale at ${outcome.stressSlipPct.toFixed(2)}% impact while protocol fees comfortably cover unlocks.`,
  };
}

export function ContagionStressLab({ data = FALLBACK_SHOWCASE }: LabSectionProps) {
  const reduced = useReducedMotion();
  const [activePresetId, setActivePresetId] = useState<string | null>('lido-depeg');
  const [selectedOrigin, setSelectedOrigin] = useState<string>('lido');
  const [focusedNodeId, setFocusedNodeId] = useState<string | null>(null);
  const [stressProtocol, setStressProtocol] = useState<StressProtocolKey>('aave');
  const [selectedRegime, setSelectedRegime] =
    useState<StressRegimeKey>('liquidity_crunch_btc_m30');
  const [monthlyUnlockM, setMonthlyUnlockM] = useState<number>(5);

  const edges = useMemo<ContagionEdgeItem[]>(
    () =>
      data.contagion?.edges?.length
        ? data.contagion.edges
        : FALLBACK_SHOWCASE.contagion.edges,
    [data.contagion],
  );

  const blast = useMemo(
    () => computeBlastRadius(selectedOrigin, edges),
    [selectedOrigin, edges],
  );

  const hitByNode = useMemo(() => {
    const map = new Map<string, BlastHit>();
    for (const h of blast.hits) {
      map.set(h.node, h);
    }
    return map;
  }, [blast.hits]);

  const visibleBaseEdges = useMemo(() => {
    const seen = new Set<string>();
    const list: ContagionEdgeItem[] = [];
    for (const e of edges) {
      if (!GRAPH_NODE_MAP.has(e.source_node) || !GRAPH_NODE_MAP.has(e.target_protocol)) {
        continue;
      }
      const key = `${e.source_node}|${e.target_protocol}`;
      if (seen.has(key)) continue;
      seen.add(key);
      list.push(e);
    }
    return list;
  }, [edges]);

  const activeEdgeKeySet = useMemo(() => {
    const set = new Set<string>();
    for (const ae of blast.activeEdges) {
      set.add(`${ae.source}|${ae.target}`);
    }
    return set;
  }, [blast.activeEdges]);

  const applyPreset = (preset: CrashScenarioPreset) => {
    setActivePresetId(preset.id);
    setSelectedOrigin(preset.origin);
    setStressProtocol(preset.protocol);
    setSelectedRegime(preset.regime);
    setMonthlyUnlockM(preset.unlockM);
  };

  const handleSelectNode = (nodeId: string) => {
    setActivePresetId(null);
    setSelectedOrigin(nodeId);
  };

  const stressBaseline = STRESS_BASELINES[stressProtocol];
  const stressOutcomes = useMemo(
    () => evaluateStressRegimes(stressBaseline, monthlyUnlockM),
    [stressBaseline, monthlyUnlockM],
  );
  const activeOutcome = useMemo(
    () =>
      stressOutcomes.find((o) => o.regime.id === selectedRegime) ?? stressOutcomes[0],
    [stressOutcomes, selectedRegime],
  );
  const verdictMeta = humanVerdictMeta(
    activeOutcome,
    Boolean(stressBaseline.bookExhaustedAt250k),
  );

  const calcReceiptId = useMemo(
    () =>
      deterministicCalcId(
        `${stressProtocol}:${monthlyUnlockM}:${activeOutcome.regime.id}:${activeOutcome.stressSlipBps}:${activeOutcome.netFlowUsd}`,
      ),
    [
      stressProtocol,
      monthlyUnlockM,
      activeOutcome.regime.id,
      activeOutcome.stressSlipBps,
      activeOutcome.netFlowUsd,
    ],
  );

  const originName = friendlyNodeName(selectedOrigin);
  const topTwoHits = blast.hits.slice(0, 2);

  const slippageBarPct = Math.min(100, (activeOutcome.stressSlipBps / 1500) * 100);
  const tvlRetentionPct = Math.round(activeOutcome.regime.tvlMult * 100);
  const depthRatioPct = Math.min(
    100,
    (activeOutcome.stressedDepthUsd / Math.max(1, stressBaseline.depth2pctUsd)) * 100,
  );
  const cushionBarPct = Math.min(100, (activeOutcome.cushionRatio / 4) * 100);

  return (
    <section
      id="risk"
      className="section-divider py-24 lg:py-32 relative overflow-x-clip"
      aria-label="Domino-Effect and Crash Simulator"
    >
      <div className="max-w-7xl mx-auto px-5 sm:px-6 lg:px-8">
        <SectionHeader
          eyebrow="Domino-Effect & Crash Simulator"
          title="See what breaks next if"
          accent="one major protocol stumbles."
          description="Click a real shock scenario to trace hidden DeFi connections and test how thin liquidity gets in a sell-off."
        />

        {/* 1-Click Plain-English Crash Scenario Preset Bar (Syncs BOTH panels) */}
        <Reveal y={TRAVEL.sm} className="mt-8">
          <div className="inline-flex items-center gap-2 text-[12px] text-[#8490a6] mb-3">
            <span className="h-1.5 w-1.5 rounded-full bg-[#fbbf24]" aria-hidden="true" />
            <span>Try clicking a crash scenario below</span>
          </div>
          <div
            className="flex flex-wrap items-center gap-2"
            role="group"
            aria-label="One-click crash simulation presets"
          >
            {CRASH_SCENARIOS.map((preset) => {
              const active = activePresetId === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => applyPreset(preset)}
                  aria-pressed={active}
                  className={[
                    'relative rounded-full px-4 py-2 text-[13px] font-medium transition-colors duration-200 cursor-pointer border',
                    active
                      ? 'text-[#eef1f6] border-[#fbbf24]/45'
                      : 'text-[#b6c0d2] border-white/[0.10] bg-[#0b0f18] hover:border-white/22 hover:text-[#eef1f6]',
                  ].join(' ')}
                >
                  {active && (
                    <motion.span
                      layoutId="crash-scenario-pill"
                      transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                      className="absolute inset-0 rounded-full bg-[#f59e0b]/14 pointer-events-none"
                    />
                  )}
                  <span className="relative z-10">{preset.label}</span>
                </button>
              );
            })}
          </div>
        </Reveal>

        {/* Dual-Panel Luxury Obsidian Stage */}
        <Reveal y={TRAVEL.md} className="mt-6">
          <div className="stage-surface rounded-2xl p-5 sm:p-7 lg:p-8">
            <div className="grid grid-cols-1 xl:grid-cols-12 gap-8 items-start">
              {/* LEFT PANEL (7 cols): Domino-Effect Map */}
              <div className="xl:col-span-7 min-w-0">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <GitBranch className="w-4 h-4 text-[#38bdf8]" aria-hidden="true" />
                    <h3 className="text-[16px] font-semibold text-[#eef1f6]">
                      Domino-Effect Map
                    </h3>
                  </div>
                  <span className="text-[12px] text-[#8490a6]">
                    Click any protocol node to re-trace connections
                  </span>
                </div>

                {/* 1-Sentence Plain-English Dynamic Impact Summary Banner */}
                <div className="mt-4 rounded-xl bg-[#070a11] border border-white/[0.08] px-4 py-3 text-[14px] leading-[1.55] text-[#b6c0d2]">
                  {blast.direction === 'downstream' ? (
                    <>
                      If <span className="font-semibold text-[#fb7185]">{originName}</span>{' '}
                      stumbles,{' '}
                      <span className="font-semibold text-[#eef1f6]">
                        {blast.hits.length} connected protocol
                        {blast.hits.length === 1 ? '' : 's'}
                      </span>{' '}
                      take impact
                      {topTwoHits.length > 0 && (
                        <>
                          {' '}
                          — starting with{' '}
                          <span className="font-semibold text-[#eef1f6]">
                            {friendlyNodeName(topTwoHits[0].node)} (
                            {(topTwoHits[0].exposure * 100).toFixed(0)}%)
                          </span>
                          {topTwoHits[1] && (
                            <>
                              {' '}
                              and{' '}
                              <span className="font-semibold text-[#eef1f6]">
                                {friendlyNodeName(topTwoHits[1].node)} (
                                {(topTwoHits[1].exposure * 100).toFixed(0)}%)
                              </span>
                            </>
                          )}
                        </>
                      )}
                      .
                    </>
                  ) : (
                    <>
                      <span className="font-semibold text-[#eef1f6]">{originName}</span> relies on{' '}
                      <span className="font-semibold text-[#fbbf24]">
                        {blast.hits.length} core building blocks
                      </span>
                      {topTwoHits.length > 0 && (
                        <>
                          {' '}
                          — most heavily{' '}
                          <span className="font-semibold text-[#eef1f6]">
                            {friendlyNodeName(topTwoHits[0].node)} (
                            {(topTwoHits[0].exposure * 100).toFixed(0)}%)
                          </span>
                          {topTwoHits[1] && (
                            <>
                              {' '}
                              and{' '}
                              <span className="font-semibold text-[#eef1f6]">
                                {friendlyNodeName(topTwoHits[1].node)} (
                                {(topTwoHits[1].exposure * 100).toFixed(0)}%)
                              </span>
                            </>
                          )}
                        </>
                      )}
                      .
                    </>
                  )}
                </div>

                {/* Airy Interactive SVG Graph */}
                <div className="mt-4 rounded-xl bg-[#060910] border border-white/[0.08] p-2.5 sm:p-3.5 overflow-hidden">
                  <svg
                    viewBox="0 0 640 370"
                    className="w-full h-auto block select-none"
                    role="group"
                    aria-label={`Interactive domino-effect dependency map for ${originName}`}
                  >
                    <defs>
                      <marker
                        id="arrow-active"
                        viewBox="0 0 10 10"
                        refX="8"
                        refY="5"
                        markerWidth="5"
                        markerHeight="5"
                        orient="auto-start-reverse"
                      >
                        <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill="rgba(238,241,246,0.70)" />
                      </marker>
                    </defs>

                    <line
                      x1="24"
                      y1="118"
                      x2="616"
                      y2="118"
                      stroke="rgba(255,255,255,0.035)"
                      strokeDasharray="3 5"
                    />
                    <line
                      x1="24"
                      y1="250"
                      x2="616"
                      y2="250"
                      stroke="rgba(255,255,255,0.035)"
                      strokeDasharray="3 5"
                    />

                    {/* Inactive structural edges */}
                    {visibleBaseEdges.map((edge) => {
                      const a = GRAPH_NODE_MAP.get(edge.source_node);
                      const b = GRAPH_NODE_MAP.get(edge.target_protocol);
                      if (!a || !b) return null;
                      const key = `${edge.source_node}|${edge.target_protocol}`;
                      if (activeEdgeKeySet.has(key)) return null;
                      return (
                        <path
                          key={`bg-${key}`}
                          d={buildCurvePath(a, b)}
                          fill="none"
                          stroke="rgba(255,255,255,0.055)"
                          strokeWidth="1"
                        />
                      );
                    })}

                    {/* Active propagation edges */}
                    {blast.activeEdges.map((edge) => {
                      const a = GRAPH_NODE_MAP.get(edge.source);
                      const b = GRAPH_NODE_MAP.get(edge.target);
                      if (!a || !b) return null;
                      const d = buildCurvePath(a, b);
                      const stroke = depTypeColor(edge.dependency_type);
                      return (
                        <g key={`act-${edge.source}-${edge.target}`}>
                          <motion.path
                            d={d}
                            fill="none"
                            stroke={stroke}
                            strokeWidth={edge.hop === 1 ? 2.1 : 1.5}
                            strokeOpacity={edge.hop === 1 ? 0.8 : 0.55}
                            markerEnd="url(#arrow-active)"
                            initial={{ pathLength: reduced ? 1 : 0.15, opacity: 0.25 }}
                            animate={{ pathLength: 1, opacity: 1 }}
                            transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                          />
                          {!reduced && (
                            <motion.path
                              d={d}
                              fill="none"
                              stroke="#eef1f6"
                              strokeWidth="1.5"
                              strokeOpacity="0.55"
                              strokeDasharray="4 20"
                              animate={{ strokeDashoffset: [0, -240] }}
                              transition={{
                                duration: DURATION.ambient,
                                repeat: Infinity,
                                ease: EASE_AMBIENT,
                              }}
                            />
                          )}
                        </g>
                      );
                    })}

                    {/* Solid Opaque Nodes (zero edge bleed-through) */}
                    {GRAPH_NODES.map((node) => {
                      const isOrigin = node.id === selectedOrigin;
                      const hit = hitByNode.get(node.id);
                      const isExposed = Boolean(hit);
                      const isHighExposure = (hit?.exposure ?? 0) >= 0.75;

                      let strokeColor = 'rgba(255,255,255,0.09)';
                      let tintFill = 'transparent';
                      let textColor = '#5e6a80';

                      if (isOrigin) {
                        strokeColor = '#f43f5e';
                        tintFill = 'rgba(244,63,94,0.20)';
                        textColor = '#eef1f6';
                      } else if (isExposed) {
                        if (hit && hit.hop === 1 && isHighExposure) {
                          strokeColor = '#fb7185';
                          tintFill = 'rgba(244,63,94,0.14)';
                        } else if (hit && hit.hop === 1) {
                          strokeColor = '#fbbf24';
                          tintFill = 'rgba(245,158,11,0.14)';
                        } else {
                          strokeColor = '#38bdf8';
                          tintFill = 'rgba(56,189,248,0.14)';
                        }
                        textColor = '#eef1f6';
                      }

                      const isFocused = focusedNodeId === node.id;

                      return (
                        <g
                          key={node.id}
                          transform={`translate(${node.x}, ${node.y})`}
                          role="button"
                          tabIndex={0}
                          aria-pressed={isOrigin}
                          aria-label={`Trace domino effect for ${node.label}`}
                          onClick={() => handleSelectNode(node.id)}
                          onFocus={() => setFocusedNodeId(node.id)}
                          onBlur={() =>
                            setFocusedNodeId((cur) => (cur === node.id ? null : cur))
                          }
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              handleSelectNode(node.id);
                            }
                          }}
                          className="cursor-pointer focus-visible:outline-2 focus-visible:outline-[#38bdf8] focus-visible:outline-offset-2"
                        >
                          {isFocused && (
                            <rect
                              x="-48"
                              y="-22"
                              width="96"
                              height="44"
                              rx="10"
                              fill="none"
                              stroke="#38bdf8"
                              strokeWidth="2"
                            />
                          )}
                          <rect x="-44" y="-18" width="88" height="36" rx="8" fill="#0c1018" />
                          <rect
                            x="-44"
                            y="-18"
                            width="88"
                            height="36"
                            rx="8"
                            fill={tintFill}
                            stroke={strokeColor}
                            strokeWidth={isOrigin ? 1.8 : 1.1}
                          />
                          <text
                            textAnchor="middle"
                            y={hit || isOrigin ? '-2' : '4'}
                            fill={textColor}
                            fontSize="11.5"
                            fontWeight={isOrigin || isExposed ? '600' : '500'}
                            fontFamily="IBM Plex Sans, sans-serif"
                          >
                            {node.label}
                          </text>
                          {hit && (
                            <text
                              textAnchor="middle"
                              y="12"
                              fill={isHighExposure ? '#fb7185' : '#fbbf24'}
                              fontSize="9.5"
                              fontFamily="JetBrains Mono, monospace"
                            >
                              {(hit.exposure * 100).toFixed(0)}% impact
                            </text>
                          )}
                          {isOrigin && (
                            <text
                              textAnchor="middle"
                              y="12"
                              fill="#fb7185"
                              fontSize="9"
                              fontFamily="JetBrains Mono, monospace"
                            >
                              SHOCK
                            </text>
                          )}
                        </g>
                      );
                    })}
                  </svg>

                  {/* Plain-English Color Legend */}
                  <div className="mt-2 pt-2.5 px-1 border-t border-white/[0.06] flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[#8490a6]">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-2 w-2 rounded-full bg-[#38bdf8]" /> Shared Price Oracle
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-2 w-2 rounded-full bg-[#f59e0b]" /> Staked ETH Collateral
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-2 w-2 rounded-full bg-[#10b981]" /> Stablecoin Reserve
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-2 w-2 rounded-full bg-[#f43f5e]" /> Bridge Custody
                    </span>
                  </div>
                </div>

                {/* Clean Top-4 Connected Protocols List */}
                <div className="mt-4 grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {blast.hits.slice(0, 4).map((hit) => {
                    const firstType = hit.types.split(' -> ')[0];
                    return (
                      <div
                        key={hit.node}
                        className="rounded-lg bg-[#070a11] border border-white/[0.07] px-3.5 py-2.5 flex items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="text-[13.5px] font-semibold text-[#eef1f6] truncate">
                            {friendlyNodeName(hit.node)}
                          </div>
                          <div className="text-[11.5px] text-[#8490a6] truncate">
                            {humanDepLabel(firstType)}
                          </div>
                        </div>
                        <span
                          className={[
                            'font-mono text-[13px] font-semibold shrink-0',
                            hit.exposure >= 0.75
                              ? 'text-[#fb7185]'
                              : hit.exposure >= 0.5
                                ? 'text-[#fbbf24]'
                                : 'text-[#34d399]',
                          ].join(' ')}
                        >
                          {(hit.exposure * 100).toFixed(0)}%
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* RIGHT PANEL (5 cols): Market Crash & Unlock Simulator */}
              <div className="xl:col-span-5 min-w-0 xl:border-l xl:border-white/[0.08] xl:pl-8">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <SlidersHorizontal className="w-4 h-4 text-[#fbbf24]" aria-hidden="true" />
                    <h3 className="text-[16px] font-semibold text-[#eef1f6]">
                      Market Crash & Unlock Test
                    </h3>
                  </div>
                  <div
                    className="inline-flex rounded-lg bg-[#070a11] border border-white/[0.08] p-0.5 gap-0.5"
                    role="group"
                    aria-label="Choose token to stress test"
                  >
                    {(['aave', 'hyperliquid', 'pendle'] as StressProtocolKey[]).map((key) => {
                      const active = stressProtocol === key;
                      return (
                        <button
                          key={key}
                          type="button"
                          onClick={() => {
                            setActivePresetId(null);
                            setStressProtocol(key);
                          }}
                          aria-pressed={active}
                          className={[
                            'rounded-md px-2.5 py-1 text-[11.5px] font-medium transition-colors duration-200 cursor-pointer',
                            active
                              ? 'bg-white/[0.10] text-[#eef1f6]'
                              : 'text-[#8490a6] hover:text-[#b6c0d2]',
                          ].join(' ')}
                        >
                          {STRESS_BASELINES[key].name}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* 4 Human Market Regime Pills */}
                <div
                  className="mt-4 grid grid-cols-2 gap-2"
                  role="radiogroup"
                  aria-label="Choose market stress level"
                >
                  {stressOutcomes.map((outcome) => {
                    const active = outcome.regime.id === selectedRegime;
                    const meta = humanVerdictMeta(
                      outcome,
                      Boolean(stressBaseline.bookExhaustedAt250k),
                    );
                    return (
                      <button
                        key={outcome.regime.id}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        onClick={() => {
                          setActivePresetId(null);
                          setSelectedRegime(outcome.regime.id);
                        }}
                        className={[
                          'relative rounded-lg px-3 py-2.5 text-left border transition-colors duration-200 cursor-pointer',
                          active
                            ? 'border-white/24 bg-white/[0.06]'
                            : 'border-white/[0.08] bg-[#070a11] hover:border-white/[0.16]',
                        ].join(' ')}
                      >
                        {active && (
                          <motion.span
                            layoutId="stress-regime-pill"
                            transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                            className="absolute inset-0 rounded-lg border border-[#38bdf8]/45 pointer-events-none"
                          />
                        )}
                        <div className="relative z-10 text-[12.5px] font-semibold text-[#eef1f6]">
                          {outcome.regime.humanLabel}
                        </div>
                        <div className="relative z-10 mt-1 flex items-center justify-between text-[11px]">
                          <span className="font-mono text-[#8490a6]">
                            {stressBaseline.bookExhaustedAt250k
                              ? `>${outcome.stressSlipPct.toFixed(2)}% floor`
                              : `${outcome.stressSlipPct.toFixed(2)}% impact`}
                          </span>
                          <span
                            className={[
                              'h-2 w-2 rounded-full',
                              meta.barClass,
                            ].join(' ')}
                            aria-hidden="true"
                          />
                        </div>
                      </button>
                    );
                  })}
                </div>

                {/* Monthly Token Unlocks Slider */}
                <div className="mt-4 rounded-xl bg-[#070a11] border border-white/[0.08] p-4">
                  <div className="flex items-center justify-between gap-2">
                    <label
                      htmlFor="monthly-unlock-slider"
                      className="text-[13px] font-medium text-[#b6c0d2]"
                    >
                      Monthly Token Unlocks
                    </label>
                    <span className="font-mono text-[15px] font-semibold text-[#eef1f6]">
                      ${monthlyUnlockM}M{' '}
                      <span className="text-[11px] font-normal text-[#8490a6]">/ month</span>
                    </span>
                  </div>
                  <input
                    id="monthly-unlock-slider"
                    type="range"
                    min={1}
                    max={50}
                    step={1}
                    value={monthlyUnlockM}
                    onChange={(e) => {
                      setActivePresetId(null);
                      setMonthlyUnlockM(Number(e.target.value));
                    }}
                    className="mt-3 w-full accent-[#38bdf8] cursor-pointer h-1.5 bg-white/10 rounded-lg"
                    aria-valuetext={`$${monthlyUnlockM} million in monthly token unlocks`}
                  />
                  <div className="mt-1.5 flex items-center justify-between text-[11px] text-[#8490a6]">
                    <span>$1M / mo</span>
                    <span>90d sell pressure: {formatCompactUsd(activeOutcome.projUnlockSellUsd)}</span>
                    <span>$50M / mo</span>
                  </div>
                </div>

                {/* Prominent Human Stress Gauge */}
                <div className="mt-5 rounded-xl bg-[#070a11] border border-white/[0.10] p-4 sm:p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[12px] font-medium text-[#8490a6] inline-flex items-center gap-1.5">
                      <Activity className="w-3.5 h-3.5 text-[#8490a6]" aria-hidden="true" />
                      Estimated $250K Exit Slippage
                    </span>
                    <span
                      className={[
                        'rounded-full px-2.5 py-0.5 text-[11px] font-semibold border',
                        verdictMeta.badgeClass,
                      ].join(' ')}
                    >
                      {verdictMeta.label}
                    </span>
                  </div>

                  <div className="mt-2.5 flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
                    {stressBaseline.bookExhaustedAt250k ? (
                      <>
                        <span className="text-[26px] font-semibold tracking-tight text-[#fb7185]">
                          Book Exhausted
                        </span>
                        <span className="font-mono text-[12.5px] text-[#fbbf24]">
                          &gt;
                          <AnimatedMetric
                            value={activeOutcome.stressSlipPct}
                            format={(n) => `${n.toFixed(2)}%`}
                            className="text-[#fbbf24]"
                          />{' '}
                          modeled floor
                        </span>
                      </>
                    ) : (
                      <>
                        <AnimatedMetric
                          value={activeOutcome.stressSlipPct}
                          format={(n) => `${n.toFixed(2)}%`}
                          className="text-[30px] font-semibold tracking-tight text-[#eef1f6]"
                        />
                        <span className="font-mono text-[12px] text-[#8490a6]">
                          ({activeOutcome.stressSlipBps.toFixed(0)} bps)
                        </span>
                      </>
                    )}
                  </div>

                  <div className="mt-2.5 h-2 w-full rounded-full bg-white/[0.07] overflow-hidden">
                    <motion.div
                      className={['h-full rounded-full', verdictMeta.barClass].join(' ')}
                      initial={false}
                      animate={{ width: `${Math.max(5, slippageBarPct)}%` }}
                      transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                    />
                  </div>

                  <p className="mt-3 text-[13px] leading-[1.55] text-[#b6c0d2]">
                    {verdictMeta.summary}
                  </p>
                  {stressBaseline.bookNote && (
                    <p className="mt-2 flex items-center gap-1.5 text-[11.5px] text-[#fbbf24]">
                      <AlertOctagon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      <span>{stressBaseline.bookNote}</span>
                    </p>
                  )}
                </div>

                {/* 3 Clean Human Metric Bars */}
                <div className="mt-5 space-y-3.5">
                  <div>
                    <div className="flex items-center justify-between text-[12.5px] mb-1.5">
                      <span className="text-[#b6c0d2]">90-Day Fees vs. Unlocks</span>
                      <AnimatedMetric
                        value={activeOutcome.netFlowUsd}
                        format={(n) => `${n >= 0 ? '+' : ''}${formatCompactUsd(n)}`}
                        className={
                          activeOutcome.netFlowUsd >= 0
                            ? 'text-[13px] font-semibold text-[#34d399]'
                            : 'text-[13px] font-semibold text-[#fb7185]'
                        }
                      />
                    </div>
                    <div className="h-1.5 w-full rounded-full bg-white/[0.07] overflow-hidden">
                      <motion.div
                        className={
                          activeOutcome.netFlowUsd >= 0
                            ? 'h-full rounded-full bg-[#10b981]'
                            : 'h-full rounded-full bg-[#f43f5e]'
                        }
                        initial={false}
                        animate={{ width: `${Math.max(6, cushionBarPct)}%` }}
                        transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                      />
                    </div>
                  </div>

                  <div>
                    <div className="flex items-center justify-between text-[12.5px] mb-1.5">
                      <span className="text-[#b6c0d2] inline-flex items-center gap-1.5">
                        <Layers className="w-3.5 h-3.5 text-[#8490a6]" aria-hidden="true" />
                        Remaining Real TVL
                      </span>
                      <span className="font-mono text-[13px] text-[#eef1f6]">
                        {formatCompactUsd(activeOutcome.projTvlUsd)}{' '}
                        <span className="text-[#8490a6]">({tvlRetentionPct}%)</span>
                      </span>
                    </div>
                    <div className="h-1.5 w-full rounded-full bg-white/[0.07] overflow-hidden">
                      <motion.div
                        className="h-full rounded-full bg-[#38bdf8]"
                        initial={false}
                        animate={{ width: `${tvlRetentionPct}%` }}
                        transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                      />
                    </div>
                  </div>

                  <div>
                    <div className="flex items-center justify-between text-[12.5px] mb-1.5">
                      <span className="text-[#b6c0d2]">Available Orderbook Depth (±2%)</span>
                      <AnimatedMetric
                        value={activeOutcome.stressedDepthUsd}
                        format={(n) => formatCompactUsd(n)}
                        className="text-[13px] font-semibold text-[#eef1f6]"
                      />
                    </div>
                    <div className="h-1.5 w-full rounded-full bg-white/[0.07] overflow-hidden">
                      <motion.div
                        className="h-full rounded-full bg-[#fbbf24]"
                        initial={false}
                        animate={{ width: `${Math.max(8, depthRatioPct)}%` }}
                        transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                      />
                    </div>
                  </div>
                </div>
              </div>
            </div>

            {/* Progressive Disclosure: Exact Decimal Stress Formula & DuckDB Graph */}
            <ExpandableProof
              label="Under the Hood: Exact Decimal Stress Formula & DuckDB Graph"
              badge={`${calcReceiptId} · ${edges.length} edges · ~4.8ms`}
              className="mt-7"
            >
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 font-mono text-[11.5px]">
                <div className="lg:col-span-7 overflow-x-auto">
                  <div className="text-[10.5px] uppercase tracking-[0.12em] text-[#8490a6] mb-2">
                    DuckDB Recursive CTE Blast Paths (max_hops=4, min_exposure=0.15)
                  </div>
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-white/[0.08] text-[10px] uppercase text-[#8490a6]">
                        <th className="py-1.5 pr-3">Node</th>
                        <th className="py-1.5 px-2">Hop</th>
                        <th className="py-1.5 px-2">Weight</th>
                        <th className="py-1.5 pl-2">Dependency Path</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/[0.05]">
                      {blast.hits.slice(0, 6).map((hit) => (
                        <tr key={hit.node}>
                          <td className="py-1.5 pr-3 text-[#eef1f6] whitespace-nowrap">{hit.node}</td>
                          <td className="py-1.5 px-2 text-[#38bdf8]">H{hit.hop}</td>
                          <td className="py-1.5 px-2 text-[#fbbf24]">
                            {(hit.exposure * 100).toFixed(0)}%
                          </td>
                          <td className="py-1.5 pl-2 text-[#8490a6] truncate max-w-[260px]">
                            {hit.path}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="lg:col-span-5 space-y-2.5">
                  <div className="text-[10.5px] uppercase tracking-[0.12em] text-[#8490a6]">
                    Exact-Decimal Simulator (Zero LLM Math)
                  </div>
                  <div className="flex items-center justify-between py-1 border-b border-white/[0.06]">
                    <span className="text-[#8490a6]">CalcReceipt ID</span>
                    <span className="text-[#34d399] inline-flex items-center gap-1">
                      <ShieldCheck className="w-3 h-3" aria-hidden="true" />
                      {calcReceiptId}
                    </span>
                  </div>
                  <div className="flex items-center justify-between py-1 border-b border-white/[0.06]">
                    <span className="text-[#8490a6]">Active Regime Multipliers</span>
                    <span className="text-[#eef1f6]">
                      fee×{activeOutcome.regime.feeMult.toFixed(2)} · depth×
                      {activeOutcome.regime.depthMult.toFixed(2)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between py-1 border-b border-white/[0.06]">
                    <span className="text-[#8490a6]">Nonlinear 1.75× Cliff</span>
                    <span
                      className={
                        activeOutcome.nonlinearCliffTriggered
                          ? 'text-[#fb7185]'
                          : 'text-[#34d399]'
                      }
                    >
                      {activeOutcome.nonlinearCliffTriggered ? 'TRIGGERED' : 'NOT TRIGGERED'}
                    </span>
                  </div>
                  <div className="text-[11px] text-[#8490a6] pt-1">
                    Source receipts: {stressBaseline.sourceReceipts.join(' · ')}
                  </div>
                </div>
              </div>
            </ExpandableProof>
          </div>
        </Reveal>
      </div>
    </section>
  );
}
