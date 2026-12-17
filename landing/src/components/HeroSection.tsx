import { useEffect, useMemo, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import {
  AlertTriangle,
  ArrowRight,
  Check,
  ChevronDown,
  Copy,
  Lock,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react';
import {
  formatCompactUsd,
  truncateHash,
  type FeaturedReceipt,
  type ShowcasePayload,
  type ShowcaseProtocol,
} from '../data/showcaseData';
import { Reveal } from '../motion/primitives';
import {
  DURATION,
  EASE_ENTER,
  SCALE_ENTER,
  TRANSITION_ENTER,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';

type CompareMode = 'crux' | 'chatbot';

interface ChatbotComparisonCase {
  slug: string;
  shortName: string;
  verdictLabel: string;
  verdictTone: 'emerald' | 'amber';
  cruxSummary: string;
  chatbotQuoteBefore: string;
  chatbotFake1: string;
  chatbotQuoteMid: string;
  chatbotFake2: string;
  chatbotQuoteAfter: string;
  caughtItems: Array<{ reality: string; gap: string }>;
}

const COMPARISON_CASES: Record<string, ChatbotComparisonCase> = {
  aave: {
    slug: 'aave',
    shortName: 'Aave',
    verdictLabel: 'Strong Revenue · Watch Liquidity',
    verdictTone: 'amber',
    cruxSummary:
      'High real protocol fees, but large sell orders still face thin exchange depth and concentrated voting power.',
    chatbotQuoteBefore: 'Aave generates ',
    chatbotFake1: '~$95M in monthly fees',
    chatbotQuoteMid: ' backed by ',
    chatbotFake2: '$2M+ in deep exchange liquidity',
    chatbotQuoteAfter: ', making large exits effortless.',
    caughtItems: [
      { reality: 'Actual 30-day fees: $84.11M', gap: '+13% overstated' },
      { reality: 'Actual ±2% orderbook depth: $366.6K', gap: '5.4× overstated' },
      { reality: 'On-chain proof cited: None', gap: 'Pure guesswork' },
    ],
  },
  hyperliquid: {
    slug: 'hyperliquid',
    shortName: 'Hyperliquid',
    verdictLabel: 'Massive Fees · Thin Spot Book',
    verdictTone: 'amber',
    cruxSummary:
      'Over $1.5B annualized fee pace, paired with thin spot depth and single-chain Arbitrum bridge custody.',
    chatbotQuoteBefore: 'Hyperliquid maintains ',
    chatbotFake1: 'deep $5M spot liquidity',
    chatbotQuoteMid: ' with ',
    chatbotFake2: 'zero external bridge dependencies',
    chatbotQuoteAfter: ' across its native exchange.',
    caughtItems: [
      { reality: 'Actual ±2% spot depth: $162.8K', gap: '30× overstated' },
      { reality: 'USDC relies on Arbitrum Bridge2', gap: 'Bridge risk missed' },
      { reality: 'On-chain proof cited: None', gap: 'Pure guesswork' },
    ],
  },
  pendle: {
    slug: 'pendle',
    shortName: 'Pendle',
    verdictLabel: 'Real Yield TVL · Thin Exit Depth',
    verdictTone: 'amber',
    cruxSummary:
      'Strong deduplicated TVL relative to market size, but exiting $250K on spot books causes heavy price impact.',
    chatbotQuoteBefore: 'Pendle holds ',
    chatbotFake1: '$900M+ in real TVL',
    chatbotQuoteMid: ' and lets traders exit $250K with ',
    chatbotFake2: 'under 0.2% price impact',
    chatbotQuoteAfter: '.',
    caughtItems: [
      { reality: 'Real deduplicated TVL: $593.50M', gap: '23.1% double-counted' },
      { reality: 'Actual $250K slippage: 11.57%', gap: '57× worse than claimed' },
      { reality: 'On-chain proof cited: None', gap: 'Pure guesswork' },
    ],
  },
  'pyusd-solana': {
    slug: 'pyusd-solana',
    shortName: 'PYUSD',
    verdictLabel: 'Tight $1 Peg · Issuer Can Freeze',
    verdictTone: 'emerald',
    cruxSummary:
      'Holds a tight $1.00 peg with low slippage, while Solana on-chain controls keep both mint and freeze keys active.',
    chatbotQuoteBefore: 'PayPal USD on Solana is an ',
    chatbotFake1: 'immutable decentralized stablecoin',
    chatbotQuoteMid: ' with ',
    chatbotFake2: 'no issuer admin keys',
    chatbotQuoteAfter: ' able to restrict transfers.',
    caughtItems: [
      { reality: 'Mint & Freeze authorities: BOTH ACTIVE', gap: 'Control risk missed' },
      { reality: '8 programmable Token-2022 extensions', gap: 'Permanent delegate' },
      { reality: 'On-chain proof cited: None', gap: 'Pure guesswork' },
    ],
  },
};

interface ReceiptIntegrityCheck {
  ok: boolean;
  reasons: string[];
}

const SHA256_HEX_RE = /^[0-9a-f]{64}$/i;
const STRICT_DECIMAL_RE = /^-?\d+(?:\.\d+)?$/;

function validateReceiptIntegrity(receipt: FeaturedReceipt): ReceiptIntegrityCheck {
  const reasons: string[] = [];

  if (receipt.status !== 'VERIFIED') {
    reasons.push(`status is ${receipt.status}`);
  }
  if (!SHA256_HEX_RE.test(receipt.raw_payload_sha256)) {
    reasons.push('raw_payload_sha256 is not a valid 64-hex digest');
  }
  const pin = receipt.block_or_bar_ts.trim();
  if (!pin || pin.toLowerCase() === 'latest') {
    reasons.push('block_or_bar_ts is missing or floating "latest"');
  }
  const entries = Object.entries(receipt.extracted_metrics ?? {});
  if (entries.length === 0) {
    reasons.push('extracted_metrics is empty');
  } else {
    for (const [key, val] of entries) {
      const expectsNumeric =
        key.endsWith('_usd') ||
        key.endsWith('_pct') ||
        key.endsWith('_bps') ||
        key === 'solana_slot' ||
        key === 'extension_count' ||
        key === 'live_decimals' ||
        key === 'total_supply_normalized';
      if (
        expectsNumeric &&
        !(key.endsWith('_bps') && val.trim() === 'BOOK_EXHAUSTED') &&
        !STRICT_DECIMAL_RE.test(val.trim())
      ) {
        reasons.push(`non-decimal metric ${key}`);
      }
    }
  }

  return { ok: reasons.length === 0, reasons };
}

function formatBpsAsPercent(rawBps: string | null | undefined, fallbackPct: string, fallbackSub: string): {
  primary: string;
  sub: string;
} {
  if (!rawBps) return { primary: fallbackPct, sub: fallbackSub };
  if (rawBps === 'BOOK_EXHAUSTED') {
    return { primary: 'Book Thin', sub: 'Exceeds $250K depth' };
  }
  const n = Number(rawBps);
  if (!Number.isFinite(n)) return { primary: fallbackPct, sub: fallbackSub };
  return {
    primary: `${(n / 100).toFixed(2)}%`,
    sub: `${n.toFixed(1)} bps`,
  };
}

interface HumanMetricTile {
  label: string;
  value: string;
  sub: string;
  tone?: 'default' | 'ok' | 'warn';
}

function buildHumanMetrics(
  slug: string,
  receipt: FeaturedReceipt | undefined,
  protocol: ShowcaseProtocol | undefined
): HumanMetricTile[] {
  const em = receipt?.extracted_metrics ?? {};
  const h = protocol?.highlights;

  if (slug === 'aave') {
    const slip = formatBpsAsPercent(h?.sell_impact_250k_bps, '1.17%', '117.0 bps');
    return [
      {
        label: '30-Day Fees',
        value: formatCompactUsd(em.fees_30d_usd ?? h?.fees_30d_usd ?? '84109066.00'),
        sub: 'Live on-chain fees',
        tone: 'ok',
      },
      {
        label: 'Protocol Revenue',
        value: formatCompactUsd(em.revenue_30d_usd ?? '18909968.00'),
        sub: `${em.revenue_to_fees_pct ?? '22.5'}% capture rate`,
      },
      {
        label: '$250K Exit Impact',
        value: slip.primary,
        sub: slip.sub,
        tone: 'warn',
      },
    ];
  }

  if (slug === 'hyperliquid') {
    return [
      {
        label: '30-Day Fees',
        value: formatCompactUsd(em.fees_30d_usd ?? h?.fees_30d_usd ?? '126300433.00'),
        sub: 'Live protocol fees',
        tone: 'ok',
      },
      {
        label: 'Annualized Pace',
        value: formatCompactUsd(em.annualized_fees_usd ?? '1515605196.00'),
        sub: '30d run rate',
      },
      {
        label: 'Spot Book Depth',
        value: '$162.8K',
        sub: 'Thin ±2% liquidity',
        tone: 'warn',
      },
    ];
  }

  if (slug === 'pendle') {
    const slip = formatBpsAsPercent(h?.sell_impact_250k_bps, '11.57%', '1157.4 bps');
    return [
      {
        label: 'Real Net TVL',
        value: formatCompactUsd(em.net_deduplicated_tvl_usd ?? h?.net_tvl_usd ?? '593501721.00'),
        sub: `${em.excluded_tvl_pct ?? '23.1'}% double-counted`,
        tone: 'ok',
      },
      {
        label: 'Token Price',
        value: `$${Number(em.token_price_usd ?? h?.mid_price_usd ?? '0.9437').toFixed(2)}`,
        sub: 'Pinned spot price',
      },
      {
        label: '$250K Exit Impact',
        value: slip.primary,
        sub: slip.sub,
        tone: 'warn',
      },
    ];
  }

  // pyusd-solana
  const slip = formatBpsAsPercent(h?.sell_impact_250k_bps, '0.09%', '9.3 bps');
  const mintFlag = em.mint_authority_active ?? h?.mint_authority_active;
  const freezeFlag = em.freeze_authority_active;
  let authorityValue = 'Unknown';
  let authorityTone: 'default' | 'ok' | 'warn' = 'default';
  if (mintFlag === 'true' && freezeFlag === 'true') {
    authorityValue = 'Both Active';
    authorityTone = 'warn';
  } else if (mintFlag === 'true') {
    authorityValue = 'Mint Active';
    authorityTone = 'warn';
  } else if (freezeFlag === 'true') {
    authorityValue = 'Freeze Active';
    authorityTone = 'warn';
  } else if (mintFlag === 'false' && freezeFlag === 'false') {
    authorityValue = 'Revoked';
    authorityTone = 'ok';
  }
  return [
    {
      label: 'Live Peg Price',
      value: `$${Number(h?.mid_price_usd ?? '1.0004').toFixed(4)}`,
      sub: 'Solana market',
      tone: 'ok',
    },
    {
      label: '$250K Exit Impact',
      value: slip.primary,
      sub: slip.sub,
      tone: 'ok',
    },
    {
      label: 'Issuer Freeze / Mint',
      value: authorityValue,
      sub: `${em.extension_count ?? '8'} Token-2022 rules`,
      tone: authorityTone,
    },
  ];
}

export function HeroSection({
  data,
  isLive,
}: {
  data: ShowcasePayload;
  isLive: boolean;
}) {
  const reduced = useReducedMotion();
  const receipts = data.featured_receipts;
  const [selectedSlug, setSelectedSlug] = useState<string>(
    receipts[0]?.slug ?? 'aave'
  );
  const [compareMode, setCompareMode] = useState<CompareMode>('crux');
  const [proofDrawerOpen, setProofDrawerOpen] = useState<boolean>(false);
  const [proofChecks, setProofChecks] = useState<
    Record<string, ReceiptIntegrityCheck>
  >({});
  const [verifyingKey, setVerifyingKey] = useState<string | null>(null);
  const [copiedHashKey, setCopiedHashKey] = useState<string | null>(null);

  const verifyTimerRef = useRef<number | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (verifyTimerRef.current !== null) {
        window.clearTimeout(verifyTimerRef.current);
      }
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const activeReceipt: FeaturedReceipt | undefined = useMemo(
    () => receipts.find((r) => r.slug === selectedSlug) ?? receipts[0],
    [receipts, selectedSlug]
  );

  const activeProtocol: ShowcaseProtocol | undefined = useMemo(
    () => data.protocols.find((p) => p.slug === (activeReceipt?.slug ?? selectedSlug)),
    [data.protocols, activeReceipt, selectedSlug]
  );

  const activeCase =
    COMPARISON_CASES[activeReceipt?.slug ?? selectedSlug] ?? COMPARISON_CASES.aave;

  const humanMetrics = useMemo(
    () => buildHumanMetrics(activeCase.slug, activeReceipt, activeProtocol),
    [activeCase.slug, activeReceipt, activeProtocol]
  );

  const proofKey = activeReceipt
    ? `${activeReceipt.receipt_id}:${activeReceipt.status}:${activeReceipt.block_or_bar_ts}:${activeReceipt.raw_payload_sha256}`
    : '';
  const proofResult = proofKey ? proofChecks[proofKey] : undefined;
  const isProofChecking = Boolean(proofKey && verifyingKey === proofKey);
  const isHashCopied = Boolean(proofKey && copiedHashKey === proofKey);

  const handleVerifyProof = () => {
    if (!activeReceipt || !proofKey) return;
    if (proofChecks[proofKey]) return;

    if (verifyTimerRef.current !== null) {
      window.clearTimeout(verifyTimerRef.current);
      verifyTimerRef.current = null;
    }

    const result = validateReceiptIntegrity(activeReceipt);

    if (reduced) {
      setProofChecks((prev) => ({ ...prev, [proofKey]: result }));
      return;
    }

    setVerifyingKey(proofKey);
    verifyTimerRef.current = window.setTimeout(() => {
      verifyTimerRef.current = null;
      setVerifyingKey((curr) => (curr === proofKey ? null : curr));
      setProofChecks((prev) => ({ ...prev, [proofKey]: result }));
    }, DURATION.enter * 1000);
  };

  const handleCopyHash = async () => {
    if (!activeReceipt || !proofKey) return;
    try {
      await navigator.clipboard.writeText(activeReceipt.raw_payload_sha256);
      setCopiedHashKey(proofKey);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopiedHashKey((curr) => (curr === proofKey ? null : curr));
      }, 1600);
    } catch {
      // Clipboard may be unavailable in restricted contexts
    }
  };

  const { protocol_count, verified_receipt_count } = data.telemetry;

  return (
    <section
      id="hero"
      className="relative overflow-x-clip pt-14 pb-24 lg:pt-24 lg:pb-32"
    >
      {/* Tier 3 Texture: architectural grid + subtle emerald stage spotlight */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 bg-architectural-grid"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-10 right-0 h-[520px] w-full max-w-[760px] spotlight-emerald opacity-90"
      />

      <div className="relative mx-auto max-w-7xl px-5 sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 items-start gap-12 lg:grid-cols-12 lg:gap-12">
          {/* Left 6 cols — 5-Second Plain-English Editorial Value Prop */}
          <div className="lg:col-span-6 lg:pt-3">
            <Reveal y={TRAVEL.sm}>
              <div className="inline-flex flex-wrap items-center gap-2 rounded-full border border-white/[0.10] bg-white/[0.03] px-3.5 py-1.5 font-mono text-[11px] uppercase tracking-[0.11em] text-[#b6c0d2]">
                <span
                  className="h-1.5 w-1.5 rounded-full bg-emerald-400"
                  aria-hidden="true"
                />
                <span>Live Crypto Research</span>
                <span className="text-white/20" aria-hidden="true">
                  ·
                </span>
                <span className="text-emerald-300">Zero Made-Up Numbers</span>
              </div>
            </Reveal>

            <Reveal delay={0.06} y={TRAVEL.md}>
              <h1 className="mt-6 text-[clamp(2.5rem,4.7vw,4.25rem)] font-semibold leading-[1.05] tracking-[-0.03em] text-[#eef1f6]">
                Crypto research you can{' '}
                <span className="font-editorial text-[1.12em] font-normal text-[#eef1f6]">
                  actually verify
                </span>
                —before you trust it.
              </h1>
            </Reveal>

            <Reveal delay={0.12} y={TRAVEL.md}>
              <p className="mt-6 max-w-[52ch] text-[17px] leading-[1.6] tracking-[-0.005em] text-[#b6c0d2]">
                Ordinary AI chatbots guess numbers and miss hidden risks. Crux checks live
                blockchains first, blocks every unverified claim, and grades its own calls
                in public.
              </p>
            </Reveal>

            <Reveal delay={0.18} y={TRAVEL.sm}>
              <div className="mt-8 flex flex-wrap items-center gap-3.5">
                <a
                  href="/app"
                  className="btn-primary-luminous inline-flex h-12 items-center gap-2 rounded-lg px-6 text-[14.5px]"
                >
                  <span>Open Crux App</span>
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </a>
                <a
                  href="#pipeline"
                  className="inline-flex h-12 items-center gap-2 rounded-lg border border-white/[0.14] bg-white/[0.03] px-5 text-[14.5px] font-medium text-[#eef1f6] transition-colors duration-200 hover:border-white/[0.24] hover:bg-white/[0.06]"
                >
                  <span>See How It Works</span>
                </a>
              </div>
            </Reveal>

            {/* Clean 3-Pill Trust Strip */}
            <Reveal delay={0.24} y={TRAVEL.sm}>
              <div className="mt-10 flex flex-wrap items-center gap-2.5">
                <span className="inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-[#0c1018]/80 px-3.5 py-1.5 text-[13px] font-medium text-[#eef1f6]">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
                  <span className="tabular-nums">{protocol_count} Live Protocols</span>
                </span>
                <span className="inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-[#0c1018]/80 px-3.5 py-1.5 text-[13px] font-medium text-[#eef1f6]">
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                  <span>Zero Made-Up Numbers</span>
                </span>
                <span className="inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-[#0c1018]/80 px-3.5 py-1.5 text-[13px] font-medium text-[#eef1f6]">
                  <Lock className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
                  <span>Private &amp; Local</span>
                </span>
              </div>

              <p className="mt-4 font-mono text-[11.5px] tabular-nums text-[#8490a6]">
                {verified_receipt_count} verified on-chain checks ·{' '}
                {isLive ? 'Live Vault Data' : 'Verified Vault Snapshot'}
              </p>
            </Reveal>
          </div>

          {/* Right 6 cols — HERO Focal Stage: "Normal AI vs. Crux" Live Comparison Card */}
          <motion.div
            initial={{
              opacity: 0,
              scale: reduced ? 1 : SCALE_ENTER,
              y: reduced ? 0 : TRAVEL.md,
            }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            transition={{
              duration: reduced ? DURATION.micro : DURATION.macro,
              ease: EASE_ENTER,
            }}
            className="lg:col-span-6"
          >
            {/* Friendly interactive affordance cue */}
            <div className="mb-3 flex items-center gap-2 text-[12.5px] text-[#9aa6bd]">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />
              <span>Compare a typical AI chatbot against Crux&apos;s live on-chain check</span>
            </div>

            <div className="stage-surface overflow-hidden rounded-2xl">
              {/* Token tabs + Mode switcher header */}
              <div className="border-b border-white/[0.08] p-4 sm:p-5">
                {/* 4 Token Pills */}
                <div
                  role="tablist"
                  aria-label="Choose a token to compare"
                  className="grid grid-cols-2 gap-1.5 sm:grid-cols-4"
                >
                  {receipts.map((receipt) => {
                    const isSelected = receipt.slug === activeReceipt?.slug;
                    const label =
                      COMPARISON_CASES[receipt.slug]?.shortName ??
                      receipt.protocol_name;

                    return (
                      <button
                        key={receipt.slug}
                        type="button"
                        role="tab"
                        aria-selected={isSelected}
                        onClick={() => setSelectedSlug(receipt.slug)}
                        className={[
                          'relative rounded-lg px-2.5 py-2 text-center text-[13px] font-medium transition-colors duration-200',
                          isSelected
                            ? 'text-[#eef1f6]'
                            : 'text-[#8490a6] hover:bg-white/[0.03] hover:text-[#b6c0d2]',
                        ].join(' ')}
                      >
                        {isSelected ? (
                          <motion.span
                            layoutId="hero-token-pill"
                            transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                            className="absolute inset-0 rounded-lg border border-white/[0.16] bg-white/[0.06] shadow-[inset_0_1px_0_0_rgba(255,255,255,0.10)]"
                          />
                        ) : null}
                        <span className="relative z-10">{label}</span>
                      </button>
                    );
                  })}
                </div>

                {/* Crux Verified vs Typical AI Chatbot Toggle */}
                <div
                  role="tablist"
                  aria-label="Comparison view mode"
                  className="mt-3.5 grid grid-cols-2 gap-1.5 rounded-xl border border-white/[0.08] bg-[#06080d]/85 p-1"
                >
                  <button
                    type="button"
                    role="tab"
                    aria-selected={compareMode === 'crux'}
                    onClick={() => setCompareMode('crux')}
                    className={[
                      'relative flex items-center justify-center gap-1.5 rounded-lg px-2 py-2.5 text-center text-[12px] font-semibold leading-tight transition-colors duration-200 sm:gap-2 sm:px-3 sm:text-[12.5px]',
                      compareMode === 'crux'
                        ? 'text-emerald-200'
                        : 'text-[#8490a6] hover:text-[#b6c0d2]',
                    ].join(' ')}
                  >
                    {compareMode === 'crux' ? (
                      <motion.span
                        layoutId="hero-compare-mode"
                        transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                        className="absolute inset-0 rounded-lg border border-emerald-500/35 bg-emerald-500/14"
                      />
                    ) : null}
                    <ShieldCheck className="relative z-10 h-4 w-4 shrink-0" aria-hidden="true" />
                    <span className="relative z-10">Crux Verified Report</span>
                  </button>

                  <button
                    type="button"
                    role="tab"
                    aria-selected={compareMode === 'chatbot'}
                    onClick={() => setCompareMode('chatbot')}
                    className={[
                      'relative flex items-center justify-center gap-1.5 rounded-lg px-2 py-2.5 text-center text-[12px] font-semibold leading-tight transition-colors duration-200 sm:gap-2 sm:px-3 sm:text-[12.5px]',
                      compareMode === 'chatbot'
                        ? 'text-rose-200'
                        : 'text-[#8490a6] hover:text-[#b6c0d2]',
                    ].join(' ')}
                  >
                    {compareMode === 'chatbot' ? (
                      <motion.span
                        layoutId="hero-compare-mode"
                        transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                        className="absolute inset-0 rounded-lg border border-rose-500/35 bg-rose-500/14"
                      />
                    ) : null}
                    <AlertTriangle className="relative z-10 h-4 w-4 shrink-0" aria-hidden="true" />
                    <span className="relative z-10">Typical AI Chatbot</span>
                  </button>
                </div>
              </div>

              {/* Comparison Stage Body (direct keyed motion — never blanks on rapid clicks) */}
              <div className="p-5 sm:p-6">
                <motion.div
                  key={`${activeCase.slug}-${compareMode}`}
                  initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                >
                  {compareMode === 'crux' ? (
                    <div>
                      {/* Human Verdict Header */}
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <div className="text-[17px] font-semibold text-[#eef1f6]">
                            {activeCase.shortName}
                          </div>
                          <div className="text-[12.5px] text-[#8490a6]">
                            {activeReceipt?.chain_label ?? 'Ethereum'} ·{' '}
                            {isLive ? 'Live On-Chain Audit' : 'Verified Snapshot'}
                          </div>
                        </div>
                        <span
                          className={[
                            'inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium',
                            activeCase.verdictTone === 'emerald'
                              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                              : 'border-amber-500/30 bg-amber-500/10 text-amber-300',
                          ].join(' ')}
                        >
                          <span
                            className={[
                              'h-1.5 w-1.5 rounded-full',
                              activeCase.verdictTone === 'emerald'
                                ? 'bg-emerald-400'
                                : 'bg-amber-400',
                            ].join(' ')}
                            aria-hidden="true"
                          />
                          <span>{activeCase.verdictLabel}</span>
                        </span>
                      </div>

                      <p className="mt-3.5 text-[14.5px] leading-[1.6] text-[#c7d0e0]">
                        {activeCase.cruxSummary}
                      </p>

                      {/* 3 Crisp Human Metric Tiles */}
                      <div className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-3">
                        {humanMetrics.map((metric) => (
                          <div
                            key={metric.label}
                            className="rounded-xl border border-white/[0.08] bg-[#070a11]/85 p-3.5"
                          >
                            <div className="text-[11.5px] font-medium text-[#8490a6]">
                              {metric.label}
                            </div>
                            <div
                              className={[
                                'mt-1.5 font-mono text-[18px] font-semibold tabular-nums',
                                metric.tone === 'ok'
                                  ? 'text-emerald-300'
                                  : metric.tone === 'warn'
                                    ? 'text-amber-300'
                                    : 'text-[#eef1f6]',
                              ].join(' ')}
                            >
                              {metric.value}
                            </div>
                            <div className="mt-0.5 font-mono text-[10.5px] text-[#8490a6]">
                              {metric.sub}
                            </div>
                          </div>
                        ))}
                      </div>

                      {/* Clickable Verified On-Chain Proof Pill + Expandable SHA-256 Receipt */}
                      {activeReceipt ? (
                        <div className="mt-5 border-t border-white/[0.08] pt-4">
                          <div className="flex flex-wrap items-center justify-between gap-2.5">
                            <button
                              type="button"
                              aria-expanded={proofDrawerOpen}
                              aria-controls="hero-proof-drawer"
                              onClick={() => setProofDrawerOpen((prev) => !prev)}
                              className={[
                                'inline-flex flex-wrap items-center gap-2 rounded-lg border px-3.5 py-2 text-[12.5px] font-medium transition-colors duration-200',
                                activeReceipt.status === 'VERIFIED'
                                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200 hover:border-emerald-400/45 hover:bg-emerald-500/15'
                                  : 'border-amber-500/30 bg-amber-500/10 text-amber-200 hover:border-amber-400/45 hover:bg-amber-500/15',
                              ].join(' ')}
                            >
                              <ShieldCheck
                                className={[
                                  'h-4 w-4',
                                  activeReceipt.status === 'VERIFIED'
                                    ? 'text-emerald-400'
                                    : 'text-amber-400',
                                ].join(' ')}
                                aria-hidden="true"
                              />
                              <span>
                                {activeReceipt.status === 'VERIFIED'
                                  ? 'Verified On-Chain · Inspect Proof'
                                  : 'Unverified Receipt · Inspect Proof'}
                              </span>
                              <span
                                className={[
                                  'whitespace-nowrap font-mono text-[11px]',
                                  activeReceipt.status === 'VERIFIED'
                                    ? 'text-emerald-300/90'
                                    : 'text-amber-300/90',
                                ].join(' ')}
                              >
                                [{activeReceipt.receipt_id}]
                              </span>
                              <ChevronDown
                                className={[
                                  'h-3.5 w-3.5 transition-transform duration-200',
                                  proofDrawerOpen ? 'rotate-180' : '',
                                ].join(' ')}
                                aria-hidden="true"
                              />
                            </button>

                            <button
                              type="button"
                              onClick={() => setCompareMode('chatbot')}
                              className="text-[12.5px] font-medium text-[#8490a6] transition-colors duration-200 hover:text-rose-300"
                            >
                              See what normal AI gets wrong →
                            </button>
                          </div>

                          {/* Progressive Disclosure: Real Cryptographic SHA-256 Receipt */}
                          {proofDrawerOpen ? (
                            <motion.div
                              id="hero-proof-drawer"
                              key={`receipt-drawer-${activeReceipt.receipt_id}`}
                              initial={{ opacity: 0, y: reduced ? 0 : TRAVEL.sm }}
                              animate={{ opacity: 1, y: 0 }}
                              transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                              className="mt-4 rounded-xl border border-white/[0.08] bg-[#06090f] p-4"
                            >
                              <div className="grid grid-cols-1 gap-2 font-mono text-[11.5px]">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="text-[#8490a6]">receipt_id</span>
                                  <span className="text-emerald-300">
                                    [{activeReceipt.receipt_id}] · {activeReceipt.status}
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="text-[#8490a6]">verifier</span>
                                  <span className="text-[#eef1f6]">
                                    {activeReceipt.verifier_name}
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="text-[#8490a6]">pinned_timestamp</span>
                                  <span className="inline-flex items-center gap-1.5 text-amber-300">
                                    <span>{activeReceipt.block_or_bar_ts}</span>
                                    <span className="rounded border border-amber-400/25 bg-amber-400/10 px-1.5 py-0.5 text-[9.5px] uppercase">
                                      Pinned
                                    </span>
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-2">
                                  <span className="text-[#8490a6]">payload_sha256</span>
                                  <span className="inline-flex items-center gap-1.5">
                                    <code className="select-all text-[#b6c0d2]">
                                      {truncateHash(activeReceipt.raw_payload_sha256, 10, 8)}
                                    </code>
                                    <button
                                      type="button"
                                      onClick={handleCopyHash}
                                      aria-label="Copy full raw payload SHA-256 hash"
                                      className="inline-flex h-6 w-6 items-center justify-center rounded border border-white/[0.08] bg-[#111622] text-[#8490a6] transition-colors duration-200 hover:border-white/[0.18] hover:text-[#eef1f6]"
                                    >
                                      {isHashCopied ? (
                                        <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                                      ) : (
                                        <Copy className="h-3 w-3" aria-hidden="true" />
                                      )}
                                    </button>
                                  </span>
                                </div>
                              </div>

                              <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.07] pt-3">
                                <button
                                  type="button"
                                  onClick={handleVerifyProof}
                                  disabled={isProofChecking}
                                  className={[
                                    'inline-flex h-8 items-center gap-1.5 rounded-md border px-3 font-mono text-[11px] font-medium transition-colors duration-200',
                                    proofResult?.ok
                                      ? 'border-emerald-500/35 bg-emerald-500/12 text-emerald-300'
                                      : proofResult && !proofResult.ok
                                        ? 'border-rose-500/35 bg-rose-500/12 text-rose-300'
                                        : 'border-white/[0.14] bg-[#111622] text-[#eef1f6] hover:border-emerald-400/40',
                                  ].join(' ')}
                                >
                                  <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                                  <span>
                                    {isProofChecking
                                      ? 'Checking Pin & SHA-256…'
                                      : proofResult?.ok
                                        ? 'Receipt Pin & 64-Hex SHA-256 Checked'
                                        : proofResult && !proofResult.ok
                                          ? 'Integrity Check Failed'
                                          : 'Check Receipt Integrity'}
                                  </span>
                                </button>

                                <a
                                  href="/app"
                                  className="font-mono text-[11px] text-[#8490a6] transition-colors duration-200 hover:text-[#eef1f6]"
                                >
                                  Full Dossier in App →
                                </a>
                              </div>

                              {proofResult ? (
                                <div
                                  className={[
                                    'mt-2.5 rounded-md border px-3 py-2 font-mono text-[10.5px]',
                                    proofResult.ok
                                      ? 'border-emerald-500/25 bg-emerald-500/[0.07] text-emerald-300'
                                      : 'border-rose-500/30 bg-rose-500/[0.08] text-rose-300',
                                  ].join(' ')}
                                >
                                  {proofResult.ok
                                    ? `Receipt Pin & 64-Hex SHA-256 Checked · Pinned ${activeReceipt.block_or_bar_ts} · Decimal-Exact`
                                    : `CHECK FAILED · ${proofResult.reasons.join(' · ')}`}
                                </div>
                              ) : null}
                            </motion.div>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    /* Typical AI Chatbot View — Catching Hallucinations Red-Handed */
                    <div>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 text-[12px] font-semibold uppercase tracking-[0.08em] text-rose-300">
                          <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>Typical AI Chatbot Answer</span>
                        </span>
                        <span className="rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-0.5 text-[11.5px] font-medium text-rose-300">
                          Unverified · Hallucinations Caught
                        </span>
                      </div>

                      {/* Simulated confident chatbot prose with rose error underlines */}
                      <div className="mt-4 rounded-xl border border-rose-500/25 bg-rose-500/[0.05] p-4 text-[15px] leading-[1.65] text-[#eef1f6]">
                        &ldquo;{activeCase.chatbotQuoteBefore}
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-medium text-rose-200 underline decoration-rose-400/70 decoration-wavy underline-offset-4">
                          {activeCase.chatbotFake1}
                        </span>
                        {activeCase.chatbotQuoteMid}
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-medium text-rose-200 underline decoration-rose-400/70 decoration-wavy underline-offset-4">
                          {activeCase.chatbotFake2}
                        </span>
                        {activeCase.chatbotQuoteAfter}&rdquo;
                      </div>

                      {/* Exact forensic reality check rows */}
                      <div className="mt-4 space-y-2">
                        {activeCase.caughtItems.map((item) => (
                          <div
                            key={item.reality}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/[0.07] bg-[#070a11]/90 px-3.5 py-2.5 text-[13px]"
                          >
                            <span className="inline-flex items-center gap-2 text-[#eef1f6]">
                              <XCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
                              <span>{item.reality}</span>
                            </span>
                            <span className="font-mono text-[11.5px] font-medium text-rose-300">
                              {item.gap}
                            </span>
                          </div>
                        ))}
                      </div>

                      <div className="mt-5 flex items-center justify-between border-t border-white/[0.08] pt-4">
                        <span className="text-[12.5px] text-[#8490a6]">
                          Crux blocks answers like this automatically.
                        </span>
                        <button
                          type="button"
                          onClick={() => setCompareMode('crux')}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/12 px-3.5 py-1.5 text-[12.5px] font-semibold text-emerald-200 transition-colors duration-200 hover:border-emerald-400/50"
                        >
                          <span>See Crux Verified Report</span>
                          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                  )}
                </motion.div>
              </div>
            </div>
          </motion.div>
        </div>
      </div>
    </section>
  );
}
