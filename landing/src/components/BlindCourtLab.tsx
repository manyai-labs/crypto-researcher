import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Gavel,
  Lock,
  Play,
  RotateCcw,
  Scale,
  ShieldCheck,
  X,
} from 'lucide-react';
import {
  DURATION,
  EASE_ENTER,
  SCALE_ENTER,
  STAGGER,
  TRANSITION_ENTER,
  TRANSITION_EXIT,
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
  truncateHash,
  type FeaturedReceipt,
  type LabSectionProps,
} from '../data/showcaseData';

type CourtProtocolId = 'aave' | 'hyperliquid' | 'pendle' | 'pyusd-solana';
type CourtStage = 1 | 2 | 3;

interface CourtReceipt {
  receipt_id: string;
  verifier_name: string;
  source_id: string;
  status: 'VERIFIED' | 'UNVERIFIED';
  failure_reason?: string;
  block_or_bar_ts: string;
  raw_payload_sha256: string;
  extracted_metrics: Record<string, string>;
}

interface BenchClaim {
  text: string;
  receiptIds: string[];
}

interface QuantRegimeFlag {
  regime: string;
  flag: 'RESILIENT' | 'PRESSURED' | 'REFLEXIVE_RISK';
}

interface CourtCase {
  id: CourtProtocolId;
  name: string;
  shortName: string;
  chainLabel: string;
  bullClaims: BenchClaim[];
  bearClaims: BenchClaim[];
  factCheckSummary: {
    checkedMetrics: number;
    checkedCitations: number;
    droppedLines: number;
    calcReceiptId: string;
    horizonDays: number;
    regimes: QuantRegimeFlag[];
  };
  verdict: {
    takeaway: string;
    openQuestion: string;
    openQuestionReceipts: string[];
    forecastQuestion: string;
    pModel: number;
    pBaseline: number;
    baselineLabel: string;
    contractId: string;
    classification: string;
    resolveAt: string;
    oracleTemplateId: string;
    oracleSpec: Record<string, string>;
    riskWatch: {
      watchId: string;
      description: string;
    };
    benchModel: string;
    judgeModel: string;
  };
  receipts: Record<string, CourtReceipt>;
}

