import { useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion';
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Database,
  Search,
  ShieldAlert,
  ShieldCheck,
  X,
} from 'lucide-react';
import {
  TRANSITION_ENTER,
  TRANSITION_EXIT,
  TRANSITION_MICRO,
  TRAVEL,
} from '../motion/tokens';
import { PrecisionCard, Reveal, SectionHeader } from '../motion/primitives';
import {
  formatCategoryLabel,
  formatCompactUsd,
  useShowcaseData,
  type LabSectionProps,
  type ShowcasePayload,
  type ShowcaseProtocol,
} from '../data/showcaseData';

const INITIAL_VISIBLE_COUNT = 12;

function formatHumanSlippage(raw: string | null): {
  primary: string;
  secondary?: string;
  tone: 'ok' | 'warn' | 'crit' | 'muted';
} {
  if (!raw) return { primary: '—', tone: 'muted' };
  if (raw === 'BOOK_EXHAUSTED') {
    return { primary: 'Book Exhausted', secondary: 'Thin liquidity', tone: 'crit' };
  }
  const bps = Number(raw);
  if (!Number.isFinite(bps)) return { primary: raw, tone: 'muted' };
  const pct = bps / 100;
  const tone = bps >= 300 ? 'crit' : bps >= 100 ? 'warn' : 'ok';
  return {
    primary: `${pct.toFixed(2)}%`,
    secondary: `${bps.toFixed(0)} bps`,
    tone,
  };
}

function formatAdminControl(proto: ShowcaseProtocol): {
  label: string;
  tone: 'ok' | 'warn' | 'muted';
} {
  if (proto.highlights.mint_authority_active === 'true') {
    return { label: 'Active Mint Key', tone: 'warn' };
  }
  if (proto.highlights.mint_authority_active === 'false') {
    return { label: 'Mint Revoked', tone: 'ok' };
  }
  if (proto.highlights.is_upgradeable_proxy === 'true') {
    return { label: 'Upgradeable Contract', tone: 'warn' };
  }
  if (proto.highlights.is_upgradeable_proxy === 'false') {
    return { label: 'Immutable Contract', tone: 'ok' };
  }
  return { label: 'Checked On-Chain', tone: 'muted' };
}

function formatPrice(raw: string | null): string {
  if (!raw) return '—';
  const num = Number(raw);
  if (!Number.isFinite(num)) return raw;
  if (num >= 100) return `$${num.toFixed(2)}`;
  if (num >= 1) return `$${num.toFixed(3)}`;
  return `$${num.toFixed(4)}`;
}

