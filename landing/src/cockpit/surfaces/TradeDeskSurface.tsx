import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ExternalLink,
  Filter,
  Plus,
  Search,
  ShieldAlert,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import {
  apiFetch,
  fmtPrice,
  fmtScore,
  fmtSignedPct,
  fmtSignedUsd,
  fmtUsd,
  isSafeHttpsUrl,
  isShortDir,
  isWatchDir,
  parseFiniteNum,
  pnlTextColor,
  timeAgo,
} from '../api';
import { CitationText } from '../components/CitationText';
import { MiniSparkline, TradingViewChart, type OverlayState } from '../components/TradingViewChart';
import type {
  ChartInterval,
  ChartPayload,
  JournalSummary,
  JournalTrade,
  OpportunitiesResponse,
  OpportunitySetup,
} from '../types';

export function TradeDeskSurface({
  opps,
  journalSummary,
  openTrades,
  liveMarks,
  onOpenAlphaHud,
  onInspectReceipt,
  onInspectProtocol,
  onTradeLogged,
}: {
  opps: OpportunitiesResponse | null;
  journalSummary: JournalSummary | null;
  openTrades: JournalTrade[];
  liveMarks: Record<string, string>;
  onOpenAlphaHud: () => void;
  onInspectReceipt: (receiptId: string) => void;
  onInspectProtocol: (slug: string) => void;
  onTradeLogged: () => Promise<void>;
}) {
  const [search, setSearch] = useState('');
  const [engineFilter, setEngineFilter] = useState('all');
  const [horizonFilter, setHorizonFilter] = useState('all');
  const [selectedSetupId, setSelectedSetupId] = useState<string | null>(null);
  const [interval, setInterval] = useState<ChartInterval>('1h');
  const [overlays, setOverlays] = useState<OverlayState>({ ema20: false, ema50: false, vwap: false });
  const [spotlightChartsByKey, setSpotlightChartsByKey] = useState<Record<string, ChartPayload>>({});
  const [miniChartsBySymbol, setMiniChartsBySymbol] = useState<Record<string, ChartPayload>>({});
  const fetchedMiniRef = useRef<Set<string>>(new Set());
  const [takeSetupId, setTakeSetupId] = useState<string | null>(null);
  const [takeDir, setTakeDir] = useState<'LONG' | 'SHORT'>('LONG');
  const [takeSize, setTakeSize] = useState('1000');
  const [takeSaving, setTakeSaving] = useState(false);
  const [takeError, setTakeError] = useState<string | null>(null);

  const filteredSetups = useMemo(() => {
    const base = opps?.setups ?? [];
    const q = search.trim().toLowerCase();
    return base.filter((s) => {
      if (engineFilter !== 'all' && s.primary_engine !== engineFilter) return false;
      if (horizonFilter !== 'all' && s.horizon !== horizonFilter) return false;
      if (q && !s.asset_symbol.toLowerCase().includes(q) && !s.display_name.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [opps, search, engineFilter, horizonFilter]);

  const spotlight: OpportunitySetup | null = useMemo(() => {
    if (!filteredSetups.length) return null;
    if (selectedSetupId) {
      const found = filteredSetups.find((s) => s.setup_id === selectedSetupId);
      if (found) return found;
    }
    return filteredSetups[0];
  }, [filteredSetups, selectedSetupId]);

  const bentoSetups = useMemo(() => {
    if (!spotlight) return [];
    return filteredSetups.filter((s) => s.setup_id !== spotlight.setup_id).slice(0, 4);
  }, [filteredSetups, spotlight]);

  const extraSetups = useMemo(() => {
    if (!spotlight) return [];
    return filteredSetups.filter((s) => s.setup_id !== spotlight.setup_id).slice(4, 24);
  }, [filteredSetups, spotlight]);

  const spotlightChartKey = spotlight
    ? `${spotlight.setup_id}:${spotlight.asset_symbol}:${interval}:${spotlight.reference_price_usd ?? ''}:${spotlight.direction}:${spotlight.invalidation?.condition ?? ''}`
    : null;

  // Fetch setup-specific Spotlight TradingView chart (isolated cache key prevents cross-setup/Bento stop-loss collision)
  useEffect(() => {
    if (!spotlight || !spotlightChartKey) return;
    const controller = new AbortController();
    const qs = new URLSearchParams({
      interval,
      ...(spotlight.reference_price_usd ? { ref_price: spotlight.reference_price_usd } : {}),
      direction: spotlight.direction,
      invalidation_text: spotlight.invalidation?.condition ?? '',
    });
    apiFetch<ChartPayload>(`/api/charts/${encodeURIComponent(spotlight.asset_symbol)}?${qs.toString()}`, {
      signal: controller.signal,
    })
      .then((payload) => {
        if (!controller.signal.aborted) {
          setSpotlightChartsByKey((prev) => ({ ...prev, [spotlightChartKey]: payload }));
        }
      })
      .catch(() => {
        // leave previous chart or empty placeholder
      });
    return () => {
      controller.abort();
    };
  }, [
    spotlightChartKey,
    spotlight?.asset_symbol,
    spotlight?.reference_price_usd,
    spotlight?.direction,
    spotlight?.invalidation?.condition,
    interval,
  ]);

  // Fetch generic 1h mini sparkline charts for the 4 Bento cards in a separate cache
  useEffect(() => {
    if (!bentoSetups.length) return;
    const controller = new AbortController();
    bentoSetups.forEach((s) => {
      const sym = s.asset_symbol;
      if (fetchedMiniRef.current.has(sym)) return;
      fetchedMiniRef.current.add(sym);
      apiFetch<ChartPayload>(`/api/charts/${encodeURIComponent(sym)}?interval=1h`, {
        signal: controller.signal,
      })
        .then((payload) => {
          if (!controller.signal.aborted) {
            setMiniChartsBySymbol((prev) => ({ ...prev, [sym]: payload }));
          }
        })
        .catch(() => {
          fetchedMiniRef.current.delete(sym);
        });
    });
    return () => {
      controller.abort();
    };
  }, [bentoSetups]);

  const spotlightChart = spotlightChartKey ? spotlightChartsByKey[spotlightChartKey] ?? null : null;
  const openSetupIds = useMemo(() => new Set(openTrades.map((t) => t.setup_id).filter(Boolean)), [openTrades]);
  const isSpotlightInJournal = Boolean(spotlight && openSetupIds.has(spotlight.setup_id));
  const spotlightTp1 = spotlight?.tp1_price_usd ?? spotlight?.metrics?.tp1_price_usd ?? null;

  const totalNet =
    journalSummary?.total_pnl_usd ??
    journalSummary?.total_combined_pnl_usd ??
    journalSummary?.total_unrealized_pnl_usd ??
    null;

  const handleLogTrade = async () => {
    if (!spotlight || takeSetupId !== spotlight.setup_id) return;
    const parsedSize = parseFiniteNum(takeSize);
    if (parsedSize === null || parsedSize < 10) {
      setTakeError('Position size must be at least $10 USD.');
      return;
    }
    const submitDirection = isWatchDir(spotlight.direction) ? takeDir : spotlight.direction;
    setTakeSaving(true);
    setTakeError(null);
    try {
      await apiFetch('/api/journal', {
        method: 'POST',
        body: JSON.stringify({
          setup_id: spotlight.setup_id,
          asset_symbol: spotlight.asset_symbol,
          display_name: spotlight.display_name,
          protocol_slug: spotlight.protocol_slug,
          direction: submitDirection,
          entry_price_usd: spotlight.reference_price_usd,
          invalidation_price_usd: spotlight.invalidation_price_usd ?? spotlightChart?.invalidation_price_usd ?? null,
          tp1_price_usd: spotlightTp1,
          target_price_usd: spotlight.target_price_usd ?? null,
          size_usd: takeSize.trim(),
          trade_mode: 'manual',
          notes: `Logged from Crux v3 Trade Desk (Score ${spotlight.score})`,
        }),
      });
      setTakeSetupId(null);
      await onTradeLogged();
    } catch (err) {
      setTakeError(err instanceof Error ? err.message : 'Failed to log trade');
    } finally {
      setTakeSaving(false);
    }
  };

  const renderForensicClearance = (setup: OpportunitySetup) => {
    if (setup.traps_detected.length > 0) {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-rose-400/30 bg-rose-500/10 px-2 py-0.5 font-mono text-[10.5px] text-rose-300">
          <ShieldAlert className="h-3 w-3" aria-hidden="true" />
          <span>{setup.traps_detected.length} Trap Flag{setup.traps_detected.length > 1 ? 's' : ''}</span>
        </span>
      );
    }
    if (setup.linkage_status === 'REGISTRY_VERIFIED' || setup.linkage_status === 'DYNAMIC_LINKED') {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 font-mono text-[10.5px] text-emerald-300">
          <ShieldCheck className="h-3 w-3" aria-hidden="true" />
          <span>Forensic Clear</span>
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 font-mono text-[10.5px] text-amber-300">
        <AlertTriangle className="h-3 w-3" aria-hidden="true" />
        <span>Perp-Only Unlinked</span>
      </span>
    );
  };

  return (
    <section data-testid="surface-trade-desk" className="space-y-5">
      {/* 4-KPI Precision Ribbon */}
      <div id="opp-kpis" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="kpi-card surface-obsidian rounded-xl p-3.5 sm:p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-[0.09em] text-[#8490a6]">Actionable Setups (70+)</p>
          <div className="mt-1.5 flex items-baseline justify-between">
            <span className="font-mono text-[22px] font-semibold tabular-nums text-[#eef1f6]">
              {opps?.actionable_count ?? 0}
            </span>
            <span className="font-mono text-[11px] text-[#8490a6]">{opps?.total_setups ?? 0} tracked</span>
          </div>
        </div>

        <div className="kpi-card surface-obsidian rounded-xl p-3.5 sm:p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-[0.09em] text-[#8490a6]">Alert-Grade (80+)</p>
          <div className="mt-1.5 flex items-baseline justify-between">
            <span className="font-mono text-[22px] font-semibold tabular-nums text-emerald-400">
              {opps?.alert_grade_count ?? 0}
            </span>
            <span className="font-mono text-[11px] text-[#8490a6]">{opps?.locked_count ?? 0} ledger-locked</span>
          </div>
        </div>

        <button
          type="button"
          data-testid="kpi-journal-pnl"
          onClick={onOpenAlphaHud}
          className="kpi-card surface-obsidian group rounded-xl p-3.5 text-left transition-colors hover:border-emerald-400/35 sm:p-4"
        >
          <div className="flex items-center justify-between">
            <p className="font-mono text-[10.5px] uppercase tracking-[0.09em] text-[#8490a6]">Total Net PnL</p>
            <ArrowUpRight className="h-3.5 w-3.5 text-[#6b768c] transition-colors group-hover:text-emerald-400" aria-hidden="true" />
          </div>
          <div className="mt-1.5 flex items-baseline justify-between gap-2">
            <span
              id="kpi-journal-val"
              className={`font-mono text-[22px] font-semibold tabular-nums ${pnlTextColor(totalNet)}`}
            >
              {totalNet !== null ? fmtSignedUsd(totalNet) : '—'}
            </span>
            <span className="font-mono text-[11px] text-[#8490a6]">
              {journalSummary?.open_count ?? 0} open · {journalSummary?.closed_count ?? 0} closed
            </span>
          </div>
        </button>

        <div className="kpi-card surface-obsidian rounded-xl p-3.5 sm:p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-[0.09em] text-[#8490a6]">Telegram Alert Budget</p>
          <div className="mt-1.5 flex items-baseline justify-between">
            <span className="font-mono text-[22px] font-semibold tabular-nums text-sky-400">
              {opps?.daily_alerts_used ?? 0}/{opps?.daily_alerts_cap ?? 3}
            </span>
            <span className="font-mono text-[11px] text-[#8490a6]">Scan {timeAgo(opps?.last_scan_utc)}</span>
          </div>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative min-w-[200px] flex-1 sm:max-w-[280px]">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#6b768c]" aria-hidden="true" />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter ticker or protocol…"
            aria-label="Filter setups by ticker or protocol"
            className="w-full rounded-lg border border-white/[0.09] bg-[#0c1018] py-1.5 pl-8 pr-3 text-[12.5px] text-[#eef1f6] placeholder:text-[#6b768c]"
          />
        </div>
        <div className="flex items-center gap-1.5 text-[12px] text-[#8490a6]">
          <Filter className="h-3.5 w-3.5" aria-hidden="true" />
          <select
            aria-label="Filter by signal engine"
            value={engineFilter}
            onChange={(e) => setEngineFilter(e.target.value)}
            className="rounded-lg border border-white/[0.09] bg-[#0c1018] px-2.5 py-1.5 font-mono text-[12px] text-[#eef1f6]"
          >
            <option value="all">All Engines</option>
            <option value="hl_whales">HL Whales</option>
            <option value="fee_breakouts">Fee Breakouts</option>
            <option value="gov_catalysts">Gov Catalysts</option>
            <option value="cex_flows">CEX Flows</option>
          </select>
          <select
            aria-label="Filter by horizon"
            value={horizonFilter}
            onChange={(e) => setHorizonFilter(e.target.value)}
            className="rounded-lg border border-white/[0.09] bg-[#0c1018] px-2.5 py-1.5 font-mono text-[12px] text-[#eef1f6]"
          >
            <option value="all">All Horizons</option>
            <option value="3d">3d Squeeze</option>
            <option value="14d">14d Swing</option>
            <option value="30d">30d Catalyst</option>
          </select>
        </div>
      </div>

      {/* Main Spotlight + 2x2 Bento Grid */}
      {!spotlight ? (
        <div className="stage-surface rounded-xl p-10 text-center">
          <p className="font-mono text-xs uppercase tracking-widest text-[#8490a6]">No matching setups</p>
          <p className="mt-2 text-sm text-[#b6c0d2]">
            Run a live scan from the top bar or broaden your engine/horizon filter.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
          {/* Spotlight Card (7 cols on XL) */}
          <article
            data-testid="spotlight-card"
            data-setup-id={spotlight.setup_id}
            className="stage-surface rounded-xl p-4 sm:p-5 xl:col-span-7"
          >
            {/* Header Row */}
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-mono text-[11px] font-semibold ${
                      isWatchDir(spotlight.direction)
                        ? 'border border-amber-400/30 bg-amber-400/10 text-amber-300'
                        : isShortDir(spotlight.direction)
                          ? 'border border-rose-400/30 bg-rose-500/15 text-rose-300'
                          : 'border border-emerald-400/30 bg-emerald-500/15 text-emerald-300'
                    }`}
                  >
                    {isWatchDir(spotlight.direction) ? (
                      <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : isShortDir(spotlight.direction) ? (
                      <TrendingDown className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <TrendingUp className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                    <span>{spotlight.direction}</span>
                  </span>
                  <h2 className="text-[20px] font-bold tracking-tight text-[#eef1f6]">
                    {spotlight.asset_symbol}{' '}
                    <span className="font-normal text-[#8490a6]">{spotlight.display_name}</span>
                  </h2>
                  <span className="rounded border border-white/[0.10] bg-[#111622] px-2 py-0.5 font-mono text-[11px] text-[#b6c0d2]">
                    {spotlight.horizon}
                  </span>
                  {renderForensicClearance(spotlight)}
                </div>

                {spotlight.unlock_warning ? (
                  <p
                    data-testid="unlock-cliff-badge"
                    className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-amber-400/30 bg-amber-400/10 px-2.5 py-1 font-mono text-[11px] text-amber-300"
                  >
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span>{spotlight.unlock_warning}</span>
                  </p>
                ) : null}
              </div>

              {/* Score + Live Mark */}
              <div className="flex items-center gap-3">
                <div className="text-right">
                  <p className="font-mono text-[10px] uppercase tracking-wider text-[#8490a6]">Live Mark</p>
                  <p className="font-mono text-[15px] font-semibold tabular-nums text-[#eef1f6]">
                    {fmtPrice(liveMarks[spotlight.asset_symbol] ?? spotlightChart?.latest_price ?? spotlight.reference_price_usd)}
                  </p>
                </div>
                <div className="flex h-12 w-14 flex-col items-center justify-center rounded-lg border border-emerald-400/30 bg-emerald-500/10">
                  <span className="font-mono text-[16px] font-bold tabular-nums text-emerald-300">
                    {fmtScore(spotlight.score)}
                  </span>
                  <span className="font-mono text-[9px] uppercase text-[#8490a6]">Score</span>
                </div>
              </div>
            </div>

            {/* Chart Toolbar: Timeframes + Overlays + Live OHLC */}
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-y border-white/[0.07] py-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {(['15m', '1h', '4h'] as ChartInterval[]).map((tf) => (
                  <button
                    key={tf}
                    type="button"
                    data-testid={`tf-btn-${tf}`}
                    onClick={() => setInterval(tf)}
                    className={[
                      'rounded-md px-2.5 py-1 font-mono text-[11px] font-medium transition-colors',
                      interval === tf
                        ? 'active border border-sky-400/40 bg-sky-400/15 text-sky-300'
                        : 'border border-white/[0.08] bg-[#0c1018] text-[#8490a6] hover:text-[#eef1f6]',
                    ].join(' ')}
                  >
                    {tf}
                  </button>
                ))}
                <span className="mx-1 h-4 w-px bg-white/[0.09]" aria-hidden="true" />
                {(['ema20', 'ema50', 'vwap'] as const).map((ov) => (
                  <button
                    key={ov}
                    type="button"
                    data-testid={`overlay-btn-${ov}`}
                    aria-pressed={overlays[ov]}
                    onClick={() => setOverlays((prev) => ({ ...prev, [ov]: !prev[ov] }))}
                    className={[
                      'rounded-md px-2 py-1 font-mono text-[10.5px] uppercase transition-colors',
                      overlays[ov]
                        ? 'border border-emerald-400/40 bg-emerald-400/15 text-emerald-300'
                        : 'border border-white/[0.08] bg-[#0c1018] text-[#8490a6] hover:text-[#eef1f6]',
                    ].join(' ')}
                  >
                    {ov}
                  </button>
                ))}
              </div>

              <div id="spotlight-ohlc" data-testid="spotlight-ohlc" className="font-mono text-[11px] tabular-nums text-[#8490a6]">
                {spotlightChart ? (
                  <span>
                    Last <strong className="text-[#eef1f6]">{spotlightChart.latest_price ?? '—'}</strong> · H{' '}
                    {spotlightChart.high_period ?? '—'} · L {spotlightChart.low_period ?? '—'}
                    {spotlightChart.change_since_ref_pct ? (
                      <span className={`ml-2 ${pnlTextColor(spotlightChart.change_since_ref_pct)}`}>
                        ({fmtSignedPct(spotlightChart.change_since_ref_pct)} since lock)
                      </span>
                    ) : null}
                  </span>
                ) : (
                  <span>Loading OHLCV…</span>
                )}
              </div>
            </div>

            {/* Interactive TradingView Lightweight Chart */}
            <div className="mt-3">
              <TradingViewChart
                chart={spotlightChart}
                overlays={overlays}
                entryPrice={spotlight.reference_price_usd}
                stopPrice={spotlight.invalidation_price_usd}
                tp1Price={spotlightTp1}
                targetPrice={spotlight.target_price_usd}
              />
            </div>

            {/* Execution Levels Strip */}
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div className="surface-well rounded-lg px-3 py-2">
                <span className="block font-mono text-[10px] uppercase text-[#8490a6]">Ref Entry</span>
                <span className="font-mono text-[12.5px] font-semibold text-[#eef1f6]">
                  {fmtPrice(spotlight.reference_price_usd)}
                </span>
              </div>
              <div className="surface-well rounded-lg px-3 py-2">
                <span className="block font-mono text-[10px] uppercase text-rose-400">Invalidation Stop</span>
                <span className="font-mono text-[12.5px] font-semibold text-rose-300">
                  {fmtPrice(spotlight.invalidation_price_usd ?? spotlightChart?.invalidation_price_usd)}
                </span>
              </div>
              <div className="surface-well rounded-lg px-3 py-2">
                <span className="block font-mono text-[10px] uppercase text-sky-400">TP1 (50% + BE)</span>
                <span className="font-mono text-[12.5px] font-semibold text-sky-300">
                  {fmtPrice(spotlightTp1)}
                </span>
              </div>
              <div className="surface-well rounded-lg px-3 py-2">
                <span className="block font-mono text-[10px] uppercase text-emerald-400">24h Vol / Depth</span>
                <span className="font-mono text-[12px] font-medium text-[#eef1f6]">
                  {fmtUsd(spotlight.day_volume_usd, true)} / {fmtUsd(spotlight.depth_2pct_usd, true)}
                </span>
              </div>
            </div>

            {/* Why Now + Structured Blind Bear Counter-Thesis */}
            <div className="mt-3.5 grid grid-cols-1 gap-3 md:grid-cols-2">
              <div className="surface-well rounded-lg p-3.5">
                <p className="font-mono text-[10.5px] uppercase tracking-wider text-emerald-400">
                  Verified Catalyst · {spotlight.primary_engine}
                </p>
                <p className="mt-1.5 text-[12.5px] leading-relaxed text-[#d6dde9]">
                  <CitationText text={spotlight.why_now} onInspectReceipt={onInspectReceipt} />
                </p>
                {spotlight.cex_flow_shadow_note ? (
                  <p className="mt-2 font-mono text-[11px] text-sky-300">
                    <CitationText text={spotlight.cex_flow_shadow_note} onInspectReceipt={onInspectReceipt} />
                  </p>
                ) : null}
              </div>

              <div className="surface-well rounded-lg border-rose-500/20 p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <p className="font-mono text-[10.5px] uppercase tracking-wider text-rose-400">
                    Blind Bear Counter-Thesis
                  </p>
                  <span className="rounded border border-emerald-400/25 bg-emerald-400/10 px-1.5 py-0.5 font-mono text-[9.5px] text-emerald-300">
                    {spotlight.bear_gate_d2_passed ? 'Gate D2 ✓' : 'Gate D2'}
                  </span>
                </div>
                <p className="mt-1.5 text-[12.5px] leading-relaxed text-[#d6dde9]">
                  <CitationText
                    text={spotlight.bear_risk ?? 'Counter-thesis pending next scan.'}
                    onInspectReceipt={onInspectReceipt}
                  />
                </p>
                <p className="mt-2 font-mono text-[10.5px] text-[#8490a6]">
                  Exit rule: {spotlight.invalidation?.condition}
                </p>
              </div>
            </div>

            {/* Action Bar: + I Took This / Venue Links / Protocol Forensics */}
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2.5 border-t border-white/[0.08] pt-3.5">
              <div className="flex flex-wrap items-center gap-2">
                {isSpotlightInJournal ? (
                  <button
                    type="button"
                    data-testid="btn-in-journal"
                    onClick={onOpenAlphaHud}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/35 bg-emerald-400/15 px-3 py-1.5 text-[12px] font-semibold text-emerald-300"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>In Journal</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    data-testid="btn-take-trade"
                    onClick={() => {
                      setTakeError(null);
                      setTakeSetupId((cur) => (cur === spotlight.setup_id ? null : spotlight.setup_id));
                    }}
                    className="btn-primary-luminous inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px]"
                  >
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>I Took This</span>
                  </button>
                )}

                {spotlight.protocol_slug ? (
                  <button
                    type="button"
                    onClick={() => onInspectProtocol(spotlight.protocol_slug!)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.12] bg-[#0c1018] px-3 py-1.5 text-[12px] font-medium text-[#b6c0d2] hover:border-white/[0.24] hover:text-[#eef1f6]"
                  >
                    <span>Forensic Dossier</span>
                  </button>
                ) : null}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {Object.entries(spotlight.venue_links ?? {})
                  .filter(([, url]) => isSafeHttpsUrl(url))
                  .map(([venue, url]) => (
                    <a
                      key={venue}
                      href={url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 rounded-md border border-white/[0.09] bg-[#0c1018] px-2.5 py-1 font-mono text-[11px] capitalize text-[#b6c0d2] hover:border-sky-400/40 hover:text-sky-300"
                    >
                      <span>{venue}</span>
                      <ExternalLink className="h-3 w-3" aria-hidden="true" />
                    </a>
                  ))}
              </div>
            </div>

            {/* Inline Trade Entry Form (strictly bound to spotlight.setup_id) */}
            {takeSetupId === spotlight.setup_id && !isSpotlightInJournal ? (
              <div
                id={`jform-${spotlight.setup_id}`}
                className="mt-3 flex flex-wrap items-end gap-2.5 rounded-lg border border-emerald-400/25 bg-[#0c1018] p-3"
              >
                {isWatchDir(spotlight.direction) ? (
                  <div>
                    <label
                      htmlFor={`jform-${spotlight.setup_id}-dir`}
                      className="block font-mono text-[10.5px] uppercase text-[#8490a6]"
                    >
                      Direction
                    </label>
                    <select
                      id={`jform-${spotlight.setup_id}-dir`}
                      value={takeDir}
                      onChange={(e) => setTakeDir(e.target.value as 'LONG' | 'SHORT')}
                      className="mt-1 rounded-md border border-white/[0.12] bg-[#06080d] px-2.5 py-1.5 font-mono text-[13px] text-[#eef1f6]"
                    >
                      <option value="LONG">LONG</option>
                      <option value="SHORT">SHORT</option>
                    </select>
                  </div>
                ) : null}
                <div>
                  <label
                    htmlFor={`jform-${spotlight.setup_id}-size`}
                    className="block font-mono text-[10.5px] uppercase text-[#8490a6]"
                  >
                    Position Size (USD)
                  </label>
                  <input
                    id={`jform-${spotlight.setup_id}-size`}
                    type="number"
                    min="10"
                    step="10"
                    value={takeSize}
                    onChange={(e) => setTakeSize(e.target.value)}
                    className="mt-1 w-36 rounded-md border border-white/[0.12] bg-[#06080d] px-2.5 py-1.5 font-mono text-[13px] text-[#eef1f6]"
                  />
                </div>
                <button
                  type="button"
                  disabled={takeSaving}
                  onClick={() => void handleLogTrade()}
                  className="btn-primary-luminous rounded-md px-4 py-1.5 text-[12px] disabled:opacity-60"
                >
                  {takeSaving ? 'Logging…' : 'Confirm'}
                </button>
                <button
                  type="button"
                  onClick={() => setTakeSetupId(null)}
                  className="rounded-md border border-white/[0.10] px-3 py-1.5 text-[12px] text-[#8490a6] hover:text-[#eef1f6]"
                >
                  Cancel
                </button>
                {takeError ? <p className="w-full text-[11.5px] text-rose-400">{takeError}</p> : null}
              </div>
            ) : null}
          </article>

          {/* 2x2 Bento Grid (5 cols on XL) */}
          <div data-testid="bento-grid" className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:col-span-5">
            {bentoSetups.map((setup) => {
              const short = isShortDir(setup.direction);
              const watch = isWatchDir(setup.direction);
              const mini = miniChartsBySymbol[setup.asset_symbol];
              const livePx = liveMarks[setup.asset_symbol] ?? mini?.latest_price ?? setup.reference_price_usd;
              return (
                <button
                  key={setup.setup_id}
                  type="button"
                  data-testid="opportunity-card"
                  data-setup-id={setup.setup_id}
                  onClick={() => {
                    setSelectedSetupId(setup.setup_id);
                    setTakeSetupId(null);
                  }}
                  className="bento-card surface-obsidian flex flex-col justify-between rounded-xl p-4 text-left transition-all hover:border-white/[0.22] hover:bg-[#111622]"
                >
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono text-[15px] font-bold text-[#eef1f6]">{setup.asset_symbol}</span>
                          <span
                            className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                              watch
                                ? 'bg-amber-400/15 text-amber-300'
                                : short
                                  ? 'bg-rose-500/15 text-rose-300'
                                  : 'bg-emerald-500/15 text-emerald-300'
                            }`}
                          >
                            {watch ? 'WATCH' : short ? 'SHORT' : 'LONG'}
                          </span>
                        </div>
                        <p className="mt-0.5 text-[11.5px] text-[#8490a6]">
                          {setup.display_name} · {setup.horizon}
                        </p>
                      </div>
                      <span className="rounded-md border border-emerald-400/25 bg-emerald-400/10 px-2 py-0.5 font-mono text-[12px] font-bold tabular-nums text-emerald-300">
                        {fmtScore(setup.score)}
                      </span>
                    </div>

                    <div className="mt-3">
                      <MiniSparkline candles={mini?.candles} positive={!short} />
                    </div>

                    <p className="mt-2.5 line-clamp-2 text-[12px] leading-snug text-[#b6c0d2]">{setup.why_now}</p>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-1.5 border-t border-white/[0.06] pt-2.5 font-mono text-[11px]">
                    <span className="tabular-nums text-[#eef1f6]">{fmtPrice(livePx)}</span>
                    <div className="flex items-center gap-1.5">
                      {setup.unlock_days_away !== null && setup.unlock_days_away !== undefined ? (
                        <span className="rounded border border-amber-400/30 bg-amber-400/10 px-1.5 py-0.5 text-[9.5px] text-amber-300">
                          Unlock {setup.unlock_days_away}d
                        </span>
                      ) : null}
                      <span className="text-[#8490a6]">{setup.primary_engine}</span>
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Additional Ranked Setups Table */}
      {extraSetups.length > 0 ? (
        <div className="surface-obsidian overflow-hidden rounded-xl">
          <div className="flex items-center justify-between border-b border-white/[0.07] px-4 py-3">
            <h3 className="text-[13px] font-semibold text-[#eef1f6]">More Ranked Setups ({extraSetups.length})</h3>
            <span className="font-mono text-[11px] text-[#8490a6]">Click any row to load Spotlight chart</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-[12.5px]">
              <thead className="border-b border-white/[0.06] font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">
                <tr>
                  <th className="px-4 py-2.5">Asset</th>
                  <th className="px-3 py-2.5">Direction</th>
                  <th className="px-3 py-2.5">Score</th>
                  <th className="px-3 py-2.5">Engine</th>
                  <th className="px-3 py-2.5">Horizon</th>
                  <th className="px-3 py-2.5">Live Mark</th>
                  <th className="px-4 py-2.5">Clearance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {extraSetups.map((s) => (
                  <tr
                    key={s.setup_id}
                    onClick={() => {
                      setSelectedSetupId(s.setup_id);
                      setTakeSetupId(null);
                    }}
                    className="cursor-pointer transition-colors hover:bg-white/[0.03]"
                  >
                    <td className="px-4 py-2.5 font-mono font-semibold text-[#eef1f6]">
                      <button
                        type="button"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setSelectedSetupId(s.setup_id);
                          setTakeSetupId(null);
                        }}
                        className="text-left hover:text-emerald-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400/70 rounded"
                      >
                        {s.asset_symbol}{' '}
                        <span className="font-sans font-normal text-[#8490a6]">{s.display_name}</span>
                      </button>
                    </td>
                    <td className="px-3 py-2.5 font-mono text-[11px]">
                      <span
                        className={
                          isWatchDir(s.direction)
                            ? 'text-amber-300'
                            : isShortDir(s.direction)
                              ? 'text-rose-300'
                              : 'text-emerald-300'
                        }
                      >
                        {s.direction}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-mono font-semibold tabular-nums text-emerald-300">
                      {fmtScore(s.score)}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-[11.5px] text-[#b6c0d2]">{s.primary_engine}</td>
                    <td className="px-3 py-2.5 font-mono text-[11.5px] text-[#8490a6]">{s.horizon}</td>
                    <td className="px-3 py-2.5 font-mono tabular-nums text-[#eef1f6]">
                      {fmtPrice(liveMarks[s.asset_symbol] ?? s.reference_price_usd)}
                    </td>
                    <td className="px-4 py-2.5">{renderForensicClearance(s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </section>
  );
}
