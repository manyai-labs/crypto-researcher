import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch, useLiveSocket } from './api';
import { AddProtocolDrawer, AlphaHudDrawer, ProofDrawer } from './components/Drawers';
import { Topbar } from './components/Topbar';
import { PaperArenaSurface } from './surfaces/PaperArenaSurface';
import { PortfolioRiskSurface } from './surfaces/PortfolioRiskSurface';
import { ProofStrategyLabSurface } from './surfaces/ProofStrategyLabSurface';
import { TradeDeskSurface } from './surfaces/TradeDeskSurface';
import type {
  CockpitSurface,
  EnginePerformanceResponse,
  EvidenceReceiptItem,
  JournalResponse,
  JournalSummary,
  OpportunitiesResponse,
  OverviewData,
  ProtocolItem,
  WatchdogStatusResponse,
  WorkerHealth,
  WsLiveTick,
} from './types';

export function CockpitApp() {
  const [surface, setSurface] = useState<CockpitSurface>('trade');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [workerHealth, setWorkerHealth] = useState<WorkerHealth | null>(null);
  const [opps, setOpps] = useState<OpportunitiesResponse | null>(null);
  const [journal, setJournal] = useState<JournalResponse | null>(null);
  const [enginePerf, setEnginePerf] = useState<EnginePerformanceResponse | null>(null);
  const [watchdog, setWatchdog] = useState<WatchdogStatusResponse | null>(null);
  const [protocols, setProtocols] = useState<ProtocolItem[]>([]);
  const [liveMarks, setLiveMarks] = useState<Record<string, string>>({});

  // Drawers & cross-surface deep links
  const [hudOpen, setHudOpen] = useState(false);
  const [addProtoOpen, setAddProtoOpen] = useState(false);
  const [proofState, setProofState] = useState<{
    open: boolean;
    receiptId: string | null;
    receipt: EvidenceReceiptItem | null;
  }>({ open: false, receiptId: null, receipt: null });
  const [focusedProtocolSlug, setFocusedProtocolSlug] = useState<string | null>(null);

  const [scanning, setScanning] = useState(false);
  const [syncingPaper, setSyncingPaper] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const lastJournalServerTsMsRef = useRef<number>(0);
  const prevOpenIdsRef = useRef<Set<string>>(new Set());

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 4500);
  }, []);

  const refreshJournal = useCallback(async () => {
    try {
      const j = await apiFetch<JournalResponse>('/api/journal?status=ALL&live_prices=true');
      const serverTs = j.as_of_utc ? Date.parse(j.as_of_utc) : Number.NaN;
      if (Number.isFinite(serverTs)) {
        lastJournalServerTsMsRef.current = serverTs;
      }
      prevOpenIdsRef.current = new Set(j.trades.filter((t) => t.status === 'OPEN').map((t) => t.trade_id));
      setJournal(j);
    } catch {
      // readonly mode omits private journal
    }
  }, []);

  const refreshProtocols = useCallback(async () => {
    try {
      const p = await apiFetch<ProtocolItem[]>('/api/protocols');
      setProtocols(p);
    } catch {}
  }, []);

  const refreshAll = useCallback(async () => {
    const [ovRes, oppsRes, perfRes, wdRes, wkRes] = await Promise.allSettled([
      apiFetch<OverviewData>('/api/overview'),
      apiFetch<OpportunitiesResponse>('/api/opportunities?limit=50'),
      apiFetch<EnginePerformanceResponse>('/api/engine-performance'),
      apiFetch<WatchdogStatusResponse>('/api/watchdog/status'),
      apiFetch<WorkerHealth>('/api/worker/health'),
    ]);
    if (ovRes.status === 'fulfilled') setOverview(ovRes.value);
    if (oppsRes.status === 'fulfilled') setOpps(oppsRes.value);
    if (perfRes.status === 'fulfilled') setEnginePerf(perfRes.value);
    if (wdRes.status === 'fulfilled') setWatchdog(wdRes.value);
    if (wkRes.status === 'fulfilled') setWorkerHealth(wkRes.value);
    await Promise.all([refreshJournal(), refreshProtocols()]);
  }, [refreshJournal, refreshProtocols]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  // Real-time /ws/live tick integration -> live marks, Alpha HUD PnL, open trades & worker pulse
  const handleWsTick = useCallback((tick: WsLiveTick) => {
    if (tick.marks) {
      setLiveMarks((prev) => ({ ...prev, ...tick.marks }));
    }
    if (tick.worker) {
      setWorkerHealth((prev) => ({
        backend: tick.worker!.backend,
        external_worker_mode: prev?.external_worker_mode ?? false,
        in_process_watchdog_running: prev?.in_process_watchdog_running ?? false,
        worker_alive: tick.worker!.worker_alive,
        heartbeat_utc: tick.ts_utc,
        heartbeat_age_sec: tick.worker!.heartbeat_age_sec,
        worker_detail: {
          ...(prev?.worker_detail ?? {}),
          ws: {
            ...(prev?.worker_detail?.ws ?? {}),
            connected: tick.worker!.ws_connected,
          },
        },
      }));
    }
    if (!tick.private_journal_redacted && tick.journal_summary) {
      // Server-to-server timestamp comparison prevents client clock skew from dropping ticks
      const tickMs = Date.parse(tick.ts_utc);
      if (Number.isFinite(tickMs) && lastJournalServerTsMsRef.current > 0 && tickMs < lastJournalServerTsMsRef.current) {
        return;
      }
      // Detect trades closed server-side (Stop/TP trigger) so closed history stays in sync
      let needsFullRefresh = false;
      if (tick.open_trades) {
        const nextOpenIds = new Set(tick.open_trades.map((t) => t.trade_id));
        for (const prevId of prevOpenIdsRef.current) {
          if (!nextOpenIds.has(prevId)) {
            needsFullRefresh = true;
            break;
          }
        }
        prevOpenIdsRef.current = nextOpenIds;
      }
      setJournal((prev) => {
        const nextSummary: JournalSummary = tick.journal_summary!;
        // Guard against an empty-marks worker boot tick clobbering live unrealized PnL
        if (
          prev &&
          (tick.marks_total ?? 0) === 0 &&
          nextSummary.total_unrealized_pnl_usd === null &&
          prev.summary.total_unrealized_pnl_usd !== null
        ) {
          return prev;
        }
        if (!prev) {
          return {
            as_of_utc: tick.ts_utc,
            trades: tick.open_trades ?? [],
            summary: nextSummary,
          };
        }
        const closed = prev.trades.filter((t) => t.status !== 'OPEN');
        const mergedOpen = tick.open_trades ?? prev.trades.filter((t) => t.status === 'OPEN');
        return {
          ...prev,
          as_of_utc: tick.ts_utc,
          summary: nextSummary,
          trades: [...mergedOpen, ...closed],
        };
      });
      if (needsFullRefresh) {
        void refreshJournal();
      }
    }
  }, [refreshJournal]);

  const { connected: wsConnected } = useLiveSocket(handleWsTick);

  const openTrades = (journal?.trades ?? []).filter((t) => t.status === 'OPEN');

  const handleRunScan = async () => {
    setScanning(true);
    try {
      const r = await apiFetch<{ total_setups: number; locked_new_count: number }>(
        '/api/actions/scan?notify=false&use_llm=true',
        { method: 'POST' }
      );
      showToast(`Scan complete: ${r.total_setups} setups scored (${r.locked_new_count} newly locked).`);
      await refreshAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Scan failed');
    } finally {
      setScanning(false);
    }
  };

  const handleSyncAutoPaper = async () => {
    setSyncingPaper(true);
    try {
      const r = await apiFetch<{ opened_count: number }>('/api/journal/auto-paper', { method: 'POST' });
      showToast(
        r.opened_count > 0
          ? `Auto-Paper opened ${r.opened_count} new position${r.opened_count > 1 ? 's' : ''}.`
          : 'Auto-Paper is already up to date.'
      );
      await refreshJournal();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Auto-Paper sync failed');
    } finally {
      setSyncingPaper(false);
    }
  };

  const handleCloseTrade = async (tradeId: string) => {
    try {
      await apiFetch(`/api/journal/${encodeURIComponent(tradeId)}/close`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      await refreshJournal();
      showToast('Position closed and realized PnL booked.');
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Close failed');
    }
  };

  const handleDeleteTrade = async (tradeId: string) => {
    try {
      await apiFetch(`/api/journal/${encodeURIComponent(tradeId)}`, { method: 'DELETE' });
      await refreshJournal();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Delete failed');
    }
  };

  const handleLogout = async () => {
    try {
      await apiFetch('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.assign('/login');
    }
  };

  return (
    <div className="min-h-screen bg-[#06080d] text-[#eef1f6]">
      <Topbar
        activeSurface={surface}
        onSelectSurface={setSurface}
        wsConnected={wsConnected}
        workerHealth={workerHealth}
        journalSummary={journal?.summary ?? null}
        authEnabled={Boolean(overview?.auth_enabled)}
        scanning={scanning}
        onOpenAlphaHud={() => setHudOpen(true)}
        onRunScan={() => void handleRunScan()}
        onLogout={() => void handleLogout()}
      />

      {toast ? (
        <div
          role="status"
          className="fixed bottom-4 right-4 z-50 max-w-sm rounded-lg border border-emerald-400/35 bg-[#0c1018]/95 px-4 py-2.5 font-mono text-[12px] text-emerald-200 shadow-2xl backdrop-blur-md"
        >
          {toast}
        </div>
      ) : null}

      <main className="mx-auto max-w-[1480px] px-3 py-5 sm:px-5 lg:py-6">
        {surface === 'trade' ? (
          <TradeDeskSurface
            opps={opps}
            journalSummary={journal?.summary ?? null}
            openTrades={openTrades}
            liveMarks={liveMarks}
            onOpenAlphaHud={() => setHudOpen(true)}
            onInspectReceipt={(rid) => setProofState({ open: true, receiptId: rid, receipt: null })}
            onInspectProtocol={(slug) => {
              setFocusedProtocolSlug(slug);
              setSurface('portfolio');
            }}
            onTradeLogged={refreshJournal}
          />
        ) : null}

        {surface === 'portfolio' ? (
          <PortfolioRiskSurface
            protocols={protocols}
            initialProtocolSlug={focusedProtocolSlug}
            onInspectReceipt={(rid, obj) => setProofState({ open: true, receiptId: rid, receipt: obj ?? null })}
            onOpenAddProtocol={() => setAddProtoOpen(true)}
            onRefreshProtocols={refreshProtocols}
          />
        ) : null}

        {surface === 'lab' ? (
          <ProofStrategyLabSurface
            overview={overview}
            workerHealth={workerHealth}
            enginePerf={enginePerf}
            journal={journal}
            watchdog={watchdog}
            onRefreshAll={refreshAll}
            onSyncAutoPaper={handleSyncAutoPaper}
            onCloseTrade={handleCloseTrade}
            onDeleteTrade={handleDeleteTrade}
          />
        ) : null}

        {surface === 'arena' ? <PaperArenaSurface onToast={showToast} /> : null}
      </main>

      <AlphaHudDrawer
        open={hudOpen}
        onClose={() => setHudOpen(false)}
        summary={journal?.summary ?? null}
        openTrades={openTrades}
        enginePerf={enginePerf}
        watchdog={watchdog}
        onSyncAutoPaper={handleSyncAutoPaper}
        onCloseTrade={handleCloseTrade}
        syncingPaper={syncingPaper}
      />

      <ProofDrawer
        open={proofState.open}
        receipt={proofState.receipt}
        receiptIdFallback={proofState.receiptId}
        onClose={() => setProofState({ open: false, receiptId: null, receipt: null })}
      />

      <AddProtocolDrawer
        open={addProtoOpen}
        onClose={() => setAddProtoOpen(false)}
        onAdded={(slug) => {
          void refreshProtocols();
          setFocusedProtocolSlug(slug);
          showToast(`Registered ${slug} in canonical registry.`);
        }}
      />
    </div>
  );
}
