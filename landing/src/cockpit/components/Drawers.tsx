import { useEffect, useRef, useState } from 'react';
import { CheckCircle2, FileCheck2, Plus, RefreshCw, ShieldCheck, X } from 'lucide-react';
import { apiFetch, fmtPrice, fmtSignedPct, fmtSignedUsd, fmtUsd, isShortDir, pnlTextColor, timeAgo } from '../api';
import type {
  EnginePerformanceResponse,
  EvidenceReceiptItem,
  JournalSummary,
  JournalTrade,
  WatchdogStatusResponse,
} from '../types';

function useDrawerDialogA11y(open: boolean, onClose: () => void, panelRef: React.RefObject<HTMLElement | null>) {
  const prevFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) return;
    prevFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const panel = panelRef.current;
    const focusables = panel
      ? Array.from(
          panel.querySelectorAll<HTMLElement>(
            'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
          )
        )
      : [];
    focusables[0]?.focus();

    const handler = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        onClose();
        return;
      }
      if (ev.key === 'Tab' && focusables.length > 1) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener('keydown', handler);
    return () => {
      window.removeEventListener('keydown', handler);
      prevFocusRef.current?.focus();
    };
  }, [open, onClose, panelRef]);
}

export function AlphaHudDrawer({
  open,
  onClose,
  summary,
  openTrades,
  enginePerf,
  watchdog,
  onSyncAutoPaper,
  onCloseTrade,
  syncingPaper,
}: {
  open: boolean;
  onClose: () => void;
  summary: JournalSummary | null;
  openTrades: JournalTrade[];
  enginePerf: EnginePerformanceResponse | null;
  watchdog: WatchdogStatusResponse | null;
  onSyncAutoPaper: () => Promise<void>;
  onCloseTrade: (tradeId: string) => Promise<void>;
  syncingPaper: boolean;
}) {
  const panelRef = useRef<HTMLElement | null>(null);
  useDrawerDialogA11y(open, onClose, panelRef);
  const [closingId, setClosingId] = useState<string | null>(null);

  const totalCombined =
    summary?.total_pnl_usd ?? summary?.total_combined_pnl_usd ?? summary?.total_unrealized_pnl_usd ?? null;
  const realized = summary?.total_realized_pnl_usd ?? null;
  const openPnl = summary?.total_unrealized_pnl_usd ?? null;

  return (
    <div
      data-testid="alpha-hud-drawer"
      aria-hidden={open ? 'false' : 'true'}
      className={[
        'fixed inset-0 z-50 transition-opacity duration-150',
        open ? 'open visible pointer-events-auto opacity-100' : 'invisible pointer-events-none opacity-0',
      ].join(' ')}
    >
      <div className="absolute inset-0 z-0 bg-black/65 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Live Alpha HUD"
        className={[
          'crux-scroll absolute right-0 top-0 z-10 flex h-full w-full max-w-[460px] flex-col overflow-y-auto border-l border-white/[0.12] bg-[#080b12] p-5 shadow-2xl transition-transform duration-150',
          open ? 'translate-x-0' : 'translate-x-3',
        ].join(' ')}
      >
        <div className="flex items-center justify-between border-b border-white/[0.08] pb-3.5">
          <div>
            <p className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-emerald-400">Live Alpha HUD</p>
            <h2 className="text-[17px] font-semibold text-[#eef1f6]">Total PnL &amp; Active Positions</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Alpha HUD"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.10] bg-[#0c1018] text-[#b6c0d2] hover:border-white/[0.22] hover:text-white"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        {/* Total / Realized / Open PnL Trio */}
        <div className="mt-4 grid grid-cols-3 gap-2.5">
          <div className="surface-obsidian rounded-lg p-3">
            <p className="font-mono text-[10px] uppercase tracking-wider text-[#8490a6]">Total Net</p>
            <p data-testid="hud-total-pnl" className={`mt-1 font-mono text-[15px] font-semibold tabular-nums ${pnlTextColor(totalCombined)}`}>
              {totalCombined !== null ? fmtSignedUsd(totalCombined) : '—'}
            </p>
          </div>
          <div className="surface-obsidian rounded-lg p-3">
            <p className="font-mono text-[10px] uppercase tracking-wider text-[#8490a6]">Realized</p>
            <p data-testid="hud-realized-pnl" className={`mt-1 font-mono text-[15px] font-semibold tabular-nums ${pnlTextColor(realized)}`}>
              {realized !== null ? fmtSignedUsd(realized) : '—'}
            </p>
          </div>
          <div className="surface-obsidian rounded-lg p-3">
            <p className="font-mono text-[10px] uppercase tracking-wider text-[#8490a6]">Open Live</p>
            <p data-testid="hud-open-pnl" className={`mt-1 font-mono text-[15px] font-semibold tabular-nums ${pnlTextColor(openPnl)}`}>
              {openPnl !== null ? fmtSignedUsd(openPnl) : '—'}
            </p>
          </div>
        </div>

        {/* Open Trades Header + Auto-Paper Sync */}
        <div className="mt-5 flex items-center justify-between">
          <h3 className="text-[13px] font-semibold text-[#eef1f6]">
            Open Positions ({openTrades.length})
          </h3>
          <button
            type="button"
            data-testid="btn-sync-paper"
            onClick={() => void onSyncAutoPaper()}
            disabled={syncingPaper}
            className="inline-flex items-center gap-1.5 rounded-md border border-emerald-400/30 bg-emerald-400/10 px-2.5 py-1 text-[11.5px] font-medium text-emerald-300 transition-colors hover:bg-emerald-400/20 disabled:opacity-60"
          >
            <RefreshCw className={`h-3 w-3 ${syncingPaper ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>{syncingPaper ? 'Syncing…' : 'Auto-Paper Sync'}</span>
          </button>
        </div>

        <div id="hud-journal-body" className="mt-2.5 space-y-2">
          {openTrades.length === 0 ? (
            <div className="surface-well rounded-lg p-4 text-center text-[12.5px] text-[#8490a6]">
              No open positions yet. Click <span className="text-[#eef1f6]">+ I Took This</span> on any setup or run{' '}
              <span className="text-emerald-300">Auto-Paper Sync</span>.
            </div>
          ) : (
            openTrades.map((t) => {
              const short = isShortDir(t.direction);
              return (
                <div key={t.trade_id} className="surface-well rounded-lg p-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[13px] font-semibold text-[#eef1f6]">{t.asset_symbol}</span>
                      <span
                        className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                          short ? 'bg-rose-500/15 text-rose-300' : 'bg-emerald-500/15 text-emerald-300'
                        }`}
                      >
                        {short ? 'SHORT' : 'LONG'}
                      </span>
                      {t.trade_mode === 'paper_auto' ? (
                        <span className="rounded border border-sky-400/25 bg-sky-400/10 px-1.5 py-0.5 font-mono text-[9.5px] text-sky-300">
                          AUTO PAPER
                        </span>
                      ) : null}
                      {t.tp1_hit_at_utc ? (
                        <span className="rounded border border-emerald-400/25 bg-emerald-400/10 px-1.5 py-0.5 font-mono text-[9.5px] text-emerald-300">
                          TP1 BOOKED
                        </span>
                      ) : null}
                      {t.stop_ratchet_stage === 'TRAILING' ? (
                        <span className="rounded border border-emerald-400/35 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-emerald-300">
                          TRAILING
                        </span>
                      ) : t.stop_ratchet_stage === 'BREAKEVEN' ? (
                        <span className="rounded border border-amber-400/35 bg-amber-400/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-amber-300">
                          BE LOCKED
                        </span>
                      ) : null}
                    </div>
                    <div className="text-right font-mono text-[12px] font-semibold tabular-nums">
                      <span className={pnlTextColor(t.unrealized_pnl_usd)}>
                        {t.unrealized_pnl_usd ? fmtSignedUsd(t.unrealized_pnl_usd) : '—'}
                      </span>
                      {t.unrealized_pnl_pct ? (
                        <span className="ml-1.5 text-[10.5px] text-[#8490a6]">({fmtSignedPct(t.unrealized_pnl_pct)})</span>
                      ) : null}
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-[#8490a6]">
                    <span>
                      Entry {fmtPrice(t.entry_price_usd)} → Mark {fmtPrice(t.live_price_usd ?? t.entry_price_usd)}
                    </span>
                    <button
                      type="button"
                      disabled={closingId === t.trade_id}
                      onClick={async () => {
                        setClosingId(t.trade_id);
                        try {
                          await onCloseTrade(t.trade_id);
                        } finally {
                          setClosingId(null);
                        }
                      }}
                      className="rounded border border-white/[0.12] px-2 py-0.5 text-[10.5px] text-[#b6c0d2] hover:border-rose-400/40 hover:text-rose-300"
                    >
                      {closingId === t.trade_id ? 'Closing…' : 'Close'}
                    </button>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-3 font-mono text-[10.5px] text-[#6b768c]">
                    {t.invalidation_price_usd ? <span>Stop {fmtPrice(t.invalidation_price_usd)}</span> : null}
                    {t.tp1_price_usd ? <span>TP1 {fmtPrice(t.tp1_price_usd)}</span> : null}
                    {t.target_price_usd ? <span>{t.tp1_price_usd ? 'TP2' : 'TP'} {fmtPrice(t.target_price_usd)}</span> : null}
                    {t.size_usd ? <span>Size {fmtUsd(t.size_usd)}</span> : null}
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Engine Attribution Mini-Table */}
        <div className="mt-5 border-t border-white/[0.08] pt-4">
          <h3 className="text-[13px] font-semibold text-[#eef1f6]">Engine Attribution</h3>
          <div id="hud-engines-body" className="mt-2 space-y-1.5">
            {(enginePerf?.engines ?? []).map((eng) => (
              <div
                key={eng.engine}
                className="hud-eng-row flex items-center justify-between rounded-md border border-white/[0.06] bg-[#0c1018] px-3 py-2 font-mono text-[11.5px]"
              >
                <span className="text-[#eef1f6]">{eng.engine}</span>
                <span className="text-[#8490a6]">
                  {eng.resolved_calls}/{eng.total_calls} graded ·{' '}
                  <strong className="text-[#eef1f6]">
                    {eng.exec_win_rate_pct ?? eng.win_rate_pct ? `${eng.exec_win_rate_pct ?? eng.win_rate_pct}%` : '—'}
                  </strong>
                </span>
              </div>
            ))}
          </div>
        </div>

        {/* Watchdog Pulse */}
        <div id="hud-watchdog-meta" className="mt-4 rounded-lg border border-white/[0.07] bg-[#0c1018] p-3 font-mono text-[11px] text-[#8490a6]">
          <div className="flex items-center justify-between">
            <span>Scope: {watchdog?.scope ?? 'portfolio'}</span>
            <span className={watchdog?.worker?.worker_alive || watchdog?.running ? 'text-emerald-400' : 'text-amber-400'}>
              {watchdog?.worker?.worker_alive ? 'WORKER ALIVE' : watchdog?.running ? 'WATCHDOG ACTIVE' : 'IDLE'}
            </span>
          </div>
          <div className="mt-1 flex items-center justify-between text-[10.5px] text-[#6b768c]">
            <span>Backend: {watchdog?.worker?.backend ?? 'sqlite'}</span>
            <span>Last run: {timeAgo(watchdog?.last_run_utc)}</span>
          </div>
        </div>
      </aside>
    </div>
  );
}

export function ProofDrawer({
  open,
  receipt,
  receiptIdFallback,
  onClose,
}: {
  open: boolean;
  receipt: EvidenceReceiptItem | null;
  receiptIdFallback: string | null;
  onClose: () => void;
}) {
  const panelRef = useRef<HTMLElement | null>(null);
  useDrawerDialogA11y(open, onClose, panelRef);
  const [fetchedReceipt, setFetchedReceipt] = useState<EvidenceReceiptItem | null>(null);
  const [loadingReceipt, setLoadingReceipt] = useState(false);

  useEffect(() => {
    if (!open || receipt || !receiptIdFallback) {
      setFetchedReceipt(null);
      setLoadingReceipt(false);
      return;
    }
    const controller = new AbortController();
    setLoadingReceipt(true);
    setFetchedReceipt(null);
    apiFetch<EvidenceReceiptItem>(`/api/receipts/${encodeURIComponent(receiptIdFallback)}`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setFetchedReceipt(res);
      })
      .catch(() => {
        // receipt may live only in transient scan DB; keep fallback copy
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingReceipt(false);
      });
    return () => controller.abort();
  }, [open, receipt, receiptIdFallback]);

  const activeReceipt = receipt ?? fetchedReceipt;

  return (
    <div
      id="proof-drawer"
      data-testid="proof-drawer"
      aria-hidden={open ? 'false' : 'true'}
      className={[
        'fixed inset-0 z-50 transition-opacity duration-150',
        open ? 'open visible pointer-events-auto opacity-100' : 'invisible pointer-events-none opacity-0',
      ].join(' ')}
    >
      <div className="absolute inset-0 z-0 bg-black/65 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Cryptographic Proof Inspector"
        className={[
          'crux-scroll absolute right-0 top-0 z-10 flex h-full w-full max-w-[500px] flex-col overflow-y-auto border-l border-white/[0.12] bg-[#080b12] p-5 shadow-2xl transition-transform duration-150',
          open ? 'translate-x-0' : 'translate-x-3',
        ].join(' ')}
      >
        <div className="flex items-center justify-between border-b border-white/[0.08] pb-3.5">
          <div className="flex items-center gap-2">
            <FileCheck2 className="h-4 w-4 text-emerald-400" aria-hidden="true" />
            <div>
              <p className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-sky-400">Gate D2 Evidence Receipt</p>
              <h2 className="font-mono text-[14px] font-semibold text-[#eef1f6]">
                {activeReceipt?.receipt_id ?? receiptIdFallback ?? 'Evidence Receipt'}
              </h2>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Proof Drawer"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.10] bg-[#0c1018] text-[#b6c0d2] hover:border-white/[0.22] hover:text-white"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        {loadingReceipt ? (
          <div className="mt-6 surface-well rounded-lg p-4 font-mono text-[12px] text-[#8490a6]">
            Loading cryptographic receipt {receiptIdFallback}…
          </div>
        ) : activeReceipt ? (
          <div className="mt-4 space-y-4">
            <div className="surface-obsidian rounded-lg p-3.5 font-mono text-[11.5px] space-y-1.5">
              <div className="flex justify-between gap-2">
                <span className="text-[#8490a6]">Status</span>
                <span className={activeReceipt.status === 'VERIFIED' ? 'text-emerald-400' : 'text-amber-400'}>
                  {activeReceipt.status}
                </span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-[#8490a6]">Verifier</span>
                <span className="text-[#eef1f6]">{activeReceipt.verifier_name}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-[#8490a6]">Source</span>
                <span className="truncate text-[#eef1f6]">{activeReceipt.source_id}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-[#8490a6]">Block / Bar</span>
                <span className="text-[#eef1f6]">{activeReceipt.block_or_bar_ts}</span>
              </div>
              <div className="pt-1 border-t border-white/[0.06]">
                <span className="block text-[#8490a6]">SHA-256 Raw Payload Digest</span>
                <code className="mt-0.5 block break-all text-[10.5px] text-sky-300">{activeReceipt.raw_payload_sha256}</code>
              </div>
            </div>

            <div>
              <h3 className="mb-2 font-mono text-[11px] uppercase tracking-wider text-[#8490a6]">
                Extracted Exact-Decimal Metrics
              </h3>
              <div className="surface-well divide-y divide-white/[0.06] rounded-lg">
                {Object.entries(activeReceipt.extracted_metrics).map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between gap-3 px-3 py-2 font-mono text-[11.5px]">
                    <span className="text-[#8490a6]">{k}</span>
                    <span className="text-right text-[#eef1f6]">{v}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="mt-6 surface-well rounded-lg p-4 text-[13px] text-[#8490a6]">
            <p className="flex items-center gap-2 text-[#eef1f6]">
              <ShieldCheck className="h-4 w-4 text-sky-400" aria-hidden="true" />
              Receipt <code className="font-mono text-sky-300">{receiptIdFallback}</code>
            </p>
            <p className="mt-2 text-[12px]">
              This receipt was verified deterministically during the live scan and hashed into SQLite/PostgreSQL.
              Open the protocol&apos;s Deep Forensic view in Portfolio &amp; Risk OS to inspect all historical vault receipts.
            </p>
          </div>
        )}
      </aside>
    </div>
  );
}

export function AddProtocolDrawer({
  open,
  onClose,
  onAdded,
}: {
  open: boolean;
  onClose: () => void;
  onAdded: (slug: string) => void;
}) {
  const panelRef = useRef<HTMLElement | null>(null);
  useDrawerDialogA11y(open, onClose, panelRef);
  const [slug, setSlug] = useState('');
  const [name, setName] = useState('');
  const [chainId, setChainId] = useState('eip155:1');
  const [tokenAddress, setTokenAddress] = useState('');
  const [defillamaSlug, setDefillamaSlug] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (ev: React.FormEvent) => {
    ev.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await apiFetch('/api/protocols', {
        method: 'POST',
        body: JSON.stringify({
          slug: slug.trim().toLowerCase(),
          name: name.trim(),
          category: 'defi',
          tier: 'custom',
          chain_id: chainId,
          token_address: tokenAddress.trim(),
          defillama_slug: defillamaSlug.trim() || null,
          run_audit: false,
        }),
      });
      const addedSlug = slug.trim().toLowerCase();
      setSlug('');
      setName('');
      setTokenAddress('');
      setDefillamaSlug('');
      onAdded(addedSlug);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to add protocol');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      id="add-proto-drawer"
      data-testid="add-proto-drawer"
      aria-hidden={open ? 'false' : 'true'}
      className={[
        'fixed inset-0 z-50 transition-opacity duration-150',
        open ? 'open visible pointer-events-auto opacity-100' : 'invisible pointer-events-none opacity-0',
      ].join(' ')}
    >
      <div className="absolute inset-0 z-0 bg-black/65 backdrop-blur-xs" onClick={onClose} aria-hidden="true" />
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Register Custom Protocol"
        className={[
          'crux-scroll absolute right-0 top-0 z-10 flex h-full w-full max-w-[440px] flex-col overflow-y-auto border-l border-white/[0.12] bg-[#080b12] p-5 shadow-2xl transition-transform duration-150',
          open ? 'translate-x-0' : 'translate-x-3',
        ].join(' ')}
      >
        <div className="flex items-center justify-between border-b border-white/[0.08] pb-3.5">
          <div className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-emerald-400" aria-hidden="true" />
            <h2 className="text-[16px] font-semibold text-[#eef1f6]">Register Custom Protocol</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Register Protocol Drawer"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.10] bg-[#0c1018] text-[#b6c0d2]"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3.5">
          <div>
            <label htmlFor="add-proto-slug" className="block text-[12px] font-medium text-[#b6c0d2]">
              Slug (lowercase, hyphenated)
            </label>
            <input
              id="add-proto-slug"
              required
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              placeholder="e.g. gnosis"
              className="mt-1 w-full rounded-lg border border-white/[0.10] bg-[#0c1018] px-3 py-2 font-mono text-[13px] text-[#eef1f6]"
            />
          </div>
          <div>
            <label htmlFor="add-proto-name" className="block text-[12px] font-medium text-[#b6c0d2]">
              Display Name
            </label>
            <input
              id="add-proto-name"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Gnosis"
              className="mt-1 w-full rounded-lg border border-white/[0.10] bg-[#0c1018] px-3 py-2 text-[13px] text-[#eef1f6]"
            />
          </div>
          <div>
            <label htmlFor="add-proto-chain" className="block text-[12px] font-medium text-[#b6c0d2]">
              Chain ID
            </label>
            <select
              id="add-proto-chain"
              value={chainId}
              onChange={(e) => setChainId(e.target.value)}
              className="mt-1 w-full rounded-lg border border-white/[0.10] bg-[#0c1018] px-3 py-2 font-mono text-[13px] text-[#eef1f6]"
            >
              <option value="eip155:1">Ethereum (eip155:1)</option>
              <option value="eip155:42161">Arbitrum (eip155:42161)</option>
              <option value="eip155:10">Optimism (eip155:10)</option>
              <option value="eip155:8453">Base (eip155:8453)</option>
              <option value="solana:mainnet-beta">Solana (solana:mainnet-beta)</option>
            </select>
          </div>
          <div>
            <label htmlFor="add-proto-addr" className="block text-[12px] font-medium text-[#b6c0d2]">
              Canonical Token Contract Address
            </label>
            <input
              id="add-proto-addr"
              required
              value={tokenAddress}
              onChange={(e) => setTokenAddress(e.target.value)}
              placeholder="0x... or Solana Mint"
              className="mt-1 w-full rounded-lg border border-white/[0.10] bg-[#0c1018] px-3 py-2 font-mono text-[12.5px] text-[#eef1f6]"
            />
          </div>
          <div>
            <label htmlFor="add-proto-llama" className="block text-[12px] font-medium text-[#b6c0d2]">
              DefiLlama Slug (optional)
            </label>
            <input
              id="add-proto-llama"
              value={defillamaSlug}
              onChange={(e) => setDefillamaSlug(e.target.value)}
              placeholder="e.g. gnosis"
              className="mt-1 w-full rounded-lg border border-white/[0.10] bg-[#0c1018] px-3 py-2 font-mono text-[13px] text-[#eef1f6]"
            />
          </div>
          {error ? (
            <p className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[12px] text-rose-300">
              {error}
            </p>
          ) : null}
          <button
            type="submit"
            disabled={saving}
            className="btn-primary-luminous inline-flex w-full items-center justify-center gap-2 rounded-lg py-2.5 text-[13px] disabled:opacity-60"
          >
            <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
            <span>{saving ? 'Registering…' : 'Save to Registry'}</span>
          </button>
        </form>
      </aside>
    </div>
  );
}