const COURT_CASES: Record<CourtProtocolId, CourtCase> = {
  aave: {
    id: 'aave',
    name: 'Aave',
    shortName: 'Aave',
    chainLabel: 'Ethereum',
    bullClaims: [
      {
        text: 'Earned $84.11M in protocol fees over 30 days ($1.01B annualized), keeping 22.5% as direct protocol revenue.',
        receiptIds: ['E-d517ac993ce8'],
      },
      {
        text: 'Holds $13.89B in real net deposits after stripping out double-counted borrowed funds.',
        receiptIds: ['E-5ed880888925'],
      },
      {
        text: 'Core pool smart contract source code is publicly verified across two independent explorers.',
        receiptIds: ['E-eb4b9007dab2'],
      },
    ],
    bearClaims: [
      {
        text: 'Just 3 wallets cast 97.6% of recent governance votes—meaning a single whale can decide proposals.',
        receiptIds: ['E-139f8d41b17b'],
      },
      {
        text: 'Selling $250K on Binance moves price by 1.17% (117 bps), and a $1M market sell exhausts the orderbook.',
        receiptIds: ['E-031b87c7ae68'],
      },
      {
        text: '58.2% of headline TVL is borrowed or re-counted collateral, and the main pool contract remains upgradeable.',
        receiptIds: ['E-5ed880888925', 'E-eb4b9007dab2'],
      },
    ],
    factCheckSummary: {
      checkedMetrics: 11,
      checkedCitations: 8,
      droppedLines: 0,
      calcReceiptId: 'C-a3d8912b91be',
      horizonDays: 90,
      regimes: [
        { regime: 'Normal Market', flag: 'RESILIENT' },
        { regime: 'Heavy Unlocks', flag: 'PRESSURED' },
        { regime: 'Market Drop -30%', flag: 'PRESSURED' },
        { regime: 'Severe Crash -50%', flag: 'REFLEXIVE_RISK' },
      ],
    },
    verdict: {
      takeaway:
        'Aave runs a $1B/year fee machine backed by $13.89B in real deposits, but concentrated voting power and thin exchange books remain real exit risks.',
      openQuestion:
        'Does $1.01B in annualized fees outweigh 97.6% top-3 governance concentration and 1.17% exit slippage on $250K?',
      openQuestionReceipts: ['E-139f8d41b17b', 'E-d517ac993ce8', 'E-031b87c7ae68'],
      forecastQuestion:
        'Will Aave keep at least 20% of its gross fees as protocol revenue over the next 30 days?',
      pModel: 0.68,
      pBaseline: 0.54,
      baselineLabel: 'Historical DeFi revenue baseline',
      contractId: 'CRUX-2026-12-6205',
      classification: 'EMPIRICAL_DISCREPANCY_MONITORING',
      resolveAt: '2027-01-15T00:00:00Z',
      oracleTemplateId: 'protocol_net_revenue_ratio',
      oracleSpec: {
        defillama_slug: 'aave',
        window_days: '30',
        operator: '>=',
        threshold_ratio: '0.20',
      },
      riskWatch: {
        watchId: 'RW1',
        description: 'Alert immediately if $250K exit slippage exceeds 3.00% (300 bps).',
      },
      benchModel: 'deepseek-v4-1-flash-uncensored',
      judgeModel: 'glm-5-3-flash-uncensored',
    },
    receipts: {
      'E-d517ac993ce8': {
        receipt_id: 'E-d517ac993ce8',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:summary_fees',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T09:50:44Z',
        raw_payload_sha256:
          'a842f4df61d667a9986a310e7d53f4b18e2a90c4c2f87d915e4b02916c3e7d12',
        extracted_metrics: {
          fees_24h_usd: '1003488.00',
          fees_30d_usd: '84109066.00',
          annualized_fees_usd: '1009308792.00',
          revenue_30d_usd: '18909968.00',
          revenue_to_fees_pct: '22.5',
        },
      },
      'E-eb4b9007dab2': {
        receipt_id: 'E-eb4b9007dab2',
        verifier_name: 'evm_proxy_admin_audit.py',
        source_id: 'evm_jsonrpc:eth-mainnet.g.alchemy.com+sourcify_v2+etherscan_v2',
        status: 'VERIFIED',
        block_or_bar_ts: '26599012:0x830d94ea9be9',
        raw_payload_sha256:
          '30140391fadf12de741b88a45c32e1099fa16c8d3072b4e5a9103f7d22a6e91c',
        extracted_metrics: {
          block_number: '26599012',
          is_upgradeable_proxy: 'true',
          proxy_standard: 'eip1967',
          sourcify_verified: 'true',
          etherscan_v2_verified: 'true',
          contract_name: 'PoolInstance',
        },
      },
      'E-139f8d41b17b': {
        receipt_id: 'E-139f8d41b17b',
        verifier_name: 'github_governance_audit.py',
        source_id: 'snapshot_graphql:aavedao.eth',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T09:50:46Z',
        raw_payload_sha256:
          '723180a0479b686de2c910f4a83b752014c9d3e76a51f08b92e41d6c3a85f701',
        extracted_metrics: {
          recent_proposals_checked: '5',
          latest_proposal_votes: '51',
          snapshot_top3_voter_pct: '97.6',
          snapshot_nakamoto_coeff: '1',
        },
      },
      'E-031b87c7ae68': {
        receipt_id: 'E-031b87c7ae68',
        verifier_name: 'exit_liquidity_audit.py',
        source_id: 'binance_depth:AAVEUSDT',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-11T17:31:53Z',
        raw_payload_sha256:
          '4cfb17401426f7b3e35ff7db2cc33041c97c736cf5bbb4b9526060b73de5d719',
        extracted_metrics: {
          mid_price_usd: '89.1700',
          cex_depth_plus_minus_2pct_usd: '366628.06',
          sell_impact_50k_bps: '29.4',
          sell_impact_250k_bps: '117.0',
          sell_impact_1m_bps: 'BOOK_EXHAUSTED',
        },
      },
      'E-5ed880888925': {
        receipt_id: 'E-5ed880888925',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:protocol',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T09:49:10Z',
        raw_payload_sha256:
          '9f12c4b87a0d63e154829c3a7e1f4d06b823c91a65d4f0e81b27a93c64d80e2f',
        extracted_metrics: {
          gross_tvl_usd: '33270820267.00',
          net_deduplicated_tvl_usd: '13892933858.00',
          excluded_tvl_pct: '58.2',
        },
      },
    },
  },

  hyperliquid: {
    id: 'hyperliquid',
    name: 'Hyperliquid',
    shortName: 'Hyperliquid',
    chainLabel: 'Hyperliquid',
    bullClaims: [
      {
        text: 'Generated $126.30M in fees over 30 days ($1.52B annualized)—leading all decentralized perp venues.',
        receiptIds: ['E-f847478c796f'],
      },
      {
        text: 'Carries $7.08B in real net deposits with minimal double-counting (only 8.5% excluded).',
        receiptIds: ['E-0e9e2ad3f374'],
      },
      {
        text: 'Arbitrum USDC bridge contract is non-upgradeable and verified across two independent explorers.',
        receiptIds: ['E-58d8389de7bc'],
      },
    ],
    bearClaims: [
      {
        text: 'Nearly all trading margin sits behind a single Arbitrum USDC bridge contract—creating one chokepoint.',
        receiptIds: ['E-58d8389de7bc'],
      },
      {
        text: 'Spot orderbook depth within ±2% is only $162.8K; a $250K market sell exhausts the spot book completely.',
        receiptIds: ['E-71cda64d91c9'],
      },
      {
        text: '$1.14B in perpetual open interest sitting above thin spot liquidity magnifies gap risk in sharp drawdowns.',
        receiptIds: ['E-71cda64d91c9'],
      },
    ],
    factCheckSummary: {
      checkedMetrics: 9,
      checkedCitations: 7,
      droppedLines: 0,
      calcReceiptId: 'C-7f24c9e108a4',
      horizonDays: 90,
      regimes: [
        { regime: 'Normal Market', flag: 'PRESSURED' },
        { regime: 'Heavy Unlocks', flag: 'PRESSURED' },
        { regime: 'Market Drop -30%', flag: 'PRESSURED' },
        { regime: 'Severe Crash -50%', flag: 'REFLEXIVE_RISK' },
      ],
    },
    verdict: {
      takeaway:
        'Hyperliquid dominates perpetual trading revenue at $1.52B annualized, though reliance on one Arbitrum bridge and thin spot depth warrant caution.',
      openQuestion:
        'Can industry-leading fee revenue keep outpacing single-bridge custody concentration and thin spot exit liquidity?',
      openQuestionReceipts: ['E-f847478c796f', 'E-71cda64d91c9'],
      forecastQuestion:
        'Will HYPE outperform Bitcoin by at least +3.0% over the next 30 days?',
      pModel: 0.61,
      pBaseline: 0.5,
      baselineLabel: 'Neutral 50/50 market prior',
      contractId: 'CRUX-2026-12-7104',
      classification: 'CRUX_EVENT_FORECAST',
      resolveAt: '2027-01-15T00:00:00Z',
      oracleTemplateId: 'relative_return_threshold',
      oracleSpec: {
        asset_symbol: 'HYPE/USDC',
        benchmark_symbol: 'BTC/USDT',
        operator: '>=',
        excess_return_bps: '300',
      },
      riskWatch: {
        watchId: 'RW1',
        description: 'Alert immediately if Arbitrum Bridge2 USDC reserves drop > 20% in 24h.',
      },
      benchModel: 'deepseek-v4-1-flash-uncensored',
      judgeModel: 'glm-5-3-flash-uncensored',
    },
    receipts: {
      'E-f847478c796f': {
        receipt_id: 'E-f847478c796f',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:summary_fees',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-09T03:37:17Z',
        raw_payload_sha256:
          'd5034a4997eb3854c2108a7e94b3f65c1a8d2e7049f6b182c3d7a4e509f1b628',
        extracted_metrics: {
          fees_24h_usd: '2853649.00',
          fees_30d_usd: '126300433.00',
          annualized_fees_usd: '1515605196.00',
        },
      },
      'E-0e9e2ad3f374': {
        receipt_id: 'E-0e9e2ad3f374',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:protocol',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-09T03:37:17Z',
        raw_payload_sha256:
          '8779f91ed41260b16a43e820f95c1d7b4e20a86f31c9d75482b1e60a3f9c4d21',
        extracted_metrics: {
          gross_tvl_usd: '7738369695.00',
          net_deduplicated_tvl_usd: '7081628323.00',
          excluded_tvl_pct: '8.5',
        },
      },
      'E-58d8389de7bc': {
        receipt_id: 'E-58d8389de7bc',
        verifier_name: 'evm_proxy_admin_audit.py',
        source_id:
          'evm_jsonrpc:arbitrum-one-rpc.publicnode.com+sourcify_v2+etherscan_v2',
        status: 'VERIFIED',
        block_or_bar_ts: '531610242:0x63591e9e5cc9',
        raw_payload_sha256:
          '4996e0b75b9e6e75a108c4f3d92b7e6104a8c3f5d291e7b6a04c8f2e1d5a93b7',
        extracted_metrics: {
          block_number: '531610242',
          is_upgradeable_proxy: 'false',
          sourcify_verified: 'true',
          contract_name: 'Bridge2',
        },
      },
      'E-71cda64d91c9': {
        receipt_id: 'E-71cda64d91c9',
        verifier_name: 'exit_liquidity_audit.py',
        source_id: 'hyperliquid_l2Book:HYPE',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T17:13:22Z',
        raw_payload_sha256:
          '50f686340b8f1aca9d27e4c183f5b02e6a91c4d8f703b2e5a16d8c94f20b7e31',
        extracted_metrics: {
          mid_price_usd: '61.8055',
          cex_depth_plus_minus_2pct_usd: '162830.00',
          sell_impact_250k_bps: 'BOOK_EXHAUSTED',
          hl_open_interest_usd: '1139829896.33',
          hl_day_volume_usd: '382090100.61',
        },
      },
    },
  },

  pendle: {
    id: 'pendle',
    name: 'Pendle',
    shortName: 'Pendle',
    chainLabel: 'Ethereum',
    bullClaims: [
      {
        text: 'Real net deposits of $593.50M are 2.23× larger than Pendle’s entire $265.68M fully diluted valuation.',
        receiptIds: ['E-a5c6b2c2adf6'],
      },
      {
        text: 'Token contract is immutable—no admin proxy can silently change token rules.',
        receiptIds: ['E-e95c95f78109'],
      },
      {
        text: 'Collected $447.2K in verified 30-day fees across fixed-yield and restaking markets.',
        receiptIds: ['E-fd96a86abbce'],
      },
    ],
    bearClaims: [
      {
        text: 'Selling $250K on Binance causes 11.57% price impact (1,157 bps) across just $133.9K in ±2% depth.',
        receiptIds: ['E-65065b773aff'],
      },
      {
        text: '23.1% of headline TVL ($178.53M) is double-counted across wrapped yield and restaking layers.',
        receiptIds: ['E-a5c6b2c2adf6'],
      },
      {
        text: 'Modest 30-day fees ($447.2K) leave limited cushion if yield-farming incentives roll off at maturity.',
        receiptIds: ['E-fd96a86abbce'],
      },
    ],
    factCheckSummary: {
      checkedMetrics: 10,
      checkedCitations: 7,
      droppedLines: 0,
      calcReceiptId: 'C-59d14b8021f7',
      horizonDays: 90,
      regimes: [
        { regime: 'Normal Market', flag: 'PRESSURED' },
        { regime: 'Heavy Unlocks', flag: 'REFLEXIVE_RISK' },
        { regime: 'Market Drop -30%', flag: 'REFLEXIVE_RISK' },
        { regime: 'Severe Crash -50%', flag: 'REFLEXIVE_RISK' },
      ],
    },
    verdict: {
      takeaway:
        'Pendle holds $593.5M in real deposits on an immutable token contract, yet thin exchange books cause 11.57% exit slippage on a $250K sale.',
      openQuestion:
        'Will fixed-yield TVL stick through upcoming pool maturities despite severe orderbook thinness?',
      openQuestionReceipts: ['E-a5c6b2c2adf6', 'E-65065b773aff'],
      forecastQuestion:
        'Will Pendle sustain at least 15% net revenue retention through the next 30-day maturity roll?',
      pModel: 0.44,
      pBaseline: 0.52,
      baselineLabel: 'Yield protocol maturity-roll prior',
      contractId: 'CRUX-2026-12-5418',
      classification: 'STRUCTURAL_RISK_FLAG',
      resolveAt: '2027-01-15T00:00:00Z',
      oracleTemplateId: 'protocol_net_revenue_ratio',
      oracleSpec: {
        defillama_slug: 'pendle',
        window_days: '30',
        operator: '>=',
        threshold_ratio: '0.15',
      },
      riskWatch: {
        watchId: 'RW1',
        description: 'Alert immediately if ±2% exchange depth falls below $100,000.',
      },
      benchModel: 'deepseek-v4-1-flash-uncensored',
      judgeModel: 'glm-5-3-flash-uncensored',
    },
    receipts: {
      'E-a5c6b2c2adf6': {
        receipt_id: 'E-a5c6b2c2adf6',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:protocol',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T17:13:15Z',
        raw_payload_sha256:
          '261df50cfd30010e84a9b27c5e1f603d9a84c2e17b50f39a6d1c8e420b7f5a13',
        extracted_metrics: {
          gross_tvl_usd: '772036455.00',
          net_deduplicated_tvl_usd: '593501721.00',
          excluded_tvl_pct: '23.1',
          fdv_usd: '265677453.11',
        },
      },
      'E-e95c95f78109': {
        receipt_id: 'E-e95c95f78109',
        verifier_name: 'evm_proxy_admin_audit.py',
        source_id: 'evm_jsonrpc:eth-mainnet.g.alchemy.com+sourcify_v2+etherscan_v2',
        status: 'VERIFIED',
        block_or_bar_ts: '26589990:0xe52d4127725b',
        raw_payload_sha256:
          '75ba862c09ae5275d1f3a40c8e6b9214f7d0a3c58e21b6940a7c3e5f1d8b42a9',
        extracted_metrics: {
          block_number: '26589990',
          is_upgradeable_proxy: 'false',
          sourcify_verified: 'true',
          contract_name: 'PENDLE',
        },
      },
      'E-65065b773aff': {
        receipt_id: 'E-65065b773aff',
        verifier_name: 'exit_liquidity_audit.py',
        source_id: 'binance_depth:PENDLEUSDT',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-11T17:31:51Z',
        raw_payload_sha256:
          'cf2a02c30c98efba417d9e5082a6b31f7c49d0e8a25b613f9c74e2a08d5b1f63',
        extracted_metrics: {
          mid_price_usd: '0.9335',
          cex_depth_plus_minus_2pct_usd: '133883.99',
          sell_impact_250k_bps: '1157.4',
          sell_impact_1m_bps: 'BOOK_EXHAUSTED',
        },
      },
      'E-fd96a86abbce': {
        receipt_id: 'E-fd96a86abbce',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:summary_fees',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-10T17:13:16Z',
        raw_payload_sha256:
          'e41b908c5d2f7a63b1e804c92a7f3d56e10b84c29a3d7f516c2e80b4d9a71f35',
        extracted_metrics: {
          fees_30d_usd: '447216.00',
          annualized_fees_usd: '5366592.00',
        },
      },
    },
  },

  'pyusd-solana': {
    id: 'pyusd-solana',
    name: 'PYUSD Solana',
    shortName: 'PYUSD',
    chainLabel: 'Solana',
    bullClaims: [
      {
        text: 'Holds a razor-tight $1.0004 peg backed by $865.9K in ±2% orderbook depth on Bybit.',
        receiptIds: ['E-db6ea546c97f'],
      },
      {
        text: 'A $250K market sell incurs just 0.09% price impact (9.3 bps)—smooth institutional execution.',
        receiptIds: ['E-db6ea546c97f'],
      },
    ],
    bearClaims: [
      {
        text: 'Issuer retains active mint AND freeze switches across 8 Solana Token-2022 extensions—wallets can be frozen on-chain.',
        receiptIds: ['E-464e403ce109'],
      },
      {
        text: 'Protocol fee data failed upstream lookup and is explicitly flagged Unverified—Crux refuses to invent it.',
        receiptIds: ['E-be53504a6f80'],
      },
    ],
    factCheckSummary: {
      checkedMetrics: 8,
      checkedCitations: 6,
      droppedLines: 0,
      calcReceiptId: 'C-84b3e01f66c2',
      horizonDays: 90,
      regimes: [
        { regime: 'Normal Market', flag: 'RESILIENT' },
        { regime: 'Heavy Unlocks', flag: 'RESILIENT' },
        { regime: 'Market Drop -30%', flag: 'RESILIENT' },
        { regime: 'Severe Crash -50%', flag: 'PRESSURED' },
      ],
    },
    verdict: {
      takeaway:
        'PYUSD delivers a tight $1.0004 peg with just 0.09% slippage on $250K, but relies on active issuer mint and freeze controls.',
      openQuestion:
        'Are you trading peg efficiency (0.09% impact) or censorship resistance (active issuer freeze authority)?',
      openQuestionReceipts: ['E-db6ea546c97f', 'E-464e403ce109'],
      forecastQuestion:
        'Will PYUSD keep its issuer mint authority active over the next 30 days?',
      pModel: 0.89,
      pBaseline: 0.8,
      baselineLabel: 'Regulated stablecoin baseline',
      contractId: 'CRUX-2026-12-8831',
      classification: 'STRUCTURAL_RISK_FLAG',
      resolveAt: '2027-01-15T00:00:00Z',
      oracleTemplateId: 'contract_control_plane_state',
      oracleSpec: {
        chain_id: 'solana:mainnet-beta',
        contract_address: '2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo',
        invariant: 'solana_mint_authority_revoked',
        baseline_value: 'active',
      },
      riskWatch: {
        watchId: 'RW1',
        description: 'Alert immediately if Token-2022 extension count or freeze authority changes.',
      },
      benchModel: 'deepseek-v4-1-flash-uncensored',
      judgeModel: 'glm-5-3-flash-uncensored',
    },
    receipts: {
      'E-db6ea546c97f': {
        receipt_id: 'E-db6ea546c97f',
        verifier_name: 'exit_liquidity_audit.py',
        source_id: 'ccxt_bybit:PYUSD/USDT',
        status: 'VERIFIED',
        block_or_bar_ts: '2026-12-11T17:31:59Z',
        raw_payload_sha256:
          '75bf5072a59f4938c04e1a8d2f6b93e501a7c4d8e29f6b130a8c5e74d2f9b106',
        extracted_metrics: {
          mid_price_usd: '1.0004',
          cex_depth_plus_minus_2pct_usd: '865890.24',
          sell_impact_50k_bps: '1.8',
          sell_impact_250k_bps: '9.3',
          sell_impact_1m_bps: 'BOOK_EXHAUSTED',
        },
      },
      'E-464e403ce109': {
        receipt_id: 'E-464e403ce109',
        verifier_name: 'solana_mint_authority_audit.py',
        source_id: 'solana_jsonrpc:mainnet.helius-rpc.com',
        status: 'VERIFIED',
        block_or_bar_ts: 'slot:479247225',
        raw_payload_sha256:
          '4f36c5fe5bcc8bc4a712e903d85b6f41c2a9e073b58d4f16e9a2c704b3d8f512',
        extracted_metrics: {
          solana_slot: '479247225',
          is_token_2022: 'true',
          mint_authority_active: 'true',
          freeze_authority_active: 'true',
          extension_count: '8',
          live_decimals: '6',
        },
      },
      'E-be53504a6f80': {
        receipt_id: 'E-be53504a6f80',
        verifier_name: 'protocol_economics_audit.py',
        source_id: 'defillama_free:summary_fees',
        status: 'UNVERIFIED',
        failure_reason: 'DefiLlama /summary/fees returned HTTP 400',
        block_or_bar_ts: '2026-12-09T03:37:21Z',
        raw_payload_sha256:
          '69f76c189881d8f204e3a7c5b19d8f62a04c7e51d3b9f8206a4e1c7b95d2f083',
        extracted_metrics: {},
      },
    },
  },
};

