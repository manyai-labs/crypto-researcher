import {
  CheckCircle2,
  Clock,
  Lock,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trophy,
  X,
  XCircle,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiFetch, fmtSignedPct, fmtPrice, fmtSignedUsd, pnlTextColor } from '../api';
import type {
  ArenaCohortDetailResponse,
  ArenaEquityPoint,
  ArenaLeaderboardRow,
  ArenaOverviewResponse,
} from '../types';

const COHORT_COLORS: Record<string, string> = {
  'control-v3': '#34d399',
  'c1-le-ou-funding': '#38bdf8',
  'c2-feys-varclock': '#a78bfa',
  'c3-lvr-defi-trap': '#f472b6',
  'c4-all-signals-50': '#22d3ee',
  'c5-mmhp-washburst-veto': '#fb923c',
  'c6-drift-liquidity-overlay': '#818cf8',
  'c7-amsa-gated-allocator': '#facc15',
  'b0-btc-hodl': '#f59e0b',
  'b1-ew-perps': '#94a3b8',
  'b2-random-sign': '#fb7185',
};

const FALLBACK_PALETTE = ['#22d3ee', '#fbbf24', '#c084fc', '#4ade80', '#f87171'];

function cohortColor(cohortId: string, idx: number): string {
  return COHORT_COLORS[cohortId] ?? FALLBACK_PALETTE[idx % FALLBACK_PALETTE.length];
}

function parseMetaScore(val: unknown): string | null {
  if (typeof val === 'number' && Number.isFinite(val)) return String(val);
  if (typeof val === 'string') {
    const trimmed = val.trim();
    if (trimmed !== '' && Number.isFinite(Number(trimmed))) return trimmed;
  }
  return null;
}

function formatTradeScoreBadge(meta: Record<string, unknown> | undefined | null): string | null {
  if (!meta) return null;
  const eff = parseMetaScore(meta.effective_score);
  const raw = parseMetaScore(meta.raw_score);
  if (eff && raw && eff !== raw) return `Score ${raw}→${eff}`;
  if (eff) return `Score ${eff}`;
  if (raw) return `Score ${raw}`;
  return null;
}

function verdictPillClass(verdict: string): string {
  switch (verdict) {
    case 'PROMOTION_ELIGIBLE':
      return 'border-emerald-400/45 bg-emerald-400/15 text-emerald-200';
    case 'CONTROL BASELINE':
      return 'border-sky-400/35 bg-sky-400/10 text-sky-200';
    case 'SOAKING / PROMISING':
      return 'border-teal-400/35 bg-teal-400/10 text-teal-200';
    case 'UNDERPERFORMING':
      return 'border-rose-400/35 bg-rose-400/10 text-rose-200';
    case 'BENCHMARK':
      return 'border-amber-400/30 bg-amber-400/10 text-amber-200';
    default:
      return 'border-white/[0.12] bg-white/[0.04] text-[#8f9bb0]';
  }
}