function VaultUniverseExplorerContent({
  data,
  isLive,
}: {
  data: ShowcasePayload;
  isLive: boolean;
}) {
  const reduced = useReducedMotion();
  const [selectedChain, setSelectedChain] = useState<string>('ALL');
  const [selectedCategory, setSelectedCategory] = useState<string>('ALL');
  const [query, setQuery] = useState<string>('');
  const [showAll, setShowAll] = useState<boolean>(false);
  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);
  const [copiedAddress, setCopiedAddress] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);

  const protocols = data.protocols ?? [];

  const chainPills = useMemo(() => {
    const preferredOrder = [
      'Ethereum',
      'Arbitrum',
      'Optimism',
      'Base',
      'Solana',
      'Hyperliquid',
    ];
    const items = [...(data.chains ?? [])].sort((a, b) => {
      const ia = preferredOrder.indexOf(a.label);
      const ib = preferredOrder.indexOf(b.label);
      if (ia === -1 && ib === -1) return b.count - a.count;
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    });
    return [{ chain_id: 'ALL', label: 'All', count: protocols.length }, ...items];
  }, [data.chains, protocols.length]);

  const categories = useMemo(() => {
    return [...(data.categories ?? [])].sort((a, b) =>
      formatCategoryLabel(a.category).localeCompare(formatCategoryLabel(b.category)),
    );
  }, [data.categories]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return protocols.filter((p) => {
      if (selectedChain !== 'ALL' && p.chain_id !== selectedChain) return false;
      if (selectedCategory !== 'ALL' && p.category !== selectedCategory) return false;
      if (!q) return true;
      return (
        p.name.toLowerCase().includes(q) ||
        p.slug.toLowerCase().includes(q) ||
        p.category.toLowerCase().includes(q) ||
        formatCategoryLabel(p.category).toLowerCase().includes(q) ||
        p.chain_label.toLowerCase().includes(q) ||
        p.token_address.toLowerCase().includes(q)
      );
    });
  }, [protocols, selectedChain, selectedCategory, query]);

  const isFiltered =
    selectedChain !== 'ALL' || selectedCategory !== 'ALL' || query.trim() !== '';

  const visibleProtocols =
    isFiltered || showAll ? filtered : filtered.slice(0, INITIAL_VISIBLE_COUNT);

  const selectedProtocol = useMemo<ShowcaseProtocol | null>(() => {
    if (!selectedSlug) return null;
    return protocols.find((p) => p.slug === selectedSlug) ?? null;
  }, [protocols, selectedSlug]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!selectedSlug) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSelectedSlug(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);

    const rafId = window.requestAnimationFrame(() => {
      const node = drawerRef.current;
      if (!node) return;
      node.scrollIntoView({
        behavior: reduced ? 'auto' : 'smooth',
        block: 'nearest',
      });
      node.focus({ preventScroll: true });
    });

    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.cancelAnimationFrame(rafId);
    };
  }, [selectedSlug, reduced]);

  const handleCopyAddress = async (addr: string) => {
    try {
      await navigator.clipboard.writeText(addr);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      setCopiedAddress(addr);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedAddress((current) => (current === addr ? null : current));
        copyTimerRef.current = null;
      }, 1600);
    } catch {
      // Clipboard API may be unavailable
    }
  };

  const handleResetFilters = () => {
    setSelectedChain('ALL');
    setSelectedCategory('ALL');
    setQuery('');
  };

  return (
    <section
      id="vault"
      className="section-divider py-24 lg:py-32"
      aria-label="50 Live-Monitored Tokens"
    >
      <div className="max-w-7xl mx-auto px-5 sm:px-6 lg:px-8">
        <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-6">
          <SectionHeader
            eyebrow={`${data.telemetry.protocol_count} Live Protocols`}
            title={`${data.telemetry.protocol_count} major protocols,`}
            accent="continuously fact-checked."
            description="Explore Ethereum, Solana, Arbitrum, Base, Optimism, and Hyperliquid tokens monitored inside your local vault."
          />

          <Reveal y={TRAVEL.sm} className="flex flex-wrap items-center gap-2.5 shrink-0">
            <span
              className={[
                'inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-[12px] font-medium',
                isLive
                  ? 'bg-[#10b981]/10 text-[#34d399] border-[#10b981]/30'
                  : 'bg-[#38bdf8]/10 text-[#38bdf8] border-[#38bdf8]/30',
              ].join(' ')}
            >
              <span
                className={[
                  'h-1.5 w-1.5 rounded-full',
                  isLive ? 'bg-[#10b981]' : 'bg-[#38bdf8]',
                ].join(' ')}
              />
              <span>{isLive ? 'Live Vault Data' : 'Verified Snapshot'}</span>
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-white/[0.08] bg-[#0b0f18] px-3.5 py-1.5 text-[12px] text-[#b6c0d2]">
              <Database className="w-3.5 h-3.5 text-[#8490a6]" aria-hidden="true" />
              <span>{data.telemetry.verified_receipt_count} verified checks</span>
            </span>
          </Reveal>
        </div>

        {/* Clean Filter & Search Bar */}
        <Reveal y={TRAVEL.md} className="mt-10">
          <div className="stage-surface rounded-2xl p-4 sm:p-5">
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
              <div
                className="flex flex-wrap items-center gap-1.5"
                role="tablist"
                aria-label="Filter monitored tokens by blockchain"
              >
                {chainPills.map((ch) => {
                  const active = selectedChain === ch.chain_id;
                  return (
                    <button
                      key={ch.chain_id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => setSelectedChain(ch.chain_id)}
                      className={[
                        'relative rounded-lg px-3 py-1.5 text-[13px] font-medium transition-colors duration-200 cursor-pointer',
                        active
                          ? 'text-[#eef1f6]'
                          : 'text-[#8490a6] hover:text-[#b6c0d2]',
                      ].join(' ')}
                    >
                      {active && (
                        <motion.span
                          layoutId="vault-chain-pill"
                          transition={reduced ? { duration: 0 } : TRANSITION_MICRO}
                          className="absolute inset-0 rounded-lg bg-white/[0.08] border border-white/22 shadow-[inset_0_1px_0_0_rgba(255,255,255,0.10)]"
                        />
                      )}
                      <span className="relative z-10 inline-flex items-center gap-1.5">
                        <span>{ch.label}</span>
                        <span className="font-mono text-[11px] text-[#8490a6]">{ch.count}</span>
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5">
                <label className="sr-only" htmlFor="vault-category-filter">
                  Filter by category
                </label>
                <select
                  id="vault-category-filter"
                  value={selectedCategory}
                  onChange={(e) => setSelectedCategory(e.target.value)}
                  className="rounded-lg bg-[#070a11] border border-white/[0.10] px-3 py-2 text-[13px] text-[#eef1f6] focus:border-[#38bdf8]/60 cursor-pointer"
                >
                  <option value="ALL">All Categories ({categories.length})</option>
                  {categories.map((cat) => (
                    <option key={cat.category} value={cat.category}>
                      {formatCategoryLabel(cat.category)} ({cat.count})
                    </option>
                  ))}
                </select>

                <div className="relative flex-1 sm:w-64">
                  <Search
                    className="w-3.5 h-3.5 text-[#8490a6] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
                    aria-hidden="true"
                  />
                  <label className="sr-only" htmlFor="vault-protocol-search">
                    Search monitored protocols
                  </label>
                  <input
                    id="vault-protocol-search"
                    type="search"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Search Aave, Solana, lending…"
                    className="w-full rounded-lg bg-[#070a11] border border-white/[0.10] pl-8 pr-8 py-2 text-[13px] text-[#eef1f6] placeholder:text-[#8490a6] focus:border-[#38bdf8]/60"
                  />
                  {query && (
                    <button
                      type="button"
                      onClick={() => setQuery('')}
                      aria-label="Clear search query"
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[#8490a6] hover:text-[#eef1f6] cursor-pointer"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            </div>

            <div className="mt-3.5 pt-3 border-t border-white/[0.06] flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#8490a6]">
              <span>
                Showing <span className="text-[#eef1f6] font-medium">{visibleProtocols.length}</span>{' '}
                of <span className="text-[#eef1f6] font-medium">{filtered.length}</span> tokens
              </span>
              <div className="flex items-center gap-3">
                {isFiltered && (
                  <button
                    type="button"
                    onClick={handleResetFilters}
                    className="text-[#38bdf8] hover:text-[#eef1f6] transition-colors duration-200 cursor-pointer"
                  >
                    Reset filters
                  </button>
                )}
                <span>Click any token to inspect its live blockchain summary</span>
              </div>
            </div>
          </div>
        </Reveal>

        {/* Friendly Inline Forensic Inspection Drawer */}
        <AnimatePresence>
          {selectedProtocol && (() => {
            const slip = formatHumanSlippage(selectedProtocol.highlights.sell_impact_250k_bps);
            const admin = formatAdminControl(selectedProtocol);
            return (
              <motion.div
                ref={drawerRef}
                key="vault-protocol-drawer"
                tabIndex={-1}
                initial={{ opacity: 0, y: reduced ? 0 : -TRAVEL.sm }}
                animate={{ opacity: 1, y: 0 }}
                exit={{
                  opacity: 0,
                  y: reduced ? 0 : -TRAVEL.sm,
                  transition: reduced ? { duration: 0 } : TRANSITION_EXIT,
                }}
                transition={reduced ? { duration: 0 } : TRANSITION_ENTER}
                className="mt-6 scroll-mt-20 focus:outline-none"
                role="region"
                aria-label={`Live token summary for ${selectedProtocol.name}`}
              >
                <div className="stage-surface rounded-2xl border-[#38bdf8]/35 p-5 sm:p-7">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-5 border-b border-white/[0.08]">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2.5">
                        <h3 className="text-[20px] font-semibold text-[#eef1f6]">
                          {selectedProtocol.name}
                        </h3>
                        <span className="rounded-full bg-white/[0.06] border border-white/[0.12] px-2.5 py-0.5 text-[11.5px] text-[#eef1f6]">
                          {selectedProtocol.chain_label}
                        </span>
                        <span className="rounded-full bg-white/[0.03] border border-white/[0.08] px-2.5 py-0.5 text-[11.5px] text-[#b6c0d2]">
                          {formatCategoryLabel(selectedProtocol.category)}
                        </span>
                      </div>
                      <p className="mt-1.5 text-[13px] text-[#8490a6]">
                        {selectedProtocol.verified_receipts} verified on-chain checks stored locally
                        {selectedProtocol.latest_observed_utc
                          ? ` · Updated ${selectedProtocol.latest_observed_utc.slice(0, 10)}`
                          : ''}
                      </p>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <a
                        href="/app"
                        className="btn-primary-luminous inline-flex items-center gap-1.5 rounded-lg px-4 py-2 text-[13px]"
                      >
                        <span>Inspect in App</span>
                        <ArrowUpRight className="w-3.5 h-3.5" aria-hidden="true" />
                      </a>
                      <button
                        type="button"
                        onClick={() => setSelectedSlug(null)}
                        aria-label="Close token summary"
                        className="rounded-lg border border-white/[0.12] p-2 text-[#8490a6] hover:text-[#eef1f6] hover:bg-white/[0.05] cursor-pointer"
                      >
                        <X className="w-4 h-4" />
                      </button>
                    </div>
                  </div>

                  {/* 5 Clear Human Metric Tiles */}
                  <div className="mt-5 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
                    <div className="rounded-xl bg-[#070a11] border border-white/[0.07] px-3.5 py-3">
                      <div className="text-[11.5px] text-[#8490a6]">Real TVL</div>
                      <div className="mt-1 font-mono text-[15px] font-semibold text-[#eef1f6]">
                        {formatCompactUsd(selectedProtocol.highlights.net_tvl_usd)}
                      </div>
                    </div>

                    <div className="rounded-xl bg-[#070a11] border border-white/[0.07] px-3.5 py-3">
                      <div className="text-[11.5px] text-[#8490a6]">30-Day Fees</div>
                      <div className="mt-1 font-mono text-[15px] font-semibold text-[#34d399]">
                        {formatCompactUsd(selectedProtocol.highlights.fees_30d_usd)}
                      </div>
                    </div>

                    <div className="rounded-xl bg-[#070a11] border border-white/[0.07] px-3.5 py-3">
                      <div className="text-[11.5px] text-[#8490a6]">Token Price</div>
                      <div className="mt-1 font-mono text-[15px] font-semibold text-[#eef1f6]">
                        {formatPrice(selectedProtocol.highlights.mid_price_usd)}
                      </div>
                    </div>

                    <div className="rounded-xl bg-[#070a11] border border-white/[0.07] px-3.5 py-3">
                      <div className="text-[11.5px] text-[#8490a6]">$250K Exit Slippage</div>
                      <div
                        className={[
                          'mt-1 font-mono text-[15px] font-semibold',
                          slip.tone === 'crit'
                            ? 'text-[#fb7185]'
                            : slip.tone === 'warn'
                              ? 'text-[#fbbf24]'
                              : slip.tone === 'ok'
                                ? 'text-[#34d399]'
                                : 'text-[#8490a6]',
                        ].join(' ')}
                      >
                        {slip.primary}
                      </div>
                      {slip.secondary && (
                        <div className="font-mono text-[10.5px] text-[#8490a6]">
                          {slip.secondary}
                        </div>
                      )}
                    </div>

                    <div className="rounded-xl bg-[#070a11] border border-white/[0.07] px-3.5 py-3 col-span-2 sm:col-span-1">
                      <div className="text-[11.5px] text-[#8490a6]">Admin Control</div>
                      <div
                        className={[
                          'mt-1 text-[13.5px] font-semibold',
                          admin.tone === 'warn'
                            ? 'text-[#fbbf24]'
                            : admin.tone === 'ok'
                              ? 'text-[#34d399]'
                              : 'text-[#b6c0d2]',
                        ].join(' ')}
                      >
                        {admin.label}
                      </div>
                    </div>
                  </div>

                  {/* Quiet Monospace Provenance Footer */}
                  <div className="mt-5 pt-4 border-t border-white/[0.07] flex flex-col sm:flex-row sm:items-center justify-between gap-3 font-mono text-[11.5px] text-[#8490a6]">
                    <div className="flex flex-wrap items-center gap-2 min-w-0">
                      <span className="text-[#8490a6]">Contract:</span>
                      <span className="text-[#b6c0d2] break-all">
                        {selectedProtocol.token_address}
                      </span>
                      <button
                        type="button"
                        onClick={() => void handleCopyAddress(selectedProtocol.token_address)}
                        className="inline-flex items-center gap-1 rounded border border-white/[0.10] bg-[#070a11] px-2 py-0.5 text-[11px] text-[#b6c0d2] hover:text-[#eef1f6] cursor-pointer"
                      >
                        {copiedAddress === selectedProtocol.token_address ? (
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

                    {selectedProtocol.latest_receipt_id && (
                      <span className="shrink-0">
                        Latest proof:{' '}
                        <span className="text-[#38bdf8]">
                          [{selectedProtocol.latest_receipt_id}]
                        </span>
                      </span>
                    )}
                  </div>
                </div>
              </motion.div>
            );
          })()}
        </AnimatePresence>

        {/* Decluttered Scannable Token Cards */}
        {visibleProtocols.length === 0 ? (
          <PrecisionCard className="mt-6 p-10 text-center">
            <p className="text-[14px] text-[#b6c0d2]">
              No monitored tokens match your filter criteria.
            </p>
            <button
              type="button"
              onClick={handleResetFilters}
              className="mt-3 rounded-lg border border-white/[0.14] bg-[#111622] px-4 py-2 text-[12.5px] font-medium text-[#eef1f6] hover:border-white/30 cursor-pointer"
            >
              Reset all filters
            </button>
          </PrecisionCard>
        ) : (
          <div className="mt-6 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {visibleProtocols.map((proto) => {
              const isSelected = selectedSlug === proto.slug;
              const hasAdminFlag =
                proto.highlights.is_upgradeable_proxy === 'true' ||
                proto.highlights.mint_authority_active === 'true';

              const primaryMetricLabel = proto.highlights.fees_30d_usd
                ? '30d Fees'
                : proto.highlights.net_tvl_usd
                  ? 'Real TVL'
                  : 'Price';
              const primaryMetricValue = proto.highlights.fees_30d_usd
                ? formatCompactUsd(proto.highlights.fees_30d_usd)
                : proto.highlights.net_tvl_usd
                  ? formatCompactUsd(proto.highlights.net_tvl_usd)
                  : formatPrice(proto.highlights.mid_price_usd);

              return (
                <button
                  key={proto.slug}
                  type="button"
                  onClick={() =>
                    setSelectedSlug((prev) => (prev === proto.slug ? null : proto.slug))
                  }
                  aria-expanded={isSelected}
                  className="text-left block w-full min-w-0 cursor-pointer focus:outline-none group"
                >
                  <PrecisionCard
                    active={isSelected}
                    interactive
                    className="p-5 h-full flex flex-col justify-between"
                  >
                    <div>
                      <div className="flex items-start justify-between gap-2.5">
                        <h3 className="text-[15.5px] font-semibold text-[#eef1f6] truncate group-hover:text-white">
                          {proto.name}
                        </h3>
                        <span className="shrink-0 rounded-full bg-white/[0.05] border border-white/[0.09] px-2.5 py-0.5 text-[11px] text-[#b6c0d2]">
                          {proto.chain_label}
                        </span>
                      </div>

                      <div className="mt-2.5">
                        <span className="inline-block rounded-md bg-white/[0.03] border border-white/[0.07] px-2 py-0.5 text-[11.5px] text-[#8490a6]">
                          {formatCategoryLabel(proto.category)}
                        </span>
                      </div>
                    </div>

                    <div className="mt-5 pt-3.5 border-t border-white/[0.06] flex items-center justify-between gap-2">
                      <div className="inline-flex items-center gap-1.5 text-[12px] text-[#b6c0d2]">
                        {hasAdminFlag ? (
                          <ShieldAlert
                            className="w-3.5 h-3.5 text-[#fbbf24] shrink-0"
                            aria-hidden="true"
                          />
                        ) : (
                          <ShieldCheck
                            className="w-3.5 h-3.5 text-[#34d399] shrink-0"
                            aria-hidden="true"
                          />
                        )}
                        <span>{proto.verified_receipts} verified checks</span>
                      </div>

                      <div className="text-right">
                        <span className="text-[11px] text-[#8490a6] mr-1.5">
                          {primaryMetricLabel}
                        </span>
                        <span className="font-mono text-[13px] font-semibold text-[#eef1f6]">
                          {primaryMetricValue}
                        </span>
                      </div>
                    </div>
                  </PrecisionCard>
                </button>
              );
            })}
          </div>
        )}

        {/* Show All / Collapse Toggle + Direct App Link */}
        <div className="mt-7 flex flex-wrap items-center justify-between gap-4">
          {!isFiltered && filtered.length > INITIAL_VISIBLE_COUNT ? (
            <button
              type="button"
              onClick={() => setShowAll((prev) => !prev)}
              className="inline-flex items-center gap-2 rounded-lg border border-white/[0.14] bg-[#0b0f18] px-4 py-2.5 text-[13px] font-medium text-[#eef1f6] hover:border-white/28 hover:bg-[#111622] transition-colors duration-200 cursor-pointer"
            >
              {showAll ? (
                <>
                  <ChevronUp className="w-4 h-4 text-[#8490a6]" aria-hidden="true" />
                  <span>Show Fewer Tokens</span>
                </>
              ) : (
                <>
                  <ChevronDown className="w-4 h-4 text-[#38bdf8]" aria-hidden="true" />
                  <span>Show All {filtered.length} Monitored Tokens</span>
                </>
              )}
            </button>
          ) : (
            <span />
          )}

          <a
            href="/app"
            className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[#38bdf8] hover:text-[#eef1f6] transition-colors duration-200"
          >
            <span>Inspect All {data.telemetry.protocol_count} Tokens in Crux App</span>
            <ArrowUpRight className="w-4 h-4" aria-hidden="true" />
          </a>
        </div>
      </div>
    </section>
  );
}

function VaultUniverseExplorerStandalone() {
  const { data, isLive } = useShowcaseData();
  return <VaultUniverseExplorerContent data={data} isLive={isLive} />;
}

export function VaultUniverseExplorer({ data, isLive }: LabSectionProps) {
  if (data) {
    return <VaultUniverseExplorerContent data={data} isLive={Boolean(isLive)} />;
  }
  return <VaultUniverseExplorerStandalone />;
}
