import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  FlaskConical,
  Play,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { apiFetch, fmtPrice, fmtSignedPct, fmtSignedUsd, isShortDir, pnlTextColor, timeAgo } from '../api';
import type {
  BacktestStatusResponse,
  EnginePerformanceResponse,
  JournalResponse,
  OverviewData,
  WalkForwardBacktestReport,
  WatchdogStatusResponse,
  WorkerHealth,
} from '../types';

export function ProofStrategyLabSurface({
  overview,
  workerHealth,
  enginePerf,
  journal,
  watchdog,
  onRefreshAll,
  onSyncAutoPaper,
  onCloseTrade,
  onDeleteTrade,
}: {
  overview: OverviewData | null;
  workerHealth: WorkerHealth | null;
  enginePerf: EnginePerformanceResponse | null;
  journal: JournalResponse | null;
  watchdog: WatchdogStatusResponse | null;
  onRefreshAll: () => Promise<void>;
  onSyncAutoPaper: () => Promise<void>;
  onCloseTrade: (tradeId: string) => Promise<void>;
  onDeleteTrade: (tradeId: string) => Promise<void>;
}) {
  const [backtestStatus, setBacktestStatus] = useState<BacktestStatusResponse | null>(null);
  const [btFetchCandles, setBtFetchCandles] = useState(false);
  const [btMinScore, setBtMinScore] = useState(70);
  const [btBusy, setBtBusy] = useState(false);
  const [btError, setBtError] = useState<string | null>(null);
  const [journalFilter, setJournalFilter] = useState<'ALL' | 'OPEN' | 'CLOSED'>('ALL');
  const [sysMsg, setSysMsg] = useState<{ text: string; ok: boolean } | null>(null);
  const [sysBusy, setSysBusy] = useState<string | null>(null);
  const btSeqRef = useRef(0);
  const btMountAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    btMountAbortRef.current = controller;
    const seq = ++btSeqRef.current;
    apiFetch<BacktestStatusResponse>('/api/backtest', { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted && btSeqRef.current === seq) {
          setBacktestStatus(res);
        }
      })
      .catch(() => {
        // readonly or unavailable
      });
    return () => {
      controller.abort();
    };
  }, []);

  const handleRunBacktest = async () => {
    btMountAbortRef.current?.abort();
    const seq = ++btSeqRef.current;
    setBtBusy(true);
    setBtError(null);
    try {
      const res = await apiFetch<{ status: string; report: WalkForwardBacktestReport }>('/api/backtest/run', {
        method: 'POST',
        body: JSON.stringify({
          fetch_candles: btFetchCandles,
          train_ratio: 0.6,
          min_score_threshold: btMinScore,
          horizon_hours: 72,
          cooldown_hours: 24,
        }),
      });
      if (btSeqRef.current !== seq) return;
      setBacktestStatus((prev) =>
        prev
          ? { ...prev, latest_report: res.report }
          : {
              gate_v5_1_zero_llm_replay: true,
              feature_snapshot_count: res.report.snapshots_scanned,
              resolved_ledger_count: res.report.evaluable_trades,
              eligible_purged_train_count: res.report.train_baseline_metrics.n_trades,
              ready_for_calibration: true,
              latest_report: res.report,
            }
      );
    } catch (err) {
      setBtError(err instanceof Error ? err.message : 'Backtest failed');
    } finally {
      setBtBusy(false);
    }
  };

  const report = backtestStatus?.latest_report ?? null;
  const filteredTrades = (journal?.trades ?? []).filter((t) =>
    journalFilter === 'ALL' ? true : t.status.toUpperCase() === journalFilter
  );

  return (
    <section data-testid="surface-proof-lab" className="space-y-5">
      {/* Top 4 Integrity KPIs */}
      <div id="scoreboard-kpis" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="kpi-card surface-obsidian rounded-xl p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">SHA-256 Hash-Chain</p>
          <p
            className={`mt-1.5 font-mono text-[20px] font-semibold ${
              overview == null
                ? 'text-[#8490a6]'
                : overview.ledger.intact
                  ? 'text-emerald-400'
                  : 'text-rose-400'
            }`}
          >
            {overview == null ? 'VERIFYING' : overview.ledger.intact ? 'INTACT ✓' : 'TAMPER ALERT'}
          </p>
          <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
            {enginePerf?.total_locked_setups ?? 0} locked · {enginePerf?.total_resolved_setups ?? 0} graded
          </p>
        </div>

        <div className="kpi-card surface-obsidian rounded-xl p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Journal Total Net PnL</p>
          {(() => {
            const netPnl =
              journal?.summary.total_pnl_usd ??
              journal?.summary.total_combined_pnl_usd ??
              journal?.summary.total_unrealized_pnl_usd ??
              null;
            return (
              <p className={`mt-1.5 font-mono text-[20px] font-semibold tabular-nums ${pnlTextColor(netPnl)}`}>
                {netPnl !== null ? fmtSignedUsd(netPnl) : '—'}
              </p>
            );
          })()}
          <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
            Win rate: {journal?.summary.win_rate_pct ? `${journal.summary.win_rate_pct}%` : '—'}
          </p>
        </div>

        <div className="kpi-card surface-obsidian rounded-xl p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">AI Budget Today (UTC)</p>
          <p className="mt-1.5 font-mono text-[20px] font-semibold tabular-nums text-[#eef1f6]">
            ${(overview?.budget.estimated_cost_usd ?? 0).toFixed(3)}
          </p>
          <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
            Cap ${(overview?.budget.hard_cap_usd ?? 10).toFixed(2)} · {overview?.budget.calls_count ?? 0} calls
          </p>
        </div>

        <div className="kpi-card surface-obsidian rounded-xl p-4">
          <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Worker &amp; Storage Engine</p>
          <p className="mt-1.5 font-mono text-[20px] font-semibold uppercase text-sky-400">
            {workerHealth?.backend ?? 'sqlite'}
          </p>
          <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
            {workerHealth?.worker_alive ? `Heartbeat ${workerHealth.heartbeat_age_sec ?? 0}s ago` : 'In-process / idle'}
          </p>
        </div>
      </div>

      {/* Execution-Realistic Engine & Engine-Leg Attribution */}
      <div className="surface-obsidian overflow-hidden rounded-xl">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] px-5 py-3.5">
          <div>
            <h3 className="text-[15px] font-semibold text-[#eef1f6]">Execution-Realistic Engine &amp; Leg Track Record</h3>
            <p className="font-mono text-[11px] text-[#8490a6]">
              Graded via 1h OHLCV candle path (Stop / TP1+BE / TP2 − 12 bps fees+slippage ± funding)
            </p>
          </div>
          <span className="rounded-full border border-emerald-400/25 bg-emerald-400/10 px-2.5 py-0.5 font-mono text-[10.5px] text-emerald-300">
            Alpha Truth Engine
          </span>
        </div>

        <div className="overflow-x-auto">
          <table data-testid="engine-attribution-table" className="w-full min-w-[700px] text-left text-[12.5px]">
            <thead className="border-b border-white/[0.06] font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">
              <tr>
                <th className="px-5 py-2.5">Engine / Leg</th>
                <th className="px-3 py-2.5">Graded / Locked</th>
                <th className="px-3 py-2.5">Exec Win Rate</th>
                <th className="px-3 py-2.5">Avg Exec Return</th>
                <th className="px-3 py-2.5">Profit Factor</th>
                <th className="px-3 py-2.5">Legacy vs BTC</th>
                <th className="px-5 py-2.5">Policy Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05] font-mono">
              {(enginePerf?.engine_legs?.length ? enginePerf.engine_legs : enginePerf?.engines ?? []).map((row) => {
                const key = `${row.engine}-${row.direction ?? 'ALL'}`;
                const policy = row.direction
                  ? enginePerf?.leg_policies.find(
                      (p) => p.engine === row.engine && p.direction === row.direction && p.mode === 'SHADOW_ONLY'
                    )
                  : undefined;
                const execRet = row.avg_exec_return_pct ?? row.avg_raw_return_pct ?? null;
                return (
                  <tr key={key} className="hover:bg-white/[0.02]">
                    <td className="px-5 py-2.5 font-semibold text-[#eef1f6]">
                      {row.engine}{' '}
                      {row.direction ? (
                        <span
                          className={`ml-1.5 rounded px-1.5 py-0.5 text-[10px] ${
                            row.direction === 'SHORT' ? 'bg-rose-500/15 text-rose-300' : 'bg-emerald-500/15 text-emerald-300'
                          }`}
                        >
                          {row.direction}
                        </span>
                      ) : null}
                    </td>
                    <td className="px-3 py-2.5 tabular-nums text-[#b6c0d2]">
                      {row.resolved_calls} / {row.total_calls}
                    </td>
                    <td className="px-3 py-2.5 tabular-nums text-[#eef1f6]">
                      {row.exec_win_rate_pct ? `${row.exec_win_rate_pct}%` : row.win_rate_pct ? `${row.win_rate_pct}%` : '—'}
                    </td>
                    <td className={`px-3 py-2.5 tabular-nums ${pnlTextColor(execRet)}`}>
                      {execRet ? fmtSignedPct(execRet) : '—'}
                    </td>
                    <td className="px-3 py-2.5 tabular-nums text-sky-300">{row.profit_factor ?? '—'}</td>
                    <td className="px-3 py-2.5 tabular-nums text-[#8490a6]">
                      {row.avg_excess_vs_btc_pct ? fmtSignedPct(row.avg_excess_vs_btc_pct) : '—'}
                    </td>
                    <td className="px-5 py-2.5">
                      {policy || row.status.includes('SHADOW') ? (
                        <span className="rounded border border-rose-400/35 bg-rose-500/15 px-2 py-0.5 text-[10.5px] text-rose-300">
                          SHADOW_ONLY
                        </span>
                      ) : row.status.includes('PROBATION') ? (
                        <span className="rounded border border-amber-400/35 bg-amber-400/15 px-2 py-0.5 text-[10.5px] text-amber-300">
                          {row.status}
                        </span>
                      ) : (
                        <span className="rounded border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 text-[10.5px] text-emerald-300">
                          {row.status}
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Deterministic Walk-Forward Backtester Lab (CRUX-35, Gate V5.1) */}
      <div data-testid="backtest-panel" className="stage-surface rounded-xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <FlaskConical className="h-4 w-4 text-sky-400" aria-hidden="true" />
              <h3 className="text-[15px] font-semibold text-[#eef1f6]">Deterministic Walk-Forward Backtester</h3>
              <span className="rounded-full border border-sky-400/30 bg-sky-400/10 px-2 py-0.5 font-mono text-[10px] text-sky-300">
                Gate V5.1 · Zero LLM Replay
              </span>
            </div>
            <p className="mt-1 font-mono text-[11px] text-[#8490a6]">
              {backtestStatus?.feature_snapshot_count ?? 0} feature snapshots · {backtestStatus?.resolved_ledger_count ?? 0}{' '}
              ledger resolutions · Purged chronological 60/40 split
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <label className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[#b6c0d2]">
              <input
                type="checkbox"
                checked={btFetchCandles}
                onChange={(e) => setBtFetchCandles(e.target.checked)}
                className="accent-emerald-400"
              />
              <span>Fetch 14d HL Candles</span>
            </label>
            <select
              aria-label="Minimum score threshold"
              value={btMinScore}
              onChange={(e) => setBtMinScore(Number(e.target.value))}
              className="rounded-lg border border-white/[0.10] bg-[#06080d] px-2.5 py-1.5 font-mono text-[11.5px] text-[#eef1f6]"
            >
              <option value={65}>Min Score 65</option>
              <option value={70}>Min Score 70</option>
              <option value={75}>Min Score 75</option>
              <option value={80}>Min Score 80</option>
            </select>
            <button
              type="button"
              data-testid="btn-run-backtest"
              disabled={btBusy}
              onClick={() => void handleRunBacktest()}
              className="btn-primary-luminous inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] disabled:opacity-60"
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{btBusy ? 'Running…' : 'Run Backtest'}</span>
            </button>
          </div>
        </div>

        {btError ? (
          <p className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[12px] text-rose-300">
            {btError}
          </p>
        ) : null}

        {report ? (
          <div className="mt-4 space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <div className="surface-well rounded-lg p-3.5 font-mono text-[12px]">
                <p className="text-[10.5px] uppercase text-[#8490a6]">In-Sample Train (Purged)</p>
                <p className="mt-1 text-[16px] font-semibold text-[#eef1f6]">
                  {fmtSignedPct(report.train_calibrated_metrics.avg_exec_return_pct)} avg
                </p>
                <p className="mt-0.5 text-[11px] text-[#8490a6]">
                  n={report.train_calibrated_metrics.n_trades} · Win {report.train_calibrated_metrics.win_rate_pct}% · PF{' '}
                  {report.train_calibrated_metrics.profit_factor ?? '—'} · DD {report.train_calibrated_metrics.max_drawdown_pct}%
                </p>
              </div>
              <div className="surface-well rounded-lg p-3.5 font-mono text-[12px]">
                <p className="text-[10.5px] uppercase text-[#8490a6]">Out-of-Sample Baseline</p>
                <p className="mt-1 text-[16px] font-semibold text-[#eef1f6]">
                  {fmtSignedPct(report.oos_baseline_metrics.avg_exec_return_pct)} avg
                </p>
                <p className="mt-0.5 text-[11px] text-[#8490a6]">
                  n={report.oos_baseline_metrics.n_trades} · Win {report.oos_baseline_metrics.win_rate_pct}% · PF{' '}
                  {report.oos_baseline_metrics.profit_factor ?? '—'} · Sharpe {report.oos_baseline_metrics.sharpe_proxy}
                </p>
              </div>
              <div className="surface-well rounded-lg border-emerald-400/25 p-3.5 font-mono text-[12px]">
                <p className="text-[10.5px] uppercase text-emerald-400">Out-of-Sample Calibrated</p>
                <p className="mt-1 text-[16px] font-semibold text-emerald-300">
                  {fmtSignedPct(report.oos_calibrated_metrics.avg_exec_return_pct)} avg{' '}
                  <span className="text-[11px] text-[#8490a6]">({fmtSignedPct(report.oos_return_delta_pct)} Δ)</span>
                </p>
                <p className="mt-0.5 text-[11px] text-[#8490a6]">
                  n={report.oos_calibrated_metrics.n_trades} · Win {report.oos_calibrated_metrics.win_rate_pct}% · PF{' '}
                  {report.oos_calibrated_metrics.profit_factor ?? '—'} · Source: {report.data_source}
                </p>
              </div>
            </div>

            {report.feature_ics.length > 0 ? (
              <div className="overflow-x-auto rounded-lg border border-white/[0.07] bg-[#06080d]">
                <table className="w-full min-w-[520px] text-left font-mono text-[11.5px]">
                  <thead className="border-b border-white/[0.06] text-[10px] uppercase text-[#8490a6]">
                    <tr>
                      <th className="px-3.5 py-2">Feature</th>
                      <th className="px-3 py-2">Sample N</th>
                      <th className="px-3 py-2">Spearman IC</th>
                      <th className="px-3 py-2">Top-Half Avg</th>
                      <th className="px-3 py-2">Bottom-Half Avg</th>
                      <th className="px-3.5 py-2">Spread</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.05]">
                    {report.feature_ics.map((ic) => (
                      <tr key={ic.feature_name}>
                        <td className="px-3.5 py-2 text-[#eef1f6]">{ic.feature_name}</td>
                        <td className="px-3 py-2 text-[#8490a6]">{ic.sample_n}</td>
                        <td className={`px-3 py-2 ${pnlTextColor(ic.spearman_ic)}`}>
                          {ic.spearman_ic}
                        </td>
                        <td className="px-3 py-2 text-[#eef1f6]">{fmtSignedPct(ic.top_half_avg_return_pct)}</td>
                        <td className="px-3 py-2 text-[#8490a6]">{fmtSignedPct(ic.bottom_half_avg_return_pct)}</td>
                        <td className={`px-3.5 py-2 ${pnlTextColor(ic.monotonic_spread_pct)}`}>
                          {fmtSignedPct(ic.monotonic_spread_pct)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </div>
        ) : (
          <p className="mt-3 font-mono text-[12px] text-[#8490a6]">
            No backtest run persisted yet. Click <strong className="text-[#eef1f6]">Run Backtest</strong> to calibrate
            scorer weights on purged training data and evaluate strictly out-of-sample with zero LLM replay.
          </p>
        )}
      </div>

      {/* Trade Journal Table */}
      <div className="surface-obsidian overflow-hidden rounded-xl">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] px-5 py-3.5">
          <div className="flex items-center gap-3">
            <h3 className="text-[15px] font-semibold text-[#eef1f6]">Trade Journal ({filteredTrades.length})</h3>
            <div className="flex rounded-md border border-white/[0.08] bg-[#06080d] p-0.5 font-mono text-[11px]">
              {(['ALL', 'OPEN', 'CLOSED'] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setJournalFilter(f)}
                  className={`rounded px-2 py-0.5 ${journalFilter === f ? 'bg-white/[0.12] text-[#eef1f6]' : 'text-[#8490a6]'}`}
                >
                  {f}
                </button>
              ))}
            </div>
          </div>
          <button
            type="button"
            onClick={() => void onSyncAutoPaper()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-3 py-1.5 text-[12px] font-medium text-emerald-300 hover:bg-emerald-400/20"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Auto-Paper Sync</span>
          </button>
        </div>

        <div className="overflow-x-auto">
          <table data-testid="trade-journal-table" className="w-full min-w-[760px] text-left text-[12.5px]">
            <thead className="border-b border-white/[0.06] font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">
              <tr>
                <th className="px-5 py-2.5">Asset</th>
                <th className="px-3 py-2.5">Mode / Status</th>
                <th className="px-3 py-2.5">Entry</th>
                <th className="px-3 py-2.5">Mark / Exit</th>
                <th className="px-3 py-2.5">Stop / TP</th>
                <th className="px-3 py-2.5">PnL (USD / %)</th>
                <th className="px-5 py-2.5 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05] font-mono">
              {filteredTrades.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-6 text-center text-[#8490a6]">
                    No trades in this filter yet.
                  </td>
                </tr>
              ) : (
                filteredTrades.map((t) => {
                  const isOpen = t.status === 'OPEN';
                  const pnlUsd = isOpen ? t.unrealized_pnl_usd : t.realized_pnl_usd;
                  const pnlPct = isOpen ? t.unrealized_pnl_pct : t.realized_pnl_pct;
                  return (
                    <tr key={t.trade_id} className="hover:bg-white/[0.02]">
                      <td className="px-5 py-2.5 font-semibold text-[#eef1f6]">
                        {t.asset_symbol}{' '}
                        <span
                          className={`ml-1 rounded px-1.5 py-0.5 text-[10px] ${
                            isShortDir(t.direction) ? 'bg-rose-500/15 text-rose-300' : 'bg-emerald-500/15 text-emerald-300'
                          }`}
                        >
                          {isShortDir(t.direction) ? 'SHORT' : 'LONG'}
                        </span>
                      </td>
                      <td className="px-3 py-2.5 text-[11px]">
                        <span className={isOpen ? 'text-sky-300' : 'text-[#8490a6]'}>{t.status}</span>
                        {t.trade_mode === 'paper_auto' ? (
                          <span className="ml-1.5 rounded border border-white/[0.10] px-1 text-[9.5px] text-[#8490a6]">
                            AUTO
                          </span>
                        ) : null}
                        {t.tp1_hit_at_utc ? (
                          <span className="ml-1.5 rounded bg-emerald-400/15 px-1 text-[9.5px] text-emerald-300">
                            TP1
                          </span>
                        ) : null}
                        {isOpen && t.stop_ratchet_stage === 'TRAILING' ? (
                          <span className="ml-1.5 rounded border border-emerald-400/35 bg-emerald-500/15 px-1 text-[9.5px] font-semibold text-emerald-300">
                            TRAILING
                          </span>
                        ) : isOpen && t.stop_ratchet_stage === 'BREAKEVEN' ? (
                          <span className="ml-1.5 rounded border border-amber-400/35 bg-amber-400/15 px-1 text-[9.5px] font-semibold text-amber-300">
                            BE LOCKED
                          </span>
                        ) : null}
                        {!isOpen && t.exit_reason === 'TRAILING_STOP_PROFIT' ? (
                          <span className="ml-1.5 rounded bg-emerald-400/15 px-1 text-[9.5px] text-emerald-300">
                            TRAIL WIN
                          </span>
                        ) : !isOpen && (t.exit_reason === 'BREAKEVEN_STOP' || t.exit_reason === 'TP1_THEN_BREAKEVEN') ? (
                          <span className="ml-1.5 rounded bg-amber-400/15 px-1 text-[9.5px] text-amber-300">
                            BE EXIT
                          </span>
                        ) : null}
                      </td>
                      <td className="px-3 py-2.5 tabular-nums text-[#eef1f6]">{fmtPrice(t.entry_price_usd)}</td>
                      <td className="px-3 py-2.5 tabular-nums text-[#b6c0d2]">
                        {fmtPrice(isOpen ? t.live_price_usd : t.exit_price_usd)}
                      </td>
                      <td className="px-3 py-2.5 text-[11px] text-[#8490a6]">
                        {fmtPrice(t.invalidation_price_usd)} / {fmtPrice(t.target_price_usd)}
                      </td>
                      <td className={`px-3 py-2.5 font-semibold tabular-nums ${pnlTextColor(pnlUsd)}`}>
                        {pnlUsd ? fmtSignedUsd(pnlUsd) : '—'}{' '}
                        <span className="text-[11px] font-normal text-[#8490a6]">
                          ({pnlPct ? fmtSignedPct(pnlPct) : '—'})
                        </span>
                      </td>
                      <td className="px-5 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          {isOpen ? (
                            <button
                              type="button"
                              onClick={() => void onCloseTrade(t.trade_id)}
                              className="rounded border border-white/[0.12] px-2 py-0.5 text-[11px] text-[#eef1f6] hover:border-emerald-400/40"
                            >
                              Close
                            </button>
                          ) : null}
                          <button
                            type="button"
                            onClick={() => void onDeleteTrade(t.trade_id)}
                            aria-label={`Delete trade ${t.trade_id}`}
                            className="rounded p-1 text-[#8490a6] hover:bg-rose-500/15 hover:text-rose-300"
                          >
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* System Controls: Watchdog, Resolution Grader & Shadow Ratchet */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="surface-obsidian rounded-xl p-5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-emerald-400" aria-hidden="true" />
              <h3 className="text-[14px] font-semibold text-[#eef1f6]">Worker &amp; Watchdog Operations</h3>
            </div>
            <span className="font-mono text-[11px] text-[#8490a6]">
              {workerHealth?.external_worker_mode ? 'External crux-worker' : watchdog?.running ? 'Running' : 'Idle'}
            </span>
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2.5 font-mono text-[11.5px]">
            <div className="surface-well rounded-lg p-3">
              <span className="block text-[10px] uppercase text-[#8490a6]">HL WebSocket</span>
              <span className={workerHealth?.worker_detail?.ws?.connected ? 'text-emerald-400' : 'text-[#b6c0d2]'}>
                {workerHealth?.worker_detail?.ws?.connected
                  ? `Connected (${workerHealth.worker_detail.ws.messages_received ?? 0} msgs)`
                  : 'Standby'}
              </span>
            </div>
            <div className="surface-well rounded-lg p-3">
              <span className="block text-[10px] uppercase text-[#8490a6]">Zero-LLM Filter Rate</span>
              <span className="text-[#eef1f6]">{overview?.watchdog.zero_llm_filter_pct ?? 100}%</span>
            </div>
          </div>
          <div className="mt-3.5 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={sysBusy !== null}
              onClick={async () => {
                setSysBusy('resolve');
                try {
                  const r = await apiFetch<{ checked: number; opportunities_graded: number }>(
                    '/api/actions/resolve?dry_run=true',
                    { method: 'POST' }
                  );
                  setSysMsg({
                    text: `Dry-run grader checked ${r.checked} forecasts, ${r.opportunities_graded} opportunities ready.`,
                    ok: true,
                  });
                } catch (e) {
                  setSysMsg({ text: e instanceof Error ? e.message : 'Resolve failed', ok: false });
                } finally {
                  setSysBusy(null);
                }
              }}
              className="rounded-lg border border-white/[0.12] bg-[#111622] px-3 py-1.5 text-[12px] text-[#eef1f6] hover:border-sky-400/40"
            >
              {sysBusy === 'resolve' ? 'Checking…' : 'Grade Due Setups (Dry Run)'}
            </button>
            <button
              type="button"
              onClick={() => void onRefreshAll()}
              className="rounded-lg border border-white/[0.12] bg-[#0c1018] px-3 py-1.5 text-[12px] text-[#b6c0d2] hover:text-[#eef1f6]"
            >
              Refresh Telemetry
            </button>
          </div>
        </div>

        <div className="surface-obsidian rounded-xl p-5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-sky-400" aria-hidden="true" />
              <h3 className="text-[14px] font-semibold text-[#eef1f6]">Shadow Ratchet Playbook Evolver</h3>
            </div>
            <span className="font-mono text-[11px] text-[#8490a6]">
              Trials: {overview?.ratchet.n_trials_cumulative ?? 0}
            </span>
          </div>
          <p className="mt-2 text-[12.5px] text-[#8490a6]">
            Propose statistically gated playbook candidates (requires N_eff ≥ 30, BSS uplift, Benjamini-Hochberg FDR).
          </p>
          <div className="mt-3.5 flex flex-wrap gap-2">
            <button
              type="button"
              id="btn-propose-shadow"
              disabled={sysBusy !== null}
              onClick={async () => {
                setSysBusy('propose');
                try {
                  await apiFetch('/api/actions/ratchet/propose', { method: 'POST', body: JSON.stringify({}) });
                  setSysMsg({ text: 'Proposed new Shadow Ratchet playbook candidate.', ok: true });
                  await onRefreshAll();
                } catch (e) {
                  setSysMsg({ text: e instanceof Error ? e.message : 'Propose failed', ok: false });
                } finally {
                  setSysBusy(null);
                }
              }}
              className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-3 py-1.5 text-[12px] font-medium text-emerald-300 hover:bg-emerald-400/20"
            >
              Propose Shadow Candidate
            </button>
            <button
              type="button"
              id="btn-draft-postmortem"
              disabled={sysBusy !== null}
              onClick={async () => {
                setSysBusy('postmortem');
                try {
                  await apiFetch('/api/actions/ratchet/postmortem', { method: 'POST' });
                  setSysMsg({ text: 'Drafted meta post-mortem PR summary.', ok: true });
                } catch (e) {
                  setSysMsg({ text: e instanceof Error ? e.message : 'Post-mortem failed', ok: false });
                } finally {
                  setSysBusy(null);
                }
              }}
              className="rounded-lg border border-white/[0.12] bg-[#0c1018] px-3 py-1.5 text-[12px] text-[#b6c0d2] hover:text-[#eef1f6]"
            >
              Draft Meta Post-Mortem
            </button>
          </div>
          {sysMsg ? (
            <p
              className={`mt-3 flex items-center gap-1.5 font-mono text-[11.5px] ${
                sysMsg.ok ? 'text-emerald-300' : 'text-rose-300'
              }`}
            >
              {sysMsg.ok ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              ) : (
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              )}
              <span>{sysMsg.text}</span>
            </p>
          ) : null}
          {watchdog?.last_run_utc ? (
            <p className="mt-2 font-mono text-[10.5px] text-[#6b768c]">Last watchdog sweep {timeAgo(watchdog.last_run_utc)}</p>
          ) : null}
        </div>
      </div>
    </section>
  );
}