function ArenaEquityChart({
  leaderboard,
  curves,
  visibleIds,
}: {
  leaderboard: ArenaLeaderboardRow[];
  curves: Record<string, ArenaEquityPoint[]>;
  visibleIds: Set<string>;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const [lwcReady, setLwcReady] = useState<boolean>(
    () => typeof window !== 'undefined' && typeof window.LightweightCharts?.createChart === 'function'
  );

  useEffect(() => {
    if (lwcReady) return;
    let tries = 0;
    const timer = window.setInterval(() => {
      tries += 1;
      if (typeof window.LightweightCharts?.createChart === 'function') {
        setLwcReady(true);
        window.clearInterval(timer);
      } else if (tries > 40) {
        window.clearInterval(timer);
      }
    }, 80);
    return () => window.clearInterval(timer);
  }, [lwcReady]);

  useEffect(() => {
    const el = hostRef.current;
    const LWC = window.LightweightCharts;
    if (!el || !lwcReady || !LWC || !leaderboard.length) return;

    const chart = LWC.createChart(el, {
      width: el.clientWidth || 720,
      height: 290,
      layout: {
        background: { type: LWC.ColorType?.Solid ?? 'solid', color: '#090d15' },
        textColor: '#8d99ae',
        fontFamily: 'JetBrains Mono, ui-monospace, monospace',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(255,255,255,0.04)' },
        horzLines: { color: 'rgba(255,255,255,0.05)' },
      },
      rightPriceScale: {
        borderColor: 'rgba(255,255,255,0.09)',
      },
      timeScale: {
        borderColor: 'rgba(255,255,255,0.09)',
        timeVisible: false,
      },
    });

    let baselineDrawn = false;
    leaderboard.forEach((row, idx) => {
      if (!visibleIds.has(row.cohort_id)) return;
      const rawPts = curves[row.cohort_id] ?? [];
      if (!rawPts.length) return;

      const byDay = new Map<string, number>();
      for (const p of rawPts) {
        const val = Number(p.equity_usd);
        if (Number.isFinite(val)) byDay.set(p.day_utc, val);
      }
      const sortedDays = Array.from(byDay.keys()).sort();
      // Ensure at least 2 calendar points so Day 0 draws a clean horizontal reference baseline from $10,000
      const lineData: Array<{ time: string; value: number }> = [];
      if (sortedDays.length === 1) {
        const d0 = new Date(`${sortedDays[0]}T00:00:00Z`);
        const prev = new Date(d0.getTime() - 86400 * 1000);
        const prevIso = prev.toISOString().slice(0, 10);
        lineData.push({ time: prevIso, value: Number(row.starting_equity_usd) || 10000 });
      }
      for (const d of sortedDays) {
        lineData.push({ time: d, value: byDay.get(d)! });
      }

      const series = chart.addLineSeries({
        color: cohortColor(row.cohort_id, idx),
        lineWidth: row.cohort_id === 'control-v3' ? 2.5 : 1.75,
        lineStyle: row.paradigm === 'BENCHMARK' ? (LWC.LineStyle?.Dashed ?? 2) : (LWC.LineStyle?.Solid ?? 0),
        title: row.cohort_id,
        priceLineVisible: false,
        lastValueVisible: true,
      });
      series.setData(lineData);
      if (!baselineDrawn) {
        baselineDrawn = true;
        series.createPriceLine({
          price: 10000,
          color: 'rgba(255,255,255,0.22)',
          lineWidth: 1,
          lineStyle: LWC.LineStyle?.Dotted ?? 1,
          axisLabelVisible: true,
          title: '$10K Base',
        });
      }
    });

    chart.timeScale().fitContent();

    const ro = new ResizeObserver(() => {
      if (el.clientWidth > 0) {
        chart.applyOptions({ width: el.clientWidth });
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.remove();
    };
  }, [leaderboard, curves, visibleIds, lwcReady]);

  return (
    <div
      ref={hostRef}
      data-testid="arena-equity-chart"
      className="h-[290px] w-full overflow-hidden rounded-lg border border-white/[0.08] bg-[#090d15]"
    >
      {!lwcReady ? (
        <div className="flex h-full items-center justify-center font-mono text-[12px] text-[#7c889e]">
          Loading normalized $10K equity chart…
        </div>
      ) : null}
    </div>
  );
}

export function PaperArenaSurface({ onToast }: { onToast: (msg: string) => void }) {
  const [data, setData] = useState<ArenaOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [visibleIds, setVisibleIds] = useState<Set<string>>(
    () =>
      new Set([
        'control-v3',
        'c1-le-ou-funding',
        'c4-all-signals-50',
        'c5-mmhp-washburst-veto',
        'c6-drift-liquidity-overlay',
        'c7-amsa-gated-allocator',
        'b0-btc-hodl',
      ])
  );
  const [drawerCohortId, setDrawerCohortId] = useState<string | null>(null);
  const [drawerDetail, setDrawerDetail] = useState<ArenaCohortDetailResponse | null>(null);
  const [drawerLoading, setDrawerLoading] = useState(false);
  const drawerReqGenRef = useRef<number>(0);

  const closeDrawer = useCallback(() => {
    drawerReqGenRef.current += 1;
    setDrawerCohortId(null);
    setDrawerDetail(null);
    setDrawerLoading(false);
  }, []);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<ArenaOverviewResponse>('/api/arena/overview');
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load Paper Strategy Arena');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    if (!drawerCohortId) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') closeDrawer();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [drawerCohortId, closeDrawer]);

  const openDrawer = useCallback(async (cohortId: string) => {
    const reqGen = ++drawerReqGenRef.current;
    setDrawerCohortId(cohortId);
    setDrawerDetail(null);
    setDrawerLoading(true);
    try {
      const det = await apiFetch<ArenaCohortDetailResponse>(`/api/arena/cohorts/${encodeURIComponent(cohortId)}`);
      if (reqGen !== drawerReqGenRef.current) return;
      setDrawerDetail(det);
    } catch (err) {
      if (reqGen !== drawerReqGenRef.current) return;
      onToast(err instanceof Error ? err.message : 'Failed to load cohort detail');
    } finally {
      if (reqGen === drawerReqGenRef.current) {
        setDrawerLoading(false);
      }
    }
  }, [onToast]);

  const handleSyncNav = async () => {
    setSyncing(true);
    try {
      const res = await apiFetch<{ day_utc: string; cohorts_snapshotted: number }>('/api/arena/sync', {
        method: 'POST',
      });
      onToast(`Arena NAV snapshotted for ${res.cohorts_snapshotted} cohorts (${res.day_utc}).`);
      await loadOverview();
    } catch (err) {
      onToast(err instanceof Error ? err.message : 'Arena NAV sync requires admin auth');
    } finally {
      setSyncing(false);
    }
  };

  const applyCurvePreset = (preset: 'wave1' | 'wave2' | 'benchmarks' | 'all') => {
    if (!data) return;
    if (preset === 'wave1') {
      setVisibleIds(
        new Set(['control-v3', 'c1-le-ou-funding', 'c2-feys-varclock', 'c3-lvr-defi-trap', 'c4-all-signals-50', 'b0-btc-hodl'])
      );
      return;
    }
    if (preset === 'wave2') {
      setVisibleIds(
        new Set(['control-v3', 'c5-mmhp-washburst-veto', 'c6-drift-liquidity-overlay', 'c7-amsa-gated-allocator', 'b0-btc-hodl'])
      );
      return;
    }
    if (preset === 'benchmarks') {
      setVisibleIds(new Set(['control-v3', 'b0-btc-hodl', 'b1-ew-perps', 'b2-random-sign']));
      return;
    }
    setVisibleIds(new Set(data.leaderboard.map((r) => r.cohort_id)));
  };

  const toggleSeries = (cohortId: string) => {
    setVisibleIds((prev) => {
      const next = new Set(prev);
      if (next.has(cohortId)) {
        if (next.size > 1) next.delete(cohortId);
      } else {
        next.add(cohortId);
      }
      return next;
    });
  };

  const sortedRows = useMemo(() => {
    if (!data) return [];
    return [...data.leaderboard].sort((a, b) => {
      if (a.cohort_id === 'control-v3') return -1;
      if (b.cohort_id === 'control-v3') return 1;
      if (a.paradigm !== b.paradigm) return a.paradigm === 'TAKER_SWING' ? -1 : 1;
      return Number(b.net_return_pct) - Number(a.net_return_pct);
    });
  }, [data]);

  return (
    <section data-testid="surface-arena" className="space-y-5">
      {/* Header Banner */}
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-white/[0.09] bg-[#0c1018] p-4 sm:p-5">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Trophy className="h-4 w-4 text-emerald-400" aria-hidden="true" />
            <h1 className="text-[17px] font-semibold tracking-[-0.015em] text-[#eef1f6]">
              Paper Strategy Arena
            </h1>
            <span className="rounded border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 font-mono text-[10.5px] text-emerald-300">
              FORWARD-ONLY · $10K ISOLATED TAPE
            </span>
          </div>
          <p className="max-w-3xl text-[12.5px] leading-relaxed text-[#8d99ae]">
            Side-by-side <span className="text-[#d6dde9]">+1 Paper</span> ablations competing on the exact same live
            Hyperliquid market tape with identical 12 bps taker fees, settled hourly funding, and 3-stage profit
            ratchets. Zero live-journal contamination; HFT passive market-making loops hard-excluded.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            data-testid="btn-arena-refresh"
            onClick={() => void loadOverview()}
            disabled={loading}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.12] bg-[#111622] px-3 text-[12px] font-medium text-[#d6dde9] transition-colors hover:border-white/[0.24] hover:text-white disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            Refresh
          </button>
          <button
            type="button"
            data-testid="btn-arena-sync-nav"
            onClick={() => void handleSyncNav()}
            disabled={syncing}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-emerald-400/35 bg-emerald-400/10 px-3 text-[12px] font-medium text-emerald-200 transition-colors hover:bg-emerald-400/20 disabled:opacity-50"
          >
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            {syncing ? 'Snapshotting…' : 'Snapshot Daily NAV'}
          </button>
        </div>
      </div>

      {error ? (
        <div className="rounded-xl border border-rose-400/35 bg-rose-400/10 p-4 font-mono text-[12px] text-rose-200">
          {error}
        </div>
      ) : null}

      {/* Top KPI Strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-3.5">
          <div className="font-mono text-[10.5px] uppercase tracking-wider text-[#7c889e]">Active Cohorts</div>
          <div className="mt-1 font-mono text-[20px] font-semibold tabular-nums text-[#eef1f6]">
            {data ? `${data.summary.active_cohorts} / ${data.summary.total_cohorts}` : '—'}
          </div>
          <div className="mt-0.5 text-[11px] text-[#8d99ae]">Shared O(1) tape · 12 bps + HL funding</div>
        </div>

        <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-3.5">
          <div className="font-mono text-[10.5px] uppercase tracking-wider text-[#7c889e]">
            Cumulative N_trials
          </div>
          <div className="mt-1 font-mono text-[20px] font-semibold tabular-nums text-sky-300">
            {data ? data.n_trials_cumulative : '—'}
          </div>
          <div className="mt-0.5 text-[11px] text-[#8d99ae]">Immutable DSR multiple-testing denominator</div>
        </div>

        <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-3.5">
          <div className="font-mono text-[10.5px] uppercase tracking-wider text-[#7c889e]">
            C0 Control v3 Equity
          </div>
          <div className="mt-1 flex items-baseline gap-2 font-mono text-[20px] font-semibold tabular-nums text-[#eef1f6]">
            <span>{data ? `$${Number(data.summary.control_equity_usd).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '—'}</span>
            {data ? (
              <span className={`text-[12px] ${pnlTextColor(data.summary.control_net_return_pct)}`}>
                {fmtSignedPct(data.summary.control_net_return_pct)}
              </span>
            ) : null}
          </div>
          <div className="mt-0.5 text-[11px] text-[#8d99ae]">Frozen production benchmark ($10,000 start)</div>
        </div>

        <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-3.5">
          <div className="font-mono text-[10.5px] uppercase tracking-wider text-[#7c889e]">
            Promotion Gate (5-Part)
          </div>
          <div className="mt-1 font-mono text-[20px] font-semibold tabular-nums text-emerald-300">
            {data ? `${data.summary.promotion_eligible_count} Eligible` : '—'}
          </div>
          <div className="mt-0.5 text-[11px] text-[#8d99ae]">45d · 2D N_eff≥40 · BH q≤0.10 · DSR≥0.95</div>
        </div>
      </div>

      {/* Stage 3 Wave 2 Live Telemetry Strip */}
      {data?.wave2_telemetry ? (
        <div
          data-testid="arena-wave2-telemetry"
          className="grid grid-cols-1 gap-3 md:grid-cols-3"
        >
          <div className="rounded-xl border border-orange-400/20 bg-[#0c1018] px-3.5 py-2.5">
            <div className="flex items-center justify-between font-mono text-[10.5px] uppercase tracking-wider text-orange-300/90">
              <span>C5 · MMHP Wash-Burst WS</span>
              <span className="text-[#8d99ae]">arXiv:2502.04027</span>
            </div>
            <div className="mt-1 font-mono text-[12.5px] text-[#eef1f6] tabular-nums">
              {data.wave2_telemetry.mmhp_evaluated_coins} / {data.wave2_telemetry.mmhp_coins_monitored} coins evaluated
            </div>
            <div className="mt-0.5 truncate text-[11px] text-[#8d99ae]">
              {(data.wave2_telemetry.mmhp_flagged_coins ?? []).length > 0
                ? `Flagged: ${(data.wave2_telemetry.mmhp_flagged_coins ?? []).join(', ')}`
                : data.wave2_telemetry.mmhp_evaluated_coins === 0
                  ? 'Warming up trades WS baseline (≥60s window required)'
                  : 'Clean bounded trades WS buffer (0 wash bursts)'}
            </div>
          </div>

          <div className="rounded-xl border border-indigo-400/20 bg-[#0c1018] px-3.5 py-2.5">
            <div className="flex items-center justify-between font-mono text-[10.5px] uppercase tracking-wider text-indigo-300/90">
              <span>C6 · GLFT + Fodra Drift</span>
              <span className="text-[#8d99ae]">arXiv:1206+1105</span>
            </div>
            <div className="mt-1 font-mono text-[12.5px] text-[#eef1f6] tabular-nums">
              {data.wave2_telemetry.l2_verified_coins} L2-verified books · {data.wave2_telemetry.btc_regime}
            </div>
            <div className="mt-0.5 text-[11px] text-[#8d99ae]">
              L2 depth/vol cap + causal drift-tilted TP1/TP2 exits
            </div>
          </div>

          <div className="rounded-xl border border-yellow-400/20 bg-[#0c1018] px-3.5 py-2.5">
            <div className="flex items-center justify-between font-mono text-[10.5px] uppercase tracking-wider text-yellow-300/90">
              <span>C7 · AMSA Regime Gate</span>
              <span className="text-[#8d99ae]">arXiv:2204.13265</span>
            </div>
            <div className="mt-1 font-mono text-[12.5px] text-[#eef1f6] tabular-nums">
              {data.wave2_telemetry.amsa_gate_status === 'ACTIVE_ALLOCATING'
                ? `ACTIVE (${data.wave2_telemetry.arena_soak_days}d soak)`
                : `WARMUP NEUTRAL (${data.wave2_telemetry.arena_soak_days}d / ${data.wave2_telemetry.amsa_min_soak_days}d)`}
            </div>
            <div className="mt-0.5 text-[11px] text-[#8d99ae]">
              3-env allocator locked neutral until ≥{data.wave2_telemetry.amsa_min_soak_days}d clean forward tape
            </div>
          </div>
        </div>
      ) : null}

      {/* Multi-Cohort $10K Equity Curve Chart */}
      <div className="rounded-xl border border-white/[0.09] bg-[#0c1018] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-[14px] font-semibold text-[#eef1f6]">Normalized $10,000 Equity Curves</h2>
            <p className="text-[11.5px] text-[#7c889e]">
              Solid lines = active taker strategies · Dashed lines = passive &amp; placebo benchmarks
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ['wave1', 'Wave 1'],
                ['wave2', 'Wave 2'],
                ['benchmarks', 'Benchmarks'],
                ['all', 'All'],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                data-testid={`arena-preset-${key}`}
                onClick={() => applyCurvePreset(key)}
                className="rounded-md border border-white/[0.10] bg-[#111622] px-2 py-1 font-mono text-[10.5px] text-[#b6c0d2] transition-colors hover:border-white/[0.24] hover:text-white"
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="mb-3 flex flex-wrap items-center gap-1.5">
            {sortedRows.map((row, idx) => {
              const active = visibleIds.has(row.cohort_id);
              const color = cohortColor(row.cohort_id, idx);
              return (
                <button
                  key={row.cohort_id}
                  type="button"
                  onClick={() => toggleSeries(row.cohort_id)}
                  className={[
                    'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[11px] transition-colors',
                    active
                      ? 'border-white/[0.20] bg-white/[0.08] text-[#eef1f6]'
                      : 'border-white/[0.07] bg-transparent text-[#6b768c] hover:text-[#b6c0d2]',
                  ].join(' ')}
                >
                  <span className="h-2 w-2 rounded-full" style={{ backgroundColor: color, opacity: active ? 1 : 0.35 }} />
                  <span>{row.cohort_id}</span>
                </button>
              );
            })}
        </div>

        <ArenaEquityChart
          leaderboard={sortedRows}
          curves={data?.equity_curves ?? {}}
          visibleIds={visibleIds}
        />
      </div>

      {/* Anti-P-Hacking Scientific Leaderboard */}
      <div className="overflow-hidden rounded-xl border border-white/[0.09] bg-[#0c1018]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-sky-400" aria-hidden="true" />
            <h2 className="text-[14px] font-semibold text-[#eef1f6]">Scientific Cohort Leaderboard</h2>
          </div>
          <div className="inline-flex items-center gap-1.5 rounded-full border border-white/[0.08] bg-[#090d15] px-2.5 py-1 font-mono text-[10.5px] text-[#8d99ae]">
            <Lock className="h-3 w-3 text-amber-300" aria-hidden="true" />
            <span>Noise Guardrail: 2D Kish N_eff &lt; 30 or Soak &lt; 14d locks verdict to CALIBRATING / NOISE</span>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table data-testid="arena-leaderboard-table" className="w-full min-w-[980px] border-collapse text-left">
            <thead>
              <tr className="border-b border-white/[0.07] bg-[#090d15] font-mono text-[10.5px] uppercase tracking-wider text-[#7c889e]">
                <th className="px-4 py-2.5">Cohort / Paper</th>
                <th className="px-3 py-2.5">Soak / 2D N_eff</th>
                <th className="px-3 py-2.5 text-right">Net %</th>
                <th className="px-3 py-2.5 text-right">Δ vs Control</th>
                <th className="px-3 py-2.5 text-right">Ann. Sharpe</th>
                <th className="px-3 py-2.5 text-right">Max DD</th>
                <th className="px-3 py-2.5 text-right">Fee+Fund Drag</th>
                <th className="px-3 py-2.5 text-right">BTC Beta R²</th>
                <th className="px-3 py-2.5 text-right">DSR / BH q</th>
                <th className="px-4 py-2.5 text-right">Verdict</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.06] text-[12.5px]">
              {sortedRows.map((row, idx) => (
                <tr
                  key={row.cohort_id}
                  data-testid={`arena-row-${row.cohort_id}`}
                  onClick={() => void openDrawer(row.cohort_id)}
                  className={[
                    'cursor-pointer transition-colors hover:bg-white/[0.04]',
                    row.is_noise_locked ? 'opacity-80' : '',
                  ].join(' ')}
                >
                  <td className="px-4 py-3">
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        void openDrawer(row.cohort_id);
                      }}
                      className="flex w-full items-center gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400/70"
                    >
                      <span
                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                        style={{ backgroundColor: cohortColor(row.cohort_id, idx) }}
                      />
                      <div>
                        <div className="font-medium text-[#eef1f6]">{row.display_name}</div>
                        <div className="font-mono text-[10.5px] text-[#7c889e]">
                          {row.paper_ref ?? row.strategy_key} · {row.n_trades_open} open / {row.n_trades_closed} closed
                        </div>
                      </div>
                    </button>
                  </td>
                  <td className="px-3 py-3 font-mono text-[11.5px] tabular-nums text-[#b6c0d2]">
                    <div>{row.soak_days}d · {row.regimes_covered} reg</div>
                    <div className="text-[10.5px] text-[#7c889e]">N_eff: {row.kish_n_eff_2d}</div>
                  </td>
                  <td className={`px-3 py-3 text-right font-mono font-semibold tabular-nums ${pnlTextColor(row.net_return_pct)}`}>
                    <div>{fmtSignedPct(row.net_return_pct)}</div>
                    <div className="text-[10.5px] font-normal text-[#7c889e]">${Number(row.equity_usd).toLocaleString('en-US', { maximumFractionDigits: 0 })}</div>
                  </td>
                  <td className={`px-3 py-3 text-right font-mono tabular-nums ${row.cohort_id === 'control-v3' ? 'text-[#7c889e]' : pnlTextColor(row.delta_vs_control_pct)}`}>
                    {row.cohort_id === 'control-v3' ? '0.00%' : fmtSignedPct(row.delta_vs_control_pct)}
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-[#d6dde9]">
                    {row.annualized_sharpe}
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-rose-300">
                    -{row.max_drawdown_pct}%
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-[#b6c0d2]">
                    <div>{fmtSignedUsd(String(-Number(row.fee_funding_drag_usd)))}</div>
                    <div className="text-[10.5px] text-[#7c889e]">2x slip: {fmtSignedPct(row.stress_2x_net_pct)}</div>
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-[#b6c0d2]">
                    {row.btc_beta_r2 !== null ? (
                      <div>
                        <div>R² {row.btc_beta_r2}</div>
                        <div className="text-[10.5px] text-[#7c889e]">β {row.btc_beta ?? '—'}</div>
                      </div>
                    ) : (
                      <span className="text-[#6b768c]">—</span>
                    )}
                  </td>
                  <td className="px-3 py-3 text-right font-mono tabular-nums text-[#b6c0d2]">
                    {row.paradigm === 'BENCHMARK' || row.cohort_id === 'control-v3' ? (
                      <span className="text-[#6b768c]">—</span>
                    ) : (
                      <div>
                        <div>DSR {row.dsr_probability}</div>
                        <div className="text-[10.5px] text-[#7c889e]">q {row.bh_fdr_q ?? '1.0000'}</div>
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <span
                      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-mono text-[10.5px] font-medium ${verdictPillClass(row.verdict)}`}
                    >
                      {row.is_noise_locked ? <Lock className="h-2.5 w-2.5" aria-hidden="true" /> : null}
                      {row.verdict}
                    </span>
                  </td>
                </tr>
              ))}
              {!loading && sortedRows.length === 0 ? (
                <tr>
                  <td colSpan={10} className="px-4 py-8 text-center font-mono text-[12px] text-[#7c889e]">
                    No Arena cohorts registered yet. Click &ldquo;Snapshot Daily NAV&rdquo; or run a scan to initialize Wave 1.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </div>

      {/* Cohort Drill-Down Drawer */}
      {drawerCohortId ? (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs"
          onClick={closeDrawer}
        >
          <aside
            data-testid="arena-cohort-drawer"
            onClick={(e) => e.stopPropagation()}
            className="flex h-full w-full max-w-2xl flex-col border-l border-white/[0.12] bg-[#090d15] shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-white/[0.09] px-5 py-4">
              <div>
                <h3 className="text-[15px] font-semibold text-[#eef1f6]">
                  {drawerDetail?.cohort.display_name ?? drawerCohortId}
                </h3>
                <div className="mt-0.5 font-mono text-[11px] text-[#7c889e]">
                  {drawerDetail?.cohort.paper_ref ?? 'Loading…'} · sha256:{' '}
                  {drawerDetail?.cohort.config_sha256.slice(0, 14) ?? '…'}
                </div>
              </div>
              <button
                type="button"
                onClick={closeDrawer}
                aria-label="Close cohort drawer"
                className="rounded-lg border border-white/[0.10] p-1.5 text-[#8d99ae] hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 space-y-5 overflow-y-auto p-5">
              {drawerLoading ? (
                <div className="py-12 text-center font-mono text-[12px] text-[#7c889e]">
                  Loading frozen config, regime breakdown &amp; Arena trades…
                </div>
              ) : drawerDetail ? (
                <>
                  {/* 5-Gate Production Promotion Checklist */}
                  {drawerDetail.summary && drawerDetail.cohort.paradigm !== 'BENCHMARK' ? (
                    <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-4">
                      <div className="mb-2.5 flex items-center justify-between">
                        <span className="font-mono text-[11px] uppercase tracking-wider text-[#8d99ae]">
                          Production Promotion Gate (No Auto-Promote)
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 font-mono text-[10.5px] ${verdictPillClass(drawerDetail.summary.verdict)}`}
                        >
                          {drawerDetail.summary.verdict}
                        </span>
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        {[
                          {
                            label: `Soak ≥45d & ≥2 regimes (${drawerDetail.summary.soak_days}d / ${drawerDetail.summary.regimes_covered})`,
                            ok: drawerDetail.summary.promotion_gates.soak_45d_2regimes,
                          },
                          {
                            label: `2D Kish N_eff ≥40 (${drawerDetail.summary.kish_n_eff_2d})`,
                            ok: drawerDetail.summary.promotion_gates.kish_2d_40,
                          },
                          {
                            label: `BH-FDR q≤0.10 & DSR≥0.95 (${drawerDetail.summary.bh_fdr_q ?? '—'} / ${drawerDetail.summary.dsr_probability})`,
                            ok: drawerDetail.summary.promotion_gates.bh_fdr_and_dsr,
                          },
                          {
                            label: `α>0, R²≤0.60, 2x Slip>0, DD≤1.25x`,
                            ok: drawerDetail.summary.promotion_gates.beta_stress_dd,
                          },
                        ].map((g) => (
                          <div
                            key={g.label}
                            className="flex items-center gap-2 rounded-lg border border-white/[0.06] bg-[#090d15] px-2.5 py-2 font-mono text-[11px] text-[#b6c0d2]"
                          >
                            {g.ok ? (
                              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                            ) : (
                              <Clock className="h-3.5 w-3.5 shrink-0 text-[#6b768c]" />
                            )}
                            <span>{g.label}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {/* Frozen Config Snapshot */}
                  <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-4">
                    <div className="mb-2 font-mono text-[11px] uppercase tracking-wider text-[#8d99ae]">
                      Immutable Frozen Config (Trial #{drawerDetail.cohort.trial_number})
                    </div>
                    <pre className="overflow-x-auto rounded-lg bg-[#06080d] p-3 font-mono text-[11px] text-[#b6c0d2]">
                      {JSON.stringify(drawerDetail.cohort.config, null, 2)}
                    </pre>
                  </div>

                  {/* Score-Band Attribution */}
                  {drawerDetail.score_band_attribution && drawerDetail.score_band_attribution.length > 0 ? (
                    <div
                      data-testid="arena-score-band-attribution"
                      className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-4"
                    >
                      <div className="mb-2 flex items-center justify-between gap-2">
                        <span className="font-mono text-[11px] uppercase tracking-wider text-[#8d99ae]">
                          Score-Band Profitability Breakdown
                        </span>
                        <span className="font-mono text-[10px] text-[#6b768c]">
                          All open + closed trades
                        </span>
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                        {drawerDetail.score_band_attribution.map((band) => {
                          const isComplete = band.valuation_complete !== false && band.net_pnl_usd != null;
                          return (
                            <div
                              key={band.score_band}
                              data-testid={`arena-score-band-${band.score_band}`}
                              className="rounded-lg border border-white/[0.07] bg-[#090d15] p-2.5 font-mono text-[11.5px]"
                            >
                              <div className="flex items-center justify-between text-[10.5px] text-[#9aa6bc]">
                                <span>Score {band.score_band}</span>
                                <span className="text-[#7c889e]">
                                  {band.open_trades}o / {band.closed_trades}c
                                </span>
                              </div>
                              {isComplete ? (
                                <div className={`mt-1 text-[14px] font-semibold tabular-nums ${pnlTextColor(band.net_pnl_usd)}`}>
                                  {fmtSignedUsd(band.net_pnl_usd!)}
                                </div>
                              ) : (
                                <div className="mt-1 inline-flex items-center rounded border border-amber-400/35 bg-amber-400/10 px-1.5 py-0.5 text-[10.5px] font-semibold text-amber-300">
                                  MARK PENDING ({band.missing_mark_trades ?? 1})
                                </div>
                              )}
                              <div className="text-[10px] text-[#8d99ae]">
                                {band.win_rate_pct != null
                                  ? `${band.wins}/${band.closed_trades} wins (${band.win_rate_pct}%)`
                                  : 'No closed trades yet'}
                              </div>
                              <div className="mt-0.5 text-[10px] text-[#6b768c] tabular-nums">
                                {isComplete && band.unrealized_pnl_usd != null
                                  ? `Real ${fmtSignedUsd(band.realized_pnl_usd)} · Open ${fmtSignedUsd(band.unrealized_pnl_usd)}`
                                  : `Real ${fmtSignedUsd(band.realized_pnl_usd)} · Fund ${fmtSignedUsd(band.accrued_funding_usd ?? '0.00')}`}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ) : null}

                  {/* Regime Attribution */}
                  {drawerDetail.regime_attribution.length > 0 ? (
                    <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-4">
                      <div className="mb-2 font-mono text-[11px] uppercase tracking-wider text-[#8d99ae]">
                        Closed Trade Regime Attribution
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                        {drawerDetail.regime_attribution.map((reg) => (
                          <div
                            key={reg.btc_regime}
                            className="rounded-lg border border-white/[0.07] bg-[#090d15] p-2.5 font-mono text-[11.5px]"
                          >
                            <div className="text-[10.5px] text-[#7c889e]">{reg.btc_regime}</div>
                            <div className={`mt-1 text-[14px] font-semibold ${pnlTextColor(reg.net_pnl_usd)}`}>
                              {fmtSignedUsd(reg.net_pnl_usd)}
                            </div>
                            <div className="text-[10.5px] text-[#8d99ae]">
                              {reg.wins}/{reg.trades} wins ({reg.win_rate_pct}%)
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {/* Isolated Arena Trades */}
                  <div className="rounded-xl border border-white/[0.08] bg-[#0c1018] p-4">
                    <div className="mb-2.5 flex items-center justify-between">
                      <span className="font-mono text-[11px] uppercase tracking-wider text-[#8d99ae]">
                        Isolated Arena Trades ({drawerDetail.trades.length})
                      </span>
                    </div>
                    {drawerDetail.trades.length === 0 ? (
                      <div className="py-6 text-center font-mono text-[11.5px] text-[#6b768c]">
                        No trades opened by this cohort yet — positions open automatically on the next 15m tape scan.
                      </div>
                    ) : (
                      <div className="space-y-2">
                        {drawerDetail.trades.map((tr) => {
                          const pnlUsd = tr.status === 'OPEN' ? tr.unrealized_pnl_usd : tr.realized_pnl_usd;
                          const pnlPct = tr.status === 'OPEN' ? tr.unrealized_pnl_pct : tr.realized_pnl_pct;
                          return (
                            <div
                              key={tr.trade_id}
                              className="rounded-lg border border-white/[0.07] bg-[#090d15] p-3 font-mono text-[11.5px]"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex items-center gap-2">
                                  <span
                                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                      tr.direction === 'SHORT'
                                        ? 'bg-rose-400/15 text-rose-300'
                                        : 'bg-emerald-400/15 text-emerald-300'
                                    }`}
                                  >
                                    {tr.direction}
                                  </span>
                                  <span className="font-semibold text-[#eef1f6]">{tr.asset_symbol}</span>
                                  <span className="text-[#7c889e]">${tr.size_usd}</span>
                                  {(() => {
                                    const badge = formatTradeScoreBadge(tr.decision_meta);
                                    return badge ? (
                                      <span className="rounded border border-white/[0.10] bg-white/[0.04] px-1.5 py-0.5 text-[10px] text-[#b6c0d2]">
                                        {badge}
                                      </span>
                                    ) : null;
                                  })()}
                                  {tr.stop_ratchet_stage === 'BREAKEVEN' ? (
                                    <span className="rounded bg-sky-400/15 px-1.5 py-0.5 text-[10px] text-sky-300">
                                      BE LOCKED
                                    </span>
                                  ) : null}
                                  {tr.stop_ratchet_stage === 'TRAILING' ? (
                                    <span className="rounded bg-emerald-400/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                      TRAILING
                                    </span>
                                  ) : null}
                                  {tr.tp1_hit_at_utc ? (
                                    <span className="rounded bg-amber-400/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                                      TP1 50%
                                    </span>
                                  ) : null}
                                </div>
                                <div className={`font-semibold tabular-nums ${pnlTextColor(pnlUsd ?? null)}`}>
                                  {pnlUsd ? fmtSignedUsd(pnlUsd) : '—'}{' '}
                                  {pnlPct ? `(${fmtSignedPct(pnlPct)})` : ''}
                                </div>
                              </div>
                              <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[10.5px] text-[#7c889e]">
                                <span>Entry: {fmtPrice(tr.entry_price_usd)}</span>
                                {tr.status === 'OPEN' && tr.live_price_usd ? (
                                  <span>Mark: {fmtPrice(tr.live_price_usd)}</span>
                                ) : tr.exit_price_usd ? (
                                  <span>Exit: {fmtPrice(tr.exit_price_usd)} ({tr.exit_reason ?? 'CLOSED'})</span>
                                ) : null}
                                {tr.invalidation_price_usd ? <span>Stop: {fmtPrice(tr.invalidation_price_usd)}</span> : null}
                                {tr.funding_usd || tr.accrued_funding_usd ? (
                                  <span>Fund: {fmtSignedUsd(tr.funding_usd ?? tr.accrued_funding_usd ?? '0')}</span>
                                ) : null}
                              </div>
                              {tr.decision_meta && Object.keys(tr.decision_meta).length > 0 ? (
                                <div className="mt-1.5 truncate text-[10px] text-[#6b768c]">
                                  Meta: {JSON.stringify(tr.decision_meta)}
                                </div>
                              ) : null}
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </>
              ) : (
                <div className="flex items-center justify-center gap-2 py-12 font-mono text-[12px] text-rose-300">
                  <XCircle className="h-4 w-4" />
                  Cohort not found.
                </div>
              )}
            </div>
          </aside>
        </div>
      ) : null}
    </section>
  );
}