const PROTOCOL_ORDER: CourtProtocolId[] = [
  'aave',
  'hyperliquid',
  'pendle',
  'pyusd-solana',
];

const STAGE_STEPS: Array<{ id: CourtStage; label: string }> = [
  { id: 1, label: '1. Blind Debate' },
  { id: 2, label: '2. Fact-Check' },
  { id: 3, label: '3. Judge Verdict' },
];

function flagBadgeClass(flag: QuantRegimeFlag['flag']): string {
  if (flag === 'RESILIENT') {
    return 'bg-[#10b981]/10 text-[#34d399] border-[#10b981]/28';
  }
  if (flag === 'PRESSURED') {
    return 'bg-[#f59e0b]/10 text-[#fbbf24] border-[#f59e0b]/30';
  }
  return 'bg-[#f43f5e]/11 text-[#fb7185] border-[#f43f5e]/30';
}

export function BlindCourtLab({ data = FALLBACK_SHOWCASE }: LabSectionProps) {
  const reduced = useReducedMotion();
  const [selectedProtocol, setSelectedProtocol] = useState<CourtProtocolId>('aave');
  const [activeStage, setActiveStage] = useState<CourtStage>(3);
  const [isConvening, setIsConvening] = useState<boolean>(false);
  const [selectedReceiptId, setSelectedReceiptId] = useState<string | null>(null);
  const [copiedShaKey, setCopiedShaKey] = useState<string | null>(null);
  const timersRef = useRef<number[]>([]);
  const copyTimerRef = useRef<number | null>(null);

  const clearTimers = useCallback(() => {
    timersRef.current.forEach((id) => window.clearTimeout(id));
    timersRef.current = [];
  }, []);

  useEffect(() => {
    return () => {
      clearTimers();
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, [clearTimers]);

  const liveReceiptById = useMemo(() => {
    const map = new Map<string, FeaturedReceipt>();
    for (const r of data.featured_receipts ?? []) {
      map.set(r.receipt_id, r);
    }
    return map;
  }, [data.featured_receipts]);

  const courtCase = COURT_CASES[selectedProtocol];

  const activeReceipt = useMemo<CourtReceipt | null>(() => {
    if (!selectedReceiptId) return null;
    const base = courtCase.receipts[selectedReceiptId];
    if (!base) return null;
    const live = liveReceiptById.get(selectedReceiptId);
    if (!live) return base;
    return {
      ...base,
      block_or_bar_ts: live.block_or_bar_ts || base.block_or_bar_ts,
      raw_payload_sha256: live.raw_payload_sha256 || base.raw_payload_sha256,
      extracted_metrics:
        Object.keys(live.extracted_metrics).length > 0
          ? live.extracted_metrics
          : base.extracted_metrics,
    };
  }, [courtCase.receipts, liveReceiptById, selectedReceiptId]);

  const handleConvene = useCallback(() => {
    clearTimers();
    setSelectedReceiptId(null);
    setActiveStage(1);
    setIsConvening(true);

    const stepDelay = reduced ? 320 : 1000;
    const t1 = window.setTimeout(() => setActiveStage(2), stepDelay);
    const t2 = window.setTimeout(() => {
      setActiveStage(3);
      setIsConvening(false);
    }, stepDelay * 2);

    timersRef.current.push(t1, t2);
  }, [clearTimers, reduced]);

  const handleSelectProtocol = (slug: CourtProtocolId) => {
    clearTimers();
    setSelectedProtocol(slug);
    setSelectedReceiptId(null);
    setIsConvening(false);
    setActiveStage(3);
  };

  const handleSelectStage = (stage: CourtStage) => {
    clearTimers();
    setIsConvening(false);
    setActiveStage(stage);
  };

  const handleToggleReceipt = (rid: string) => {
    setSelectedReceiptId((prev) => (prev === rid ? null : rid));
  };

  const handleCopySha = async (sha: string) => {
    try {
      await navigator.clipboard.writeText(sha);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      setCopiedShaKey(sha);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedShaKey((current) => (current === sha ? null : current));
        copyTimerRef.current = null;
      }, 1600);
    } catch {
      // Clipboard API may be unavailable
    }
  };

  const renderSourceChips = (receiptIds: string[]) => (
    <span className="inline-flex flex-wrap items-center gap-1.5 ml-1.5 align-middle">
      {receiptIds.map((rid) => {
        const rcpt = courtCase.receipts[rid];
        const isUnverified = rcpt?.status === 'UNVERIFIED';
        const isSelected = selectedReceiptId === rid;
        return (
          <button
            key={rid}
            type="button"
            onClick={() => handleToggleReceipt(rid)}
            aria-expanded={isSelected}
            aria-pressed={isSelected}
            aria-label={`Inspect on-chain proof ${rid}`}
            className={[
              'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] leading-none transition-colors duration-200 border cursor-pointer whitespace-nowrap',
              isSelected
                ? 'bg-[#38bdf8]/20 text-[#eef1f6] border-[#38bdf8]/60'
                : isUnverified
                  ? 'bg-[#f59e0b]/10 text-[#fbbf24] border-[#f59e0b]/30 hover:border-[#f59e0b]/60'
                  : 'bg-[#10b981]/10 text-[#34d399] border-[#10b981]/28 hover:border-[#10b981]/60',
            ].join(' ')}
          >
            <span>{isUnverified ? 'Unverified' : 'Verified Source'}</span>
            <span className="font-mono text-[10px] opacity-80">[{rid}]</span>
          </button>
        );
      })}
    </span>
  );

  return (
    <section
      id="court"
      className="section-divider py-24 lg:py-32 relative overflow-x-clip"
      aria-label="AI Bull vs. Bear Trial"
    >
      {/* Subtle architectural cyan stage spotlight */}
      <div
        className="pointer-events-none absolute inset-x-0 top-0 h-[420px] spotlight-cyan"
        aria-hidden="true"
      />

      <div className="relative max-w-7xl mx-auto px-5 sm:px-6 lg:px-8">
        <SectionHeader
          eyebrow="AI Bull vs. Bear Trial"
          title="Two AIs debate every token"
          accent="completely blind."
          description="One makes the best case for the token. One hunts for traps. An independent judge weighs only verified blockchain proof."
        />

        {/* Single Focal Stage Container (Max 2-level nesting) */}
        <Reveal y={TRAVEL.md} className="mt-10">
          <div className="stage-surface rounded-2xl p-5 sm:p-7 lg:p-8">
            {/* Friendly Interactive Cue + Controls */}
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-6 border-b border-white/[0.08]">
              <div>
                <div className="inline-flex flex-wrap items-center gap-2 text-[12px] text-[#8490a6] mb-2.5">
                  <span className="h-1.5 w-1.5 rounded-full bg-[#38bdf8]" aria-hidden="true" />
                  <span>Replay saved vault receipts to watch both AIs argue blind</span>
                  <span className="rounded-full bg-white/[0.04] border border-white/[0.08] px-2 py-0.5 font-mono text-[10px] text-[#b6c0d2]">
                    Saved Vault Replay
                  </span>
                </div>
                <div
                  role="tablist"
                  aria-label="Choose a token for the AI Bull vs. Bear Trial"
                  className="flex flex-wrap items-center gap-1.5"
                >
                  {PROTOCOL_ORDER.map((slug) => {
                    const item = COURT_CASES[slug];
                    const active = selectedProtocol === slug;
                    return (
                      <button
                        key={slug}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => handleSelectProtocol(slug)}
                        className={[
                          'relative rounded-lg px-3.5 py-2 text-[13px] font-medium transition-colors duration-200 cursor-pointer',
                          active
                            ? 'text-[#eef1f6]'
                            : 'text-[#8490a6] hover:text-[#b6c0d2]',
                        ].join(' ')}
                      >
                        {active && (
                          <motion.span
                            layoutId="court-protocol-pill"
                            transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                            className="absolute inset-0 rounded-lg bg-white/[0.08] border border-white/20 shadow-[inset_0_1px_0_0_rgba(255,255,255,0.12)]"
                          />
                        )}
                        <span className="relative z-10 inline-flex items-center gap-2">
                          <span>{item.shortName}</span>
                          <span className="text-[11px] text-[#8490a6]">{item.chainLabel}</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={handleConvene}
                  className="btn-primary-luminous inline-flex items-center gap-2 rounded-lg px-4 py-2.5 text-[13px] cursor-pointer"
                >
                  {isConvening ? (
                    <>
                      <Gavel className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Running Step {activeStage}/3…</span>
                    </>
                  ) : activeStage === 3 ? (
                    <>
                      <Play className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Run Blind Trial</span>
                    </>
                  ) : (
                    <>
                      <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Run Blind Trial</span>
                    </>
                  )}
                </button>
              </div>
            </div>

            {/* Clean Manual Step Pills */}
            <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Trial steps">
                {STAGE_STEPS.map((st) => {
                  const reached = activeStage >= st.id;
                  const current = activeStage === st.id;
                  return (
                    <button
                      key={st.id}
                      type="button"
                      onClick={() => handleSelectStage(st.id)}
                      aria-pressed={current}
                      className={[
                        'inline-flex items-center gap-2 rounded-full px-3 py-1 text-[12px] font-medium border transition-colors duration-200 cursor-pointer',
                        current
                          ? 'bg-[#38bdf8]/12 text-[#38bdf8] border-[#38bdf8]/35'
                          : reached
                            ? 'bg-[#10b981]/10 text-[#34d399] border-[#10b981]/25 hover:border-[#10b981]/45'
                            : 'bg-white/[0.02] text-[#8490a6] border-white/[0.08] hover:border-white/20',
                      ].join(' ')}
                    >
                      <span
                        className={[
                          'h-1.5 w-1.5 rounded-full',
                          current ? 'bg-[#38bdf8]' : reached ? 'bg-[#10b981]' : 'bg-white/20',
                        ].join(' ')}
                      />
                      <span>{st.label}</span>
                    </button>
                  );
                })}
              </div>

              <span className="text-[12px] text-[#8490a6]">
                Click any green <span className="text-[#34d399]">Verified Source</span> pill to inspect blockchain proof
              </span>
            </div>

            {/* Inline Cryptographic Receipt Drawer when any Verified Source pill is clicked */}
            <AnimatePresence>
              {activeReceipt && (
                <motion.div
                  key="court-receipt-drawer"
                  initial={{ opacity: 0, y: reduced ? 0 : -TRAVEL.sm }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{
                    opacity: 0,
                    y: reduced ? 0 : -TRAVEL.sm,
                    transition: reduced ? { duration: 0 } : TRANSITION_EXIT,
                  }}
                  transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                  className="mt-5 rounded-xl bg-[#070a11] border border-[#38bdf8]/35 p-4 sm:p-5"
                  role="region"
                  aria-label={`Verified blockchain receipt ${activeReceipt.receipt_id}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-white/[0.08]">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <span className="font-mono text-[13px] font-semibold text-[#eef1f6]">
                        [{activeReceipt.receipt_id}]
                      </span>
                      <span
                        className={[
                          'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-mono text-[11px] border',
                          activeReceipt.status === 'VERIFIED'
                            ? 'bg-[#10b981]/10 text-[#34d399] border-[#10b981]/28'
                            : 'bg-[#f59e0b]/10 text-[#fbbf24] border-[#f59e0b]/30',
                        ].join(' ')}
                      >
                        {activeReceipt.status === 'VERIFIED' ? (
                          <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                        ) : (
                          <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                        )}
                        {activeReceipt.status}
                      </span>
                      <span className="font-mono text-[11.5px] text-[#8490a6]">
                        {activeReceipt.source_id}
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => setSelectedReceiptId(null)}
                      aria-label="Close source proof drawer"
                      className="rounded-md p-1.5 text-[#8490a6] hover:text-[#eef1f6] hover:bg-white/[0.06] cursor-pointer"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>

                  <div className="mt-3.5 grid grid-cols-1 md:grid-cols-2 gap-3 font-mono text-[12px]">
                    <div className="flex items-center justify-between gap-2 rounded-lg bg-white/[0.02] border border-white/[0.06] px-3 py-2">
                      <span className="text-[#8490a6]">Pinned Block / Time</span>
                      <span className="text-[#38bdf8] truncate">{activeReceipt.block_or_bar_ts}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 rounded-lg bg-white/[0.02] border border-white/[0.06] px-3 py-2">
                      <span className="text-[#8490a6]">SHA-256 Digest</span>
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-[#eef1f6] truncate">
                          {truncateHash(activeReceipt.raw_payload_sha256, 12, 8)}
                        </span>
                        <button
                          type="button"
                          onClick={() => void handleCopySha(activeReceipt.raw_payload_sha256)}
                          className="inline-flex items-center gap-1 text-[11px] text-[#b6c0d2] hover:text-[#eef1f6] shrink-0 cursor-pointer"
                        >
                          {copiedShaKey === activeReceipt.raw_payload_sha256 ? (
                            <>
                              <Check className="w-3 h-3 text-[#34d399]" />
                              <span className="text-[#34d399]">Copied</span>
                            </>
                          ) : (
                            <>
                              <Copy className="w-3 h-3" />
                              <span>Copy</span>
                            </>
                          )}
                        </button>
                      </div>
                    </div>
                  </div>

                  {activeReceipt.failure_reason ? (
                    <div className="mt-3 rounded-lg bg-[#f59e0b]/10 border border-[#f59e0b]/28 px-3.5 py-2.5 text-[12.5px] text-[#fbbf24]">
                      Upstream lookup failed ({activeReceipt.failure_reason}). Crux refuses to guess missing metrics and marks this gap explicitly.
                    </div>
                  ) : (
                    <div className="mt-3 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
                      {Object.entries(activeReceipt.extracted_metrics).map(([k, v]) => (
                        <div
                          key={k}
                          className="rounded-lg bg-white/[0.02] border border-white/[0.06] px-2.5 py-2 min-w-0"
                        >
                          <div className="font-mono text-[10px] text-[#8490a6] truncate" title={k}>
                            {k}
                          </div>
                          <div className="mt-0.5 font-mono text-[12px] text-[#eef1f6] truncate" title={v}>
                            {v}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </motion.div>
              )}
            </AnimatePresence>

            {/* Keyed Trial Body (direct keyed motion) */}
            <motion.div
              key={selectedProtocol}
              initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
              animate={{ opacity: 1, y: 0 }}
              transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
              className="mt-6 space-y-5"
            >
              {/* STEP 1: Side-by-Side Blind Debate */}
              <div className="grid grid-cols-1 lg:grid-cols-[1fr_auto_1fr] gap-5 items-stretch">
                {/* Bull Case */}
                <motion.div
                  initial={{ opacity: 0, scale: reduced ? 1 : SCALE_ENTER }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                  className="rounded-xl bg-[#090d15] border border-white/[0.08] border-t-2 border-t-[#38bdf8]/75 p-5 sm:p-6 flex flex-col justify-between min-w-0"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2 pb-3.5 border-b border-white/[0.07]">
                      <div>
                        <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[#38bdf8]">
                          Bull Case
                        </span>
                        <h3 className="text-[16px] font-semibold text-[#eef1f6] mt-0.5">
                          Why {courtCase.name} could win
                        </h3>
                      </div>
                      <span className="rounded-full bg-[#38bdf8]/10 border border-[#38bdf8]/25 px-2.5 py-0.5 text-[11px] font-medium text-[#38bdf8]">
                        Upside Analyst
                      </span>
                    </div>

                    <ul className="mt-4 space-y-3.5 text-[14px] leading-[1.6] text-[#b6c0d2]">
                      {courtCase.bullClaims.map((claim, idx) => (
                        <li key={idx} className="flex items-start gap-2.5">
                          <span className="mt-2 h-1.5 w-1.5 rounded-full bg-[#38bdf8] shrink-0" />
                          <span>
                            {claim.text}
                            {renderSourceChips(claim.receiptIds)}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </motion.div>

                {/* Center Blind Wall Divider */}
                <div
                  className="flex lg:flex-col items-center justify-center gap-2.5 py-1 lg:px-1"
                  aria-label="Blind Wall: Zero cross-talk between Bull and Bear AI"
                >
                  <motion.div
                    animate={{ opacity: activeStage === 1 ? 1 : 0.45 }}
                    transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                    className="h-px w-full lg:w-px lg:h-full bg-gradient-to-r lg:bg-gradient-to-b from-transparent via-[#38bdf8]/45 to-transparent"
                  />
                  <div
                    className={[
                      'shrink-0 rounded-full border px-3 py-1.5 text-[11px] font-medium flex items-center gap-1.5 whitespace-nowrap transition-colors duration-200',
                      activeStage === 1
                        ? 'bg-[#111827] border-[#38bdf8]/45 text-[#eef1f6]'
                        : 'bg-[#090d15] border-white/[0.10] text-[#b6c0d2]',
                    ].join(' ')}
                  >
                    <Lock className="w-3 h-3 text-[#38bdf8]" aria-hidden="true" />
                    <span>Blind Wall · Zero Cross-Talk</span>
                  </div>
                  <motion.div
                    animate={{ opacity: activeStage === 1 ? 1 : 0.45 }}
                    transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                    className="h-px w-full lg:w-px lg:h-full bg-gradient-to-r lg:bg-gradient-to-b from-transparent via-[#f43f5e]/45 to-transparent"
                  />
                </div>

                {/* Bear Case */}
                <motion.div
                  initial={{ opacity: 0, scale: reduced ? 1 : SCALE_ENTER }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={
                    reduced
                      ? { duration: 0 }
                      : { duration: DURATION.enter, delay: STAGGER, ease: EASE_ENTER }
                  }
                  className="rounded-xl bg-[#090d15] border border-white/[0.08] border-t-2 border-t-[#f43f5e]/75 p-5 sm:p-6 flex flex-col justify-between min-w-0"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2 pb-3.5 border-b border-white/[0.07]">
                      <div>
                        <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[#fb7185]">
                          Bear Case
                        </span>
                        <h3 className="text-[16px] font-semibold text-[#eef1f6] mt-0.5">
                          What could go wrong
                        </h3>
                      </div>
                      <span className="rounded-full bg-[#f43f5e]/11 border border-[#f43f5e]/28 px-2.5 py-0.5 text-[11px] font-medium text-[#fb7185]">
                        Risk Skeptic
                      </span>
                    </div>

                    <ul className="mt-4 space-y-3.5 text-[14px] leading-[1.6] text-[#b6c0d2]">
                      {courtCase.bearClaims.map((claim, idx) => (
                        <li key={idx} className="flex items-start gap-2.5">
                          <span className="mt-2 h-1.5 w-1.5 rounded-full bg-[#f43f5e] shrink-0" />
                          <span>
                            {claim.text}
                            {renderSourceChips(claim.receiptIds)}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </motion.div>
              </div>

              {/* STEP 2: Compact Human Fact-Check Strip */}
              <motion.div
                animate={{
                  opacity: activeStage >= 2 ? 1 : 0.72,
                  y: activeStage >= 2 || reduced ? 0 : 8,
                }}
                transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                className={[
                  'rounded-xl border px-4 sm:px-5 py-3.5 flex flex-wrap items-center justify-between gap-3 transition-colors duration-200',
                  activeStage >= 2
                    ? 'bg-[#10b981]/[0.07] border-[#10b981]/25'
                    : 'bg-[#090d15] border-white/[0.10]',
                ].join(' ')}
              >
                <div className="flex items-center gap-2.5 text-[13.5px]">
                  <ShieldCheck
                    className={[
                      'w-4 h-4 shrink-0',
                      activeStage >= 2 ? 'text-[#34d399]' : 'text-[#38bdf8]',
                    ].join(' ')}
                    aria-hidden="true"
                  />
                  <span
                    className={[
                      'font-semibold',
                      activeStage >= 2 ? 'text-[#34d399]' : 'text-[#eef1f6]',
                    ].join(' ')}
                  >
                    {activeStage >= 2 ? 'Fact-Checker Passed' : 'Fact-Checker Pending'}
                  </span>
                  <span className="text-[#b6c0d2]">
                    {activeStage >= 2
                      ? `Every number matched saved blockchain receipts within 0.5% (${courtCase.factCheckSummary.droppedLines} claims dropped).`
                      : 'Waiting for blind Bull & Bear briefs to finish before verifying every number against saved receipts…'}
                  </span>
                </div>
                <span
                  className={[
                    'font-mono text-[11.5px]',
                    activeStage >= 2 ? 'text-[#34d399]' : 'text-[#8490a6]',
                  ].join(' ')}
                >
                  {activeStage >= 2
                    ? `${courtCase.factCheckSummary.checkedMetrics} metrics verified`
                    : 'Step 2 pending'}
                </span>
              </motion.div>

              {/* STEP 3: Prominent Independent Judge Verdict Banner */}
              <motion.div
                animate={{
                  opacity: activeStage >= 3 ? 1 : 0.72,
                  y: activeStage >= 3 || reduced ? 0 : 12,
                }}
                transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                className="rounded-xl bg-[#090d15] border border-white/[0.12] p-5 sm:p-7 shadow-[inset_0_1px_0_0_rgba(255,255,255,0.10)]"
              >
                {activeStage < 3 ? (
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                    <div>
                      <div className="inline-flex items-center gap-2">
                        <Scale className="w-4 h-4 text-[#8490a6]" aria-hidden="true" />
                        <span className="font-mono text-[11px] uppercase tracking-[0.12em] text-[#8490a6]">
                          Step 3 · Independent Judge Waiting
                        </span>
                      </div>
                      <p className="mt-2 text-[14px] text-[#b6c0d2]">
                        {activeStage === 1
                          ? 'Bull and Bear briefs are still sealed behind the Blind Wall. The Judge cannot read them until Fact-Check clears.'
                          : 'Fact-Checker verified every metric. Convening the distinct-family Judge to deliver the final verdict…'}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleSelectStage(3)}
                      className="shrink-0 rounded-lg border border-white/[0.14] bg-white/[0.04] px-3.5 py-2 text-[12px] font-medium text-[#eef1f6] hover:border-white/28 cursor-pointer"
                    >
                      Reveal Verdict Now
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="inline-flex items-center gap-2">
                        <Scale className="w-4 h-4 text-[#34d399]" aria-hidden="true" />
                        <span className="font-mono text-[11px] uppercase tracking-[0.12em] text-[#34d399]">
                          Independent Judge Verdict · Separate AI Family
                        </span>
                      </div>
                      <span className="rounded-full bg-[#10b981]/10 border border-[#10b981]/25 px-2.5 py-0.5 text-[11px] font-medium text-[#34d399]">
                        Auto-Verified
                      </span>
                    </div>

                    {/* 1-Sentence High-Contrast Human Takeaway */}
                    <p className="mt-3.5 text-[17px] sm:text-[19px] leading-[1.48] font-medium text-[#eef1f6] max-w-4xl">
                      {courtCase.verdict.takeaway}
                    </p>

                    {/* Two Airy Columns separated by subtle hairline */}
                    <div className="mt-6 pt-6 border-t border-white/[0.08] grid grid-cols-1 lg:grid-cols-12 gap-6">
                      {/* Left: The Open Question */}
                      <div className="lg:col-span-6">
                        <div className="inline-flex items-center gap-2 text-[12px] font-semibold text-[#fbbf24]">
                          <span className="h-1.5 w-1.5 rounded-full bg-[#fbbf24]" aria-hidden="true" />
                          <span>The Open Question (No Fake Consensus)</span>
                        </div>
                        <p className="mt-2 text-[14px] leading-[1.6] text-[#b6c0d2]">
                          {courtCase.verdict.openQuestion}
                          {renderSourceChips(courtCase.verdict.openQuestionReceipts)}
                        </p>
                      </div>

                      {/* Right: 30-Day Odds Meter */}
                      <div className="lg:col-span-6 lg:border-l lg:border-white/[0.08] lg:pl-6">
                        <div className="text-[12px] font-semibold text-[#eef1f6]">
                          30-Day Tracked Forecast
                        </div>
                        <p className="mt-1 text-[13.5px] text-[#b6c0d2] leading-[1.5]">
                          {courtCase.verdict.forecastQuestion}
                        </p>

                        <div className="mt-4 space-y-3">
                          <div>
                            <div className="flex items-center justify-between text-[12px] mb-1.5">
                              <span className="font-medium text-[#eef1f6]">Crux Estimate</span>
                              <AnimatedMetric
                                value={courtCase.verdict.pModel * 100}
                                format={(n) => `${n.toFixed(0)}%`}
                                duration={DURATION.enter}
                                className="text-[14px] font-semibold text-[#38bdf8]"
                              />
                            </div>
                            <div className="h-2 w-full rounded-full bg-white/[0.07] overflow-hidden">
                              <motion.div
                                className="h-full rounded-full bg-[#38bdf8]"
                                initial={false}
                                animate={{ width: `${courtCase.verdict.pModel * 100}%` }}
                                transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                              />
                            </div>
                          </div>

                          <div>
                            <div className="flex items-center justify-between text-[12px] mb-1.5">
                              <span className="text-[#8490a6]">
                                Market Baseline ({courtCase.verdict.baselineLabel})
                              </span>
                              <AnimatedMetric
                                value={courtCase.verdict.pBaseline * 100}
                                format={(n) => `${n.toFixed(0)}%`}
                                duration={DURATION.enter}
                                className="text-[13px] text-[#b6c0d2]"
                              />
                            </div>
                            <div className="h-1.5 w-full rounded-full bg-white/[0.07] overflow-hidden">
                              <motion.div
                                className="h-full rounded-full bg-white/35"
                                initial={false}
                                animate={{ width: `${courtCase.verdict.pBaseline * 100}%` }}
                                transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                              />
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </>
                )}
              </motion.div>

              {/* Progressive Disclosure: Full Technical Contract & Cross-Model Provenance */}
              <ExpandableProof
                label="Inspect Technical Contract & Cross-Model Provenance"
                badge={`${courtCase.verdict.contractId} · Gate V4.1 / D2`}
              >
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 font-mono text-[12px]">
                  <div className="lg:col-span-6 space-y-2.5">
                    <div className="text-[10.5px] uppercase tracking-[0.12em] text-[#8490a6]">
                      Cross-Model Separation & Quant Stress Supplement
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">Blind Benches (No Cross-Talk)</span>
                      <span className="text-[#eef1f6]">{courtCase.verdict.benchModel}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">Distinct-Family Judge</span>
                      <span className="text-[#34d399]">{courtCase.verdict.judgeModel}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">Stage-2 Quant CalcReceipt</span>
                      <span className="text-[#38bdf8]">
                        {courtCase.factCheckSummary.calcReceiptId} ({courtCase.factCheckSummary.horizonDays}d)
                      </span>
                    </div>
                    <div className="pt-2 flex flex-wrap gap-2">
                      {courtCase.factCheckSummary.regimes.map((r) => (
                        <span
                          key={r.regime}
                          className={[
                            'rounded px-2 py-1 text-[10.5px] border',
                            flagBadgeClass(r.flag),
                          ].join(' ')}
                        >
                          {r.regime}: {r.flag}
                        </span>
                      ))}
                    </div>
                  </div>

                  <div className="lg:col-span-6 space-y-2.5">
                    <div className="text-[10.5px] uppercase tracking-[0.12em] text-[#8490a6]">
                      CruxForecastContract (Typed JSON · Zero Custom DSL)
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">classification</span>
                      <span className="text-[#eef1f6] truncate">{courtCase.verdict.classification}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">oracle_template</span>
                      <span className="text-[#38bdf8]">{courtCase.verdict.oracleTemplateId}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">unconditional_brier_inclusion</span>
                      <span className="text-[#34d399]">true (strictly 0 | 1)</span>
                    </div>
                    <div className="flex items-center justify-between gap-2 py-1.5 border-b border-white/[0.06]">
                      <span className="text-[#8490a6]">resolve_at_utc</span>
                      <span className="text-[#b6c0d2]">{courtCase.verdict.resolveAt}</span>
                    </div>
                    <div className="rounded-lg bg-[#06080d] border border-white/[0.06] p-2.5 text-[11px] text-[#b6c0d2]">
                      <div className="text-[#fbbf24] mb-1">
                        Risk Watch ({courtCase.verdict.riskWatch.watchId}) · exempts_brier: false
                      </div>
                      <div>{courtCase.verdict.riskWatch.description}</div>
                    </div>
                  </div>
                </div>
              </ExpandableProof>
            </motion.div>
          </div>
        </Reveal>
      </div>
    </section>
  );
}
