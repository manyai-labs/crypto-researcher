import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bookmark,
  FileSearch,
  GitBranch,
  Plus,
  RefreshCw,
  Scale,
  Search,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Wallet,
} from 'lucide-react';
import {
  apiFetch,
  fmtPrice,
  fmtSignedPct,
  fmtSignedUsd,
  fmtUsd,
  parseFiniteNum,
  pnlTextColor,
  shortAddr,
  timeAgo,
} from '../api';
import { CitationText } from '../components/CitationText';
import type {
  CompareMatrixResponse,
  ContagionResponse,
  EvidenceReceiptItem,
  PortfolioResponse,
  ProtocolDetail,
  ProtocolItem,
  WalletsResponse,
} from '../types';

type SubTab = 'wallets' | 'watchlist' | 'research' | 'compare';

export function PortfolioRiskSurface({
  protocols,
  initialProtocolSlug,
  onInspectReceipt,
  onOpenAddProtocol,
  onRefreshProtocols,
}: {
  protocols: ProtocolItem[];
  initialProtocolSlug: string | null;
  onInspectReceipt: (receiptId: string, receiptObj?: EvidenceReceiptItem) => void;
  onOpenAddProtocol: () => void;
  onRefreshProtocols: () => Promise<void>;
}) {
  const [subTab, setSubTab] = useState<SubTab>(initialProtocolSlug ? 'research' : 'wallets');

  // Wallet Sync state
  const [walletsData, setWalletsData] = useState<WalletsResponse | null>(null);
  const [walletLabel, setWalletLabel] = useState('');
  const [walletChain, setWalletChain] = useState<'hyperliquid' | 'evm' | 'solana'>('hyperliquid');
  const [walletAddr, setWalletAddr] = useState('');
  const [walletBusy, setWalletBusy] = useState(false);
  const [walletMsg, setWalletMsg] = useState<string | null>(null);

  // Contagion state
  const [originNode, setOriginNode] = useState('oracle:chainlink');
  const [contagion, setContagion] = useState<ContagionResponse | null>(null);
  const [contagionErr, setContagionErr] = useState<string | null>(null);

  // Watchlist & Morning Brief state
  const [portfolio, setPortfolio] = useState<PortfolioResponse | null>(null);
  const [briefPreview, setBriefPreview] = useState<string | null>(null);
  const [briefBusy, setBriefBusy] = useState(false);

  // Deep Protocol Forensics state
  const [protoSearch, setProtoSearch] = useState('');
  const [selectedSlug, setSelectedSlug] = useState(initialProtocolSlug || 'aave');
  const selectedSlugRef = useRef(selectedSlug);
  selectedSlugRef.current = selectedSlug;
  const [protoDetail, setProtoDetail] = useState<ProtocolDetail | null>(null);
  const [protoErr, setProtoErr] = useState<string | null>(null);
  const [unlockSliderM, setUnlockSliderM] = useState(5);
  const [debouncedUnlockM, setDebouncedUnlockM] = useState(5);
  const [protoReloadTick, setProtoReloadTick] = useState(0);
  const [actionBusy, setActionBusy] = useState<string | null>(null);

  // 3-Token Compare state
  const [cmpSlugs, setCmpSlugs] = useState<[string, string, string]>(['aave', 'compound', 'morpho']);
  const [compareData, setCompareData] = useState<CompareMatrixResponse | null>(null);
  const [compareErr, setCompareErr] = useState<string | null>(null);

  const walletMutationSeqRef = useRef(0);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedUnlockM(unlockSliderM), 180);
    return () => window.clearTimeout(t);
  }, [unlockSliderM]);

  useEffect(() => {
    if (initialProtocolSlug) {
      setSelectedSlug(initialProtocolSlug);
      setSubTab('research');
    }
  }, [initialProtocolSlug]);

  const loadWallets = async (signal?: AbortSignal) => {
    const seqAtStart = walletMutationSeqRef.current;
    try {
      const res = await apiFetch<WalletsResponse>('/api/wallets', { signal });
      if (!signal?.aborted && walletMutationSeqRef.current === seqAtStart) {
        setWalletsData(res);
      }
    } catch (err) {
      if (!signal?.aborted && err instanceof Error && err.name !== 'AbortError') {
        setWalletMsg(err.message);
      }
    }
  };

  const loadPortfolio = async (signal?: AbortSignal) => {
    try {
      const res = await apiFetch<PortfolioResponse>('/api/portfolio', { signal });
      if (!signal?.aborted) setPortfolio(res);
    } catch {
      // readonly or transient error
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    void loadWallets(controller.signal);
    void loadPortfolio(controller.signal);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setContagionErr(null);
    apiFetch<ContagionResponse>(`/api/contagion?origin=${encodeURIComponent(originNode)}`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setContagion(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted && err instanceof Error && err.name !== 'AbortError') {
          setContagionErr(err.message);
        }
      });
    return () => controller.abort();
  }, [originNode]);

  useEffect(() => {
    if (subTab !== 'research' || !selectedSlug) return;
    const controller = new AbortController();
    setProtoErr(null);
    apiFetch<ProtocolDetail>(
      `/api/protocols/${encodeURIComponent(selectedSlug)}?monthly_unlock_usd=${debouncedUnlockM * 1_000_000}`,
      { signal: controller.signal }
    )
      .then((res) => {
        if (!controller.signal.aborted && selectedSlugRef.current === selectedSlug) {
          setProtoDetail(res);
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted && err instanceof Error && err.name !== 'AbortError') {
          setProtoErr(err.message);
        }
      });
    return () => controller.abort();
  }, [subTab, selectedSlug, debouncedUnlockM, protoReloadTick]);

  useEffect(() => {
    if (subTab !== 'compare') return;
    const uniqueSlugs = Array.from(new Set(cmpSlugs));
    if (uniqueSlugs.length < 2) {
      setCompareErr('Select at least 2 distinct protocols to compare.');
      return;
    }
    const controller = new AbortController();
    setCompareErr(null);
    apiFetch<CompareMatrixResponse>(`/api/compare?slugs=${encodeURIComponent(uniqueSlugs.join(','))}`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setCompareData(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted && err instanceof Error && err.name !== 'AbortError') {
          setCompareErr(err.message);
        }
      });
    return () => controller.abort();
  }, [subTab, cmpSlugs]);

  const filteredProtocols = useMemo(() => {
    const q = protoSearch.trim().toLowerCase();
    if (!q) return protocols;
    return protocols.filter(
      (p) => p.name.toLowerCase().includes(q) || p.slug.toLowerCase().includes(q) || p.category.toLowerCase().includes(q)
    );
  }, [protocols, protoSearch]);

  const handleAddWallet = async (ev: React.FormEvent) => {
    ev.preventDefault();
    walletMutationSeqRef.current += 1;
    setWalletBusy(true);
    setWalletMsg(null);
    try {
      const res = await apiFetch<WalletsResponse>('/api/wallets', {
        method: 'POST',
        body: JSON.stringify({
          label: walletLabel.trim(),
          chain_type: walletChain,
          address: walletAddr.trim(),
          sync_now: true,
        }),
      });
      setWalletsData(res);
      setWalletLabel('');
      setWalletAddr('');
      if (res.sync_errors && res.sync_errors.length > 0) {
        setWalletMsg(`Saved, partial sync notice: ${res.sync_errors.join('; ')}`);
      }
    } catch (err) {
      setWalletMsg(err instanceof Error ? err.message : 'Failed to add wallet');
    } finally {
      setWalletBusy(false);
    }
  };

  const handleSyncWallets = async () => {
    walletMutationSeqRef.current += 1;
    setWalletBusy(true);
    setWalletMsg(null);
    try {
      const res = await apiFetch<WalletsResponse>('/api/wallets/sync', { method: 'POST' });
      setWalletsData(res);
      if (res.sync_errors && res.sync_errors.length > 0) {
        setWalletMsg(res.sync_errors.join('; '));
      }
    } catch (err) {
      setWalletMsg(err instanceof Error ? err.message : 'Wallet sync failed');
    } finally {
      setWalletBusy(false);
    }
  };

  const handleDeleteWallet = async (walletId: string) => {
    walletMutationSeqRef.current += 1;
    setWalletBusy(true);
    setWalletMsg(null);
    try {
      const res = await apiFetch<WalletsResponse>(`/api/wallets/${encodeURIComponent(walletId)}`, {
        method: 'DELETE',
      });
      setWalletsData(res);
    } catch (err) {
      setWalletMsg(err instanceof Error ? err.message : 'Delete failed');
    } finally {
      setWalletBusy(false);
    }
  };

  const handleTogglePin = async (slug: string, currentlyPinned: boolean) => {
    setProtoErr(null);
    try {
      if (currentlyPinned) {
        await apiFetch(`/api/portfolio/${encodeURIComponent(slug)}`, { method: 'DELETE' });
      } else {
        await apiFetch(`/api/portfolio/${encodeURIComponent(slug)}`, {
          method: 'PUT',
          body: JSON.stringify({ status: 'holding', notes: 'Pinned from Crux v3 Cockpit' }),
        });
      }
      await Promise.all([loadPortfolio(), onRefreshProtocols()]);
      if (selectedSlugRef.current === slug) {
        const refreshed = await apiFetch<ProtocolDetail>(
          `/api/protocols/${encodeURIComponent(slug)}?monthly_unlock_usd=${debouncedUnlockM * 1_000_000}`
        );
        if (selectedSlugRef.current === slug) {
          setProtoDetail(refreshed);
        }
      }
    } catch (err) {
      setProtoErr(err instanceof Error ? err.message : 'Failed to update watchlist pin');
    }
  };

  const handlePreviewBrief = async () => {
    setBriefBusy(true);
    try {
      const res = await apiFetch<{ message?: string; brief_text?: string }>('/api/actions/daily-brief?send_telegram=false', {
        method: 'POST',
      });
      setBriefPreview(res.message ?? res.brief_text ?? 'Morning brief generated.');
    } catch (err) {
      setBriefPreview(err instanceof Error ? err.message : 'Failed to preview brief');
    } finally {
      setBriefBusy(false);
    }
  };

  const risk = walletsData?.risk_summary;

  return (
    <section data-testid="surface-portfolio-risk" className="space-y-5">
      {/* Sub-view Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-white/[0.08] bg-[#0c1018] p-1">
          {(
            [
              { id: 'wallets', label: 'Wallets & Contagion OS', icon: Wallet },
              { id: 'watchlist', label: 'Pinned Watchlist & Brief', icon: Bookmark },
              { id: 'research', label: 'Deep Protocol Forensics', icon: FileSearch },
              { id: 'compare', label: '3-Token Compare', icon: Scale },
            ] as const
          ).map((t) => {
            const Icon = t.icon;
            return (
              <button
                key={t.id}
                type="button"
                data-testid={`risk-subtab-${t.id}`}
                onClick={() => setSubTab(t.id)}
                className={[
                  'inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[12px] font-medium transition-colors',
                  subTab === t.id
                    ? 'bg-white/[0.11] text-[#eef1f6]'
                    : 'text-[#8490a6] hover:bg-white/[0.04] hover:text-[#eef1f6]',
                ].join(' ')}
              >
                <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t.label}</span>
              </button>
            );
          })}
        </div>

        <button
          type="button"
          onClick={onOpenAddProtocol}
          className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.12] bg-[#0c1018] px-3 py-1.5 text-[12px] font-medium text-[#b6c0d2] hover:border-emerald-400/40 hover:text-emerald-300"
        >
          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Register Token</span>
        </button>
      </div>

      {/* SUBTAB 1: Wallets & Contagion OS */}
      {subTab === 'wallets' ? (
        <div className="space-y-5">
          {/* Risk OS KPI Ribbon */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="surface-obsidian rounded-xl p-4">
              <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Synced Portfolio Equity</p>
              <p className="mt-1.5 font-mono text-[22px] font-semibold tabular-nums text-[#eef1f6]">
                {fmtUsd(risk?.total_equity_usd ?? '0')}
              </p>
              <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                {risk?.synced_wallet_count ?? 0}/{risk?.wallet_count ?? 0} wallets synced
              </p>
            </div>
            <div className="surface-obsidian rounded-xl p-4">
              <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Gross Exposure &amp; Leverage</p>
              <p className="mt-1.5 font-mono text-[22px] font-semibold tabular-nums text-sky-400">
                {fmtUsd(risk?.gross_exposure_usd ?? '0', true)}
              </p>
              <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                {risk?.leverage_ratio ?? '0.00'}x gross / equity
              </p>
            </div>
            <div className="surface-obsidian rounded-xl p-4">
              <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Net Directional Beta</p>
              <p className="mt-1.5 font-mono text-[22px] font-semibold tabular-nums text-[#eef1f6]">
                {fmtSignedPct(risk?.net_beta_pct ?? '0')}
              </p>
              <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                L {fmtUsd(risk?.long_exposure_usd ?? '0', true)} / S {fmtUsd(risk?.short_exposure_usd ?? '0', true)}
              </p>
            </div>
            <div className="surface-obsidian rounded-xl p-4">
              <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">Open Unrealized PnL</p>
              <p className={`mt-1.5 font-mono text-[22px] font-semibold tabular-nums ${pnlTextColor(risk?.total_unrealized_pnl_usd ?? '0')}`}>
                {fmtSignedUsd(risk?.total_unrealized_pnl_usd ?? '0')}
              </p>
              <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                {(risk?.liquidation_alerts?.length ?? 0)} liq alerts · {(risk?.unlock_overlaps?.length ?? 0)} unlocks
              </p>
            </div>
          </div>

          {/* Active Risk Alerts (Liquidation / Unlock Overlaps / Concentration) */}
          {risk &&
          (risk.liquidation_alerts.length > 0 ||
            risk.unlock_overlaps.length > 0 ||
            risk.concentration_alerts.length > 0) ? (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              {risk.liquidation_alerts.map((a, idx) => (
                <div
                  key={`liq-${idx}`}
                  className="rounded-xl border border-rose-500/35 bg-rose-500/10 p-3.5 font-mono text-[12px]"
                >
                  <p className="flex items-center gap-1.5 font-semibold text-rose-300">
                    <ShieldAlert className="h-4 w-4" aria-hidden="true" />
                    LIQUIDATION PROXIMITY · {a.symbol} ({a.side})
                  </p>
                  <p className="mt-1 text-[#eef1f6]">
                    {a.liquidation_distance_pct}% away · Liq {fmtPrice(a.liquidation_price_usd)} (Mark {fmtPrice(a.mark_price_usd)})
                  </p>
                  <p className="mt-0.5 text-[11px] text-rose-200/80">
                    {a.wallet_label} · Notional {fmtUsd(a.notional_usd)}
                  </p>
                </div>
              ))}
              {risk.unlock_overlaps.map((u) => (
                <div
                  key={`u-${u.symbol}`}
                  className="rounded-xl border border-amber-400/35 bg-amber-400/10 p-3.5 font-mono text-[12px]"
                >
                  <p className="flex items-center gap-1.5 font-semibold text-amber-300">
                    <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                    UNLOCK CLIFF OVERLAP · {u.symbol} ({u.unlock_days_away}d)
                  </p>
                  <p className="mt-1 text-[#eef1f6]">Held {fmtUsd(u.held_notional_usd)}</p>
                  <p className="mt-0.5 text-[11px] text-amber-200/80">{u.unlock_warning}</p>
                </div>
              ))}
              {risk.concentration_alerts.map((c) => (
                <div
                  key={`c-${c.symbol}`}
                  className="rounded-xl border border-amber-400/25 bg-[#111622] p-3.5 font-mono text-[12px]"
                >
                  <p className="font-semibold text-amber-300">CONCENTRATION · {c.symbol}</p>
                  <p className="mt-1 text-[#eef1f6]">
                    {c.share_pct}% of gross exposure ({fmtUsd(c.notional_usd)})
                  </p>
                </div>
              ))}
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* Read-Only Wallet Manager (6 cols) */}
            <div data-testid="wallet-sync-panel" className="surface-obsidian rounded-xl p-4 sm:p-5 xl:col-span-6">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-400/30 bg-emerald-400/10 px-2.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-emerald-300">
                    <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                    Strictly Read-Only · Public Addresses Only
                  </span>
                  <h3 className="mt-2 text-[15px] font-semibold text-[#eef1f6]">Multi-Chain Wallet Sync</h3>
                </div>
                <button
                  type="button"
                  data-testid="btn-sync-wallets"
                  disabled={walletBusy}
                  onClick={() => void handleSyncWallets()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/[0.12] bg-[#111622] px-3 py-1.5 text-[12px] font-medium text-[#eef1f6] hover:border-emerald-400/40 disabled:opacity-60"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${walletBusy ? 'animate-spin' : ''}`} aria-hidden="true" />
                  <span>Sync All</span>
                </button>
              </div>

              <form onSubmit={handleAddWallet} className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-12">
                <input
                  required
                  value={walletLabel}
                  onChange={(e) => setWalletLabel(e.target.value)}
                  placeholder="Label (e.g. Main HL)"
                  aria-label="Wallet label"
                  className="rounded-lg border border-white/[0.10] bg-[#06080d] px-3 py-2 text-[12.5px] text-[#eef1f6] sm:col-span-3"
                />
                <select
                  value={walletChain}
                  onChange={(e) => setWalletChain(e.target.value as 'hyperliquid' | 'evm' | 'solana')}
                  aria-label="Wallet chain type"
                  className="rounded-lg border border-white/[0.10] bg-[#06080d] px-2.5 py-2 font-mono text-[12px] text-[#eef1f6] sm:col-span-3"
                >
                  <option value="hyperliquid">Hyperliquid</option>
                  <option value="evm">EVM (ETH/Arb/OP/Base)</option>
                  <option value="solana">Solana (SOL/SPL)</option>
                </select>
                <input
                  required
                  value={walletAddr}
                  onChange={(e) => setWalletAddr(e.target.value)}
                  placeholder="Public 0x... or Solana address"
                  aria-label="Public wallet address"
                  className="rounded-lg border border-white/[0.10] bg-[#06080d] px-3 py-2 font-mono text-[12px] text-[#eef1f6] sm:col-span-4"
                />
                <button
                  type="submit"
                  disabled={walletBusy}
                  className="btn-primary-luminous rounded-lg px-3 py-2 text-[12px] disabled:opacity-60 sm:col-span-2"
                >
                  Add
                </button>
              </form>

              {walletMsg ? (
                <p className="mt-2.5 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-[12px] text-amber-300">
                  {walletMsg}
                </p>
              ) : null}

              <div className="mt-4 space-y-2">
                {(walletsData?.wallets ?? []).length === 0 ? (
                  <p className="surface-well rounded-lg p-4 text-center text-[12.5px] text-[#8490a6]">
                    Link a public Hyperliquid, EVM, or Solana address to track live net beta, liquidation buffers, and
                    contagion blast radius — zero private keys ever requested.
                  </p>
                ) : (
                  walletsData?.wallets.map((w) => (
                    <div
                      key={w.wallet_id}
                      className="surface-well flex flex-wrap items-center justify-between gap-2 rounded-lg px-3.5 py-2.5"
                    >
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="text-[13px] font-semibold text-[#eef1f6]">{w.label}</span>
                          <span className="rounded border border-white/[0.10] bg-[#0c1018] px-1.5 py-0.5 font-mono text-[10px] uppercase text-sky-300">
                            {w.chain_type}
                          </span>
                        </div>
                        <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                          {shortAddr(w.address)} · Synced {timeAgo(w.last_synced_utc)}
                        </p>
                      </div>
                      <div className="flex items-center gap-3">
                        <span className="font-mono text-[13px] font-semibold tabular-nums text-emerald-300">
                          {w.snapshot ? fmtUsd(w.snapshot.equity_usd) : 'Not synced'}
                        </span>
                        <button
                          type="button"
                          disabled={walletBusy}
                          onClick={() => void handleDeleteWallet(w.wallet_id)}
                          aria-label={`Remove ${w.label}`}
                          className="rounded p-1.5 text-[#8490a6] hover:bg-rose-500/15 hover:text-rose-300 disabled:opacity-40"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>

              {/* Held-Portfolio Contagion Exposure */}
              {(risk?.contagion_blast_radius?.length ?? 0) > 0 ? (
                <div className="mt-4 border-t border-white/[0.08] pt-3.5">
                  <p className="font-mono text-[10.5px] uppercase tracking-wider text-[#8490a6]">
                    Shared Upstream Contagion Affecting Your Portfolio
                  </p>
                  <div className="mt-2 space-y-1.5">
                    {risk?.contagion_blast_radius.slice(0, 4).map((b) => (
                      <div
                        key={b.origin_node}
                        className="flex items-center justify-between rounded-md border border-white/[0.06] bg-[#06080d] px-3 py-2 font-mono text-[11.5px]"
                      >
                        <div>
                          <span className="text-amber-300">{b.origin_node}</span>
                          <span className="ml-2 text-[#8490a6]">→ {b.affected_protocols.join(', ')}</span>
                        </div>
                        <span className="text-[#eef1f6]">{fmtUsd(b.weighted_exposure_at_risk_usd, true)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>

            {/* Interactive Contagion Blast-Radius Graph (6 cols) */}
            <div data-testid="contagion-panel" className="surface-obsidian rounded-xl p-4 sm:p-5 xl:col-span-6">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <GitBranch className="h-4 w-4 text-amber-400" aria-hidden="true" />
                  <h3 className="text-[15px] font-semibold text-[#eef1f6]">Systemic Contagion Blast Radius</h3>
                </div>
                <select
                  aria-label="Select contagion origin chokepoint"
                  value={originNode}
                  onChange={(e) => setOriginNode(e.target.value)}
                  className="rounded-lg border border-white/[0.12] bg-[#06080d] px-2.5 py-1.5 font-mono text-[12px] text-[#eef1f6]"
                >
                  {contagion?.chokepoints?.length ? (
                    contagion.chokepoints.map((c) => (
                      <option key={c.node} value={c.node}>
                        {c.node} ({c.exposed_count} downstream)
                      </option>
                    ))
                  ) : (
                    <option value={originNode}>{originNode}</option>
                  )}
                </select>
              </div>
              {contagionErr ? (
                <p className="mt-2 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-1.5 font-mono text-[11.5px] text-amber-300">
                  Contagion graph error: {contagionErr}
                </p>
              ) : null}

              {/* Clean Architectural SVG Blast Diagram */}
              <div className="mt-3 overflow-hidden rounded-lg border border-white/[0.07] bg-[#090d15] p-3">
                <svg
                  id="contagion-svg"
                  data-testid="contagion-svg"
                  viewBox="0 0 560 220"
                  className="h-[220px] w-full"
                  role="img"
                  aria-label={`Contagion blast radius from ${originNode}`}
                >
                  <rect x="16" y="88" width="136" height="44" rx="8" fill="rgba(244,63,94,0.16)" stroke="#fb7185" strokeWidth="1.2" />
                  <text x="84" y="108" textAnchor="middle" fill="#fda4af" fontSize="10" fontFamily="monospace">
                    FAILURE ORIGIN
                  </text>
                  <text x="84" y="123" textAnchor="middle" fill="#eef1f6" fontSize="11" fontWeight="600" fontFamily="monospace">
                    {originNode.slice(0, 18)}
                  </text>

                  {contagion === null ? (
                    <text x="340" y="114" textAnchor="middle" fill="#8490a6" fontSize="11" fontFamily="monospace">
                      Computing blast radius…
                    </text>
                  ) : null}

                  {(contagion?.hits ?? []).slice(0, 6).map((hit, idx) => {
                    const y = 16 + idx * 33;
                    const x = hit.hop_depth === 1 ? 225 : 395;
                    const pct = Math.round(hit.compounded_exposure * 100);
                    return (
                      <g key={hit.target_protocol}>
                        <line
                          x1="152"
                          y1="110"
                          x2={x}
                          y2={y + 13}
                          stroke={pct >= 75 ? 'rgba(251,113,133,0.45)' : 'rgba(251,191,36,0.35)'}
                          strokeWidth="1.2"
                        />
                        <rect
                          x={x}
                          y={y}
                          width="150"
                          height="26"
                          rx="6"
                          fill="#111622"
                          stroke={pct >= 75 ? 'rgba(244,63,94,0.55)' : 'rgba(245,158,11,0.45)'}
                          strokeWidth="1"
                        />
                        <text x={x + 8} y={y + 16} fill="#eef1f6" fontSize="10.5" fontFamily="monospace">
                          {hit.target_protocol.slice(0, 14)}
                        </text>
                        <text
                          x={x + 142}
                          y={y + 16}
                          textAnchor="end"
                          fill={pct >= 75 ? '#fb7185' : '#fbbf24'}
                          fontSize="10.5"
                          fontFamily="monospace"
                        >
                          H{hit.hop_depth} · {pct}%
                        </text>
                      </g>
                    );
                  })}
                </svg>
              </div>

              <div className="mt-3 max-h-[160px] overflow-y-auto crux-scroll divide-y divide-white/[0.05] rounded-lg border border-white/[0.07] bg-[#06080d]">
                {(contagion?.hits ?? []).map((h) => (
                  <div key={h.target_protocol} className="flex items-center justify-between gap-2 px-3 py-2 font-mono text-[11px]">
                    <span className="truncate text-[#eef1f6]">{h.dependency_path}</span>
                    <span className="shrink-0 text-amber-300">{Math.round(h.compounded_exposure * 100)}%</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* SUBTAB 2: Pinned Watchlist & Morning Brief */}
      {subTab === 'watchlist' ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <div className="surface-obsidian rounded-xl p-5 lg:col-span-7">
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold text-[#eef1f6]">
                Pinned Portfolio Tokens ({portfolio?.counts?.total ?? 0})
              </h3>
              <span className="font-mono text-[11px] text-[#8490a6]">
                {portfolio?.counts?.high ?? 0} High · {portfolio?.counts?.caution ?? 0} Caution ·{' '}
                {portfolio?.counts?.low ?? 0} Low
              </span>
            </div>
            <div className="mt-3 space-y-2">
              {(portfolio?.holdings ?? []).length === 0 ? (
                <p className="surface-well rounded-lg p-4 text-[12.5px] text-[#8490a6]">
                  No tokens pinned yet. Open Deep Protocol Forensics to pin tokens you hold or watch.
                </p>
              ) : (
                portfolio?.holdings.map((item) => (
                  <div
                    key={item.protocol_slug}
                    className="surface-well flex flex-wrap items-center justify-between gap-2 rounded-lg p-3"
                  >
                    <div>
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedSlug(item.protocol_slug);
                          setSubTab('research');
                        }}
                        className="text-[13.5px] font-semibold text-[#eef1f6] hover:text-emerald-300"
                      >
                        {item.name}
                      </button>
                      <p className="mt-0.5 text-[12px] text-[#8490a6]">{item.headline}</p>
                    </div>
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded px-2 py-0.5 font-mono text-[10.5px] uppercase ${
                          item.risk_level === 'high'
                            ? 'bg-rose-500/15 text-rose-300'
                            : item.risk_level === 'caution'
                              ? 'bg-amber-400/15 text-amber-300'
                              : 'bg-emerald-400/15 text-emerald-300'
                        }`}
                      >
                        {item.risk_level}
                      </span>
                      <button
                        type="button"
                        onClick={() => void handleTogglePin(item.protocol_slug, true)}
                        className="rounded border border-white/[0.10] px-2 py-1 text-[11px] text-[#8490a6] hover:text-rose-300"
                      >
                        Unpin
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="surface-obsidian rounded-xl p-5 lg:col-span-5">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-[15px] font-semibold text-[#eef1f6]">Daily Morning Brief</h3>
              <button
                type="button"
                id="btn-preview-brief"
                data-testid="btn-preview-brief"
                disabled={briefBusy}
                onClick={() => void handlePreviewBrief()}
                className="btn-primary-luminous rounded-lg px-3 py-1.5 text-[12px] disabled:opacity-60"
              >
                {briefBusy ? 'Building…' : 'Preview Brief'}
              </button>
            </div>
            <pre
              id="daily-brief-preview"
              data-testid="daily-brief-preview"
              className="mt-3 max-h-[320px] overflow-auto crux-scroll whitespace-pre-wrap rounded-lg border border-white/[0.08] bg-[#06080d] p-3.5 font-mono text-[11.5px] leading-relaxed text-[#d6dde9]"
            >
              {briefPreview ?? 'Click Preview Brief to generate your zero-hallucination Gate D2 Morning Brief.'}
            </pre>
          </div>
        </div>
      ) : null}

      {/* SUBTAB 3: Deep Protocol Forensics & Blind Court */}
      {subTab === 'research' ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          {/* 50-Protocol Selector Rail */}
          <div className="surface-obsidian rounded-xl p-3.5 lg:col-span-4 xl:col-span-3">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#6b768c]" aria-hidden="true" />
              <input
                type="search"
                value={protoSearch}
                onChange={(e) => setProtoSearch(e.target.value)}
                placeholder={`Search ${protocols.length} tokens…`}
                aria-label="Search protocols"
                className="w-full rounded-lg border border-white/[0.09] bg-[#06080d] py-1.5 pl-8 pr-2.5 text-[12px] text-[#eef1f6]"
              />
            </div>
            <div className="mt-2.5 max-h-[540px] space-y-1 overflow-y-auto crux-scroll pr-1">
              {filteredProtocols.map((p) => (
                <button
                  key={p.slug}
                  type="button"
                  onClick={() => setSelectedSlug(p.slug)}
                  className={[
                    'flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-[12px] transition-colors',
                    selectedSlug === p.slug
                      ? 'border border-emerald-400/35 bg-emerald-400/10 text-[#eef1f6]'
                      : 'border border-transparent hover:bg-white/[0.04] text-[#b6c0d2]',
                  ].join(' ')}
                >
                  <div className="min-w-0">
                    <p className="truncate font-medium">{p.name}</p>
                    <p className="font-mono text-[10px] text-[#6b768c]">{p.chain_label}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {p.lvr_bleeding_flag ? (
                      <span
                        title={`Net LP Yield ${p.net_lp_yield_apr_pct ?? 'unknown'}% after LVR`}
                        aria-label={`LVR bleeding: net LP yield ${p.net_lp_yield_apr_pct ?? 'unknown'} percent`}
                        className="rounded border border-rose-500/35 bg-rose-500/15 px-1 py-0.5 font-mono text-[9px] font-semibold uppercase text-rose-300"
                      >
                        LVR
                      </span>
                    ) : null}
                    <span
                      className={`h-2 w-2 rounded-full ${
                        p.health === 'critical'
                          ? 'bg-rose-400'
                          : p.health === 'warn'
                            ? 'bg-amber-400'
                            : 'bg-emerald-400'
                      }`}
                    />
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* Protocol Dossier, 4-Regime Stress Simulator & Blind Court */}
          <div className="space-y-4 lg:col-span-8 xl:col-span-9">
            {!protoDetail ? (
              <div className="surface-obsidian rounded-xl p-8 text-center font-mono text-xs text-[#8490a6]">
                Loading protocol forensic dossier…
              </div>
            ) : (
              <>
                <div className="stage-surface rounded-xl p-5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 id="p-name" className="text-[20px] font-bold text-[#eef1f6]">
                          {protoDetail.protocol.name}
                        </h2>
                        <span className="rounded border border-white/[0.10] bg-[#111622] px-2 py-0.5 font-mono text-[11px] text-[#8490a6]">
                          {protoDetail.investor_summary.chain_label}
                        </span>
                        <span className="rounded border border-emerald-400/30 bg-emerald-400/10 px-2 py-0.5 font-mono text-[10.5px] text-emerald-300">
                          {protoDetail.dossier_gate_d2_passed ? 'Gate D2 Verified' : 'Pending Verification'}
                        </span>
                      </div>
                      <p className="mt-1.5 text-[13px] text-[#b6c0d2]">{protoDetail.investor_summary.headline}</p>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        id="btn-pin-portfolio"
                        data-testid="btn-pin-portfolio"
                        onClick={() => void handleTogglePin(protoDetail.protocol.slug, Boolean(protoDetail.portfolio_status))}
                        className={[
                          'rounded-lg border px-3 py-1.5 text-[12px] font-medium transition-colors',
                          protoDetail.portfolio_status
                            ? 'pinned border-emerald-400/40 bg-emerald-400/15 text-emerald-300'
                            : 'border-white/[0.12] bg-[#0c1018] text-[#b6c0d2] hover:text-[#eef1f6]',
                        ].join(' ')}
                      >
                        {protoDetail.portfolio_status ? 'Pinned ✓' : 'Pin to Watchlist'}
                      </button>
                      <button
                        type="button"
                        id="btn-inspect-proof"
                        data-testid="btn-inspect-proof"
                        disabled={protoDetail.receipts.length === 0}
                        onClick={() => {
                          const first = protoDetail.receipts[0];
                          if (first) onInspectReceipt(first.receipt_id, first);
                        }}
                        className="rounded-lg border border-sky-400/30 bg-sky-400/10 px-3 py-1.5 text-[12px] font-medium text-sky-300 hover:bg-sky-400/20 disabled:opacity-45"
                      >
                        Inspect Proof ({protoDetail.receipts.length})
                      </button>
                      <button
                        type="button"
                        disabled={actionBusy !== null}
                        onClick={async () => {
                          const targetSlug = protoDetail.protocol.slug;
                          setActionBusy('court');
                          setProtoErr(null);
                          try {
                            await apiFetch(`/api/actions/court/${encodeURIComponent(targetSlug)}`, {
                              method: 'POST',
                            });
                            if (selectedSlugRef.current === targetSlug) {
                              setProtoReloadTick((n) => n + 1);
                            }
                          } catch (err) {
                            if (selectedSlugRef.current === targetSlug) {
                              setProtoErr(err instanceof Error ? err.message : 'Blind Court run failed');
                            }
                          } finally {
                            setActionBusy(null);
                          }
                        }}
                        className="btn-primary-luminous rounded-lg px-3 py-1.5 text-[12px] disabled:opacity-60"
                      >
                        {actionBusy === 'court' ? 'Running Court…' : 'Run Blind Court'}
                      </button>
                    </div>
                  </div>
                  {protoErr ? (
                    <p
                      role="alert"
                      className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 font-mono text-[11.5px] text-rose-300"
                    >
                      {protoErr}
                    </p>
                  ) : null}

                  {/* Plain-English Forensic Checks */}
                  <div className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                    {protoDetail.investor_summary.checks.map((c) => (
                      <div key={c.key} className="surface-well rounded-lg p-3">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-[11px] uppercase text-[#8490a6]">{c.title}</span>
                          <span
                            className={`font-mono text-[10.5px] uppercase ${
                              c.status === 'crit'
                                ? 'text-rose-400'
                                : c.status === 'warn'
                                  ? 'text-amber-400'
                                  : 'text-emerald-400'
                            }`}
                          >
                            {c.verdict}
                          </span>
                        </div>
                        <p className="mt-1 text-[12px] text-[#d6dde9]">{c.detail}</p>
                      </div>
                    ))}
                  </div>
                </div>

                {/* DeFi AMM LVR Net-LP-Yield Forensic Card (Milionis et al. + Singh et al.) */}
                {protoDetail.lvr_audit ? (
                  <section
                    id="lvr-forensic-card"
                    data-testid="lvr-forensic-card"
                    aria-labelledby="lvr-forensic-heading"
                    className="surface-obsidian rounded-xl p-5"
                  >
                    {(() => {
                      const lvr = protoDetail.lvr_audit!;
                      const fmtPct = (v: string | null | undefined) => (v != null && v !== '' ? `${v}%` : '—');
                      const totalLvrNum = parseFiniteNum(lvr.total_lvr_apr_pct);
                      const totalLvrDisplay =
                        totalLvrNum === null ? '—' : totalLvrNum > 0 ? `-${lvr.total_lvr_apr_pct}%` : `${lvr.total_lvr_apr_pct}%`;
                      const rewardNum = parseFiniteNum(lvr.reward_emissions_apr_pct) ?? 0;

                      const triggerLvrRefresh = async () => {
                        const targetSlug = protoDetail.protocol.slug;
                        setActionBusy('lvr');
                        setProtoErr(null);
                        try {
                          const res = await apiFetch<{
                            status: string;
                            receipt_id: string | null;
                            receipt_status: string;
                            failure_reason: string | null;
                          }>(`/api/actions/lvr-audit/${encodeURIComponent(targetSlug)}`, {
                            method: 'POST',
                          });
                          if (selectedSlugRef.current !== targetSlug) return;
                          if (res.receipt_status !== 'VERIFIED') {
                            setProtoErr(
                              res.failure_reason ||
                                `LVR LP audit returned ${res.receipt_status} (no verified AMM fee/vol evidence).`
                            );
                            return;
                          }
                          setProtoReloadTick((n) => n + 1);
                          await onRefreshProtocols();
                        } catch (err) {
                          if (selectedSlugRef.current === targetSlug) {
                            setProtoErr(err instanceof Error ? err.message : 'LVR LP audit failed');
                          }
                        } finally {
                          setActionBusy(null);
                        }
                      };

                      return (
                        <>
                          <div className="flex flex-wrap items-start justify-between gap-3">
                            <div>
                              <div className="flex flex-wrap items-center gap-2">
                                <h3 id="lvr-forensic-heading" className="text-[14px] font-semibold text-[#eef1f6]">
                                  Net LP Yield (Fee APR − LVR)
                                </h3>
                                <span
                                  className={`rounded border px-2 py-0.5 font-mono text-[10.5px] font-semibold uppercase ${
                                    lvr.lvr_bleeding_flag
                                      ? 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                                      : lvr.status === 'ok'
                                        ? 'border-emerald-400/40 bg-emerald-400/15 text-emerald-300'
                                        : 'border-amber-400/40 bg-amber-400/15 text-amber-300'
                                  }`}
                                >
                                  {lvr.lvr_bleeding_flag
                                    ? 'LP BLEEDING LVR'
                                    : lvr.status === 'ok'
                                      ? 'NET LP POSITIVE'
                                      : 'BREAK-EVEN / TIGHT'}
                                </span>
                                {lvr.emissions_masking_lvr_flag ? (
                                  <span className="rounded border border-rose-500/35 bg-rose-500/10 px-2 py-0.5 font-mono text-[10px] uppercase text-rose-300">
                                    Emissions Masking Loss
                                  </span>
                                ) : null}
                                {lvr.is_fresh === false ? (
                                  <span className="rounded border border-amber-400/35 bg-amber-400/10 px-2 py-0.5 font-mono text-[10px] uppercase text-amber-300">
                                    Stale Snapshot
                                  </span>
                                ) : null}
                              </div>
                              <p className="mt-1 font-mono text-[11px] text-[#8490a6]">
                                Milionis Corollary 5 + Singh CI Option · {lvr.pool_count_audited} AMM pool(s) (
                                {lvr.audited_tvl_display} TVL) · Top: {lvr.top_pool_symbol ?? '—'} on{' '}
                                {lvr.top_pool_chain ?? '—'}
                              </p>
                            </div>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                disabled={actionBusy !== null}
                                onClick={() => void triggerLvrRefresh()}
                                className="rounded-lg border border-white/[0.12] bg-[#0c1018] px-2.5 py-1 font-mono text-[11px] text-[#b6c0d2] hover:text-[#eef1f6] disabled:opacity-50"
                              >
                                {actionBusy === 'lvr' ? 'Refreshing…' : 'Refresh LVR'}
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  const found = protoDetail.receipts.find((r) => r.receipt_id === lvr.receipt_id);
                                  onInspectReceipt(lvr.receipt_id, found);
                                }}
                                className="rounded-lg border border-sky-400/30 bg-sky-400/10 px-2.5 py-1 font-mono text-[11px] text-sky-300 hover:bg-sky-400/20"
                              >
                                Proof {lvr.receipt_id}
                              </button>
                            </div>
                          </div>

                          <div className="mt-3.5 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
                            <div className="surface-well rounded-lg p-3">
                              <p className="font-mono text-[10.5px] uppercase text-[#8490a6]">Real Fee APR (apyBase)</p>
                              <p className="mt-1 font-mono text-[18px] font-semibold tabular-nums text-[#eef1f6]">
                                {fmtPct(lvr.gross_fee_apr_pct)}
                              </p>
                              <p className="mt-0.5 font-mono text-[10.5px] text-[#6b768c]">
                                {rewardNum > 0
                                  ? `Excl. ${lvr.reward_emissions_apr_pct}% token rewards`
                                  : 'Zero emission inflation'}
                              </p>
                            </div>

                            <div className="surface-well rounded-lg p-3">
                              <p className="font-mono text-[10.5px] uppercase text-[#8490a6]">Total LVR Drag (LVRγ)</p>
                              <p className="mt-1 font-mono text-[18px] font-semibold tabular-nums text-amber-300">
                                {totalLvrDisplay}
                              </p>
                              <p className="mt-0.5 font-mono text-[10.5px] text-[#6b768c]">
                                Vol {fmtPct(lvr.realized_vol_ann_pct)} · Arb fee recap{' '}
                                {fmtPct(lvr.arb_fee_recapture_apr_pct)}
                              </p>
                            </div>

                            <div className="surface-well rounded-lg p-3">
                              <p className="font-mono text-[10.5px] uppercase text-[#8490a6]">Net LP Yield</p>
                              <p
                                className={`mt-1 font-mono text-[18px] font-semibold tabular-nums ${pnlTextColor(
                                  lvr.net_lp_yield_apr_pct
                                )}`}
                              >
                                {fmtSignedPct(lvr.net_lp_yield_apr_pct)}
                              </p>
                              <p className="mt-0.5 font-mono text-[10.5px] text-[#6b768c]">
                                Delta-hedged Fee APR − Total LVR
                              </p>
                            </div>

                            <div className="surface-well rounded-lg p-3">
                              <p className="font-mono text-[10.5px] uppercase text-[#8490a6]">Ext. Arb + Gas Leakage</p>
                              <p className="mt-1 font-mono text-[18px] font-semibold tabular-nums text-rose-300">
                                {fmtPct(lvr.adjusted_lvr_apr_pct)}
                              </p>
                              <p className="mt-0.5 font-mono text-[10.5px] text-[#6b768c]">
                                Δt {lvr.chain_block_time_sec ?? '—'}s · Fee {lvr.avg_fee_tier_bps ?? '—'}bp · Gas{' '}
                                {lvr.gas_delta_bps ?? '—'}bp
                              </p>
                            </div>
                          </div>

                          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/[0.07] bg-[#06080d] px-3.5 py-2.5 font-mono text-[11px] text-[#b6c0d2]">
                            <span>
                              Singh CI Range (±{lvr.ci_band_half_width_pct ?? '15.0'}% ·{' '}
                              {lvr.ci_concentration_mult ?? '—'}× conc.):{' '}
                              <strong className="text-[#eef1f6]">
                                Break-even {fmtPct(lvr.ci_breakeven_fee_apr_pct)} APR
                              </strong>
                            </span>
                            <span>
                              Expected First-Exit (τ̄):{' '}
                              <strong className="text-sky-300">
                                {lvr.ci_expected_exit_days != null ? `${lvr.ci_expected_exit_days} days` : '—'}
                              </strong>
                            </span>
                          </div>
                        </>
                      );
                    })()}
                  </section>
                ) : (protoDetail.lvr_auditable ??
                  ['dex', 'yield', 'perp_dex', 'dex_aggregator'].includes(protoDetail.protocol.category)) ? (
                  <section
                    aria-labelledby="lvr-forensic-empty-heading"
                    className="surface-obsidian flex flex-wrap items-center justify-between gap-3 rounded-xl p-4"
                  >
                    <div>
                      <h3 id="lvr-forensic-empty-heading" className="text-[13.5px] font-semibold text-[#eef1f6]">
                        Net LP Yield (Fee APR − LVR)
                      </h3>
                      <p className="mt-0.5 font-mono text-[11px] text-[#8490a6]">
                        No verified LVR LP receipt cached yet for this AMM/DeFi protocol.
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={actionBusy !== null}
                      onClick={async () => {
                        const targetSlug = protoDetail.protocol.slug;
                        setActionBusy('lvr');
                        setProtoErr(null);
                        try {
                          const res = await apiFetch<{
                            status: string;
                            receipt_id: string | null;
                            receipt_status: string;
                            failure_reason: string | null;
                          }>(`/api/actions/lvr-audit/${encodeURIComponent(targetSlug)}`, {
                            method: 'POST',
                          });
                          if (selectedSlugRef.current !== targetSlug) return;
                          if (res.receipt_status !== 'VERIFIED') {
                            setProtoErr(
                              res.failure_reason ||
                                `LVR LP audit returned ${res.receipt_status} (no verified AMM fee/vol evidence).`
                            );
                            return;
                          }
                          setProtoReloadTick((n) => n + 1);
                          await onRefreshProtocols();
                        } catch (err) {
                          if (selectedSlugRef.current === targetSlug) {
                            setProtoErr(err instanceof Error ? err.message : 'LVR LP audit failed');
                          }
                        } finally {
                          setActionBusy(null);
                        }
                      }}
                      className="rounded-lg border border-emerald-400/35 bg-emerald-400/15 px-3 py-1.5 font-mono text-[11.5px] font-medium text-emerald-300 hover:bg-emerald-400/25 disabled:opacity-55"
                    >
                      {actionBusy === 'lvr' ? 'Auditing LVR…' : 'Run LVR LP Audit'}
                    </button>
                  </section>
                ) : null}

                {/* 4-Regime Stress Simulator */}
                {protoDetail.simulation ? (
                  <div className="surface-obsidian rounded-xl p-5">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <h3 className="text-[14px] font-semibold text-[#eef1f6]">90-Day 4-Regime Stress Simulator</h3>
                        <p className="font-mono text-[11px] text-[#8490a6]">
                          CalcReceipt {protoDetail.simulation.calc_receipt_id} · Monthly Unlock Pressure: ${unlockSliderM}M
                        </p>
                      </div>
                      <input
                        type="range"
                        min={0}
                        max={50}
                        step={1}
                        value={unlockSliderM}
                        onChange={(e) => setUnlockSliderM(Number(e.target.value))}
                        aria-label="Monthly unlock sell pressure in millions USD"
                        className="w-40 accent-emerald-400"
                      />
                    </div>
                    <div className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
                      {protoDetail.simulation.scenarios.map((sc) => (
                        <div key={sc.scenario_name} className="surface-well rounded-lg p-3 font-mono text-[11.5px]">
                          <p className="font-semibold text-[#eef1f6]">{sc.scenario_name}</p>
                          <p className="mt-1 text-[#8490a6]">
                            Net Flow:{' '}
                            <span className={pnlTextColor(sc.net_flow_balance_usd)}>
                              {fmtUsd(sc.net_flow_balance_usd, true)}
                            </span>
                          </p>
                          <p className="text-[#8490a6]">Slippage: {sc.estimated_exit_slippage_display}</p>
                          <p className="mt-1 text-[10.5px] text-amber-300">{sc.solvency_flag}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}

                {/* Dossier / Court Markdown */}
                <div className="surface-obsidian rounded-xl p-5">
                  <h3 className="text-[14px] font-semibold text-[#eef1f6]">
                    {protoDetail.court_markdown ? 'Blind Court Verdict & Dossier' : 'Forensic Dossier'}
                  </h3>
                  <div className="mt-3 max-h-[340px] overflow-y-auto crux-scroll whitespace-pre-wrap rounded-lg border border-white/[0.07] bg-[#06080d] p-4 font-mono text-[11.5px] leading-relaxed text-[#d6dde9]">
                    <CitationText
                      text={protoDetail.court_markdown || protoDetail.dossier_markdown || 'No dossier generated yet.'}
                      onInspectReceipt={(rid) => {
                        const found = protoDetail.receipts.find((r) => r.receipt_id === rid);
                        onInspectReceipt(rid, found);
                      }}
                    />
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      ) : null}

      {/* SUBTAB 4: 3-Token Compare Matrix */}
      {subTab === 'compare' ? (
        <div className="surface-obsidian rounded-xl p-5">
          <div className="flex flex-wrap items-center gap-2.5">
            {[0, 1, 2].map((idx) => (
              <select
                key={idx}
                aria-label={`Compare protocol slot ${idx + 1}`}
                value={cmpSlugs[idx]}
                onChange={(e) => {
                  const next = [...cmpSlugs] as [string, string, string];
                  next[idx] = e.target.value;
                  setCmpSlugs(next);
                }}
                className="rounded-lg border border-white/[0.12] bg-[#06080d] px-3 py-1.5 font-mono text-[12px] text-[#eef1f6]"
              >
                {protocols.map((p) => (
                  <option key={p.slug} value={p.slug}>
                    {p.name}
                  </option>
                ))}
              </select>
            ))}
          </div>

          {compareErr ? (
            <p className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 font-mono text-[11.5px] text-amber-300">
              {compareErr}
            </p>
          ) : null}

          <div id="compare-matrix-wrap" className="mt-4 overflow-x-auto">
            {compareData ? (
              <table className="w-full min-w-[540px] text-left text-[12.5px]">
                <thead className="border-b border-white/[0.08] font-mono text-[11px] uppercase text-[#8490a6]">
                  <tr>
                    <th className="px-3 py-2.5">Forensic Metric</th>
                    {compareData.protocols.map((p) => (
                      <th key={p.slug} className="px-3 py-2.5 text-[#eef1f6]">
                        {p.name} <span className="text-[10px] text-[#8490a6]">({p.risk_label})</span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.05]">
                  {(
                    [
                      ['contract_safety', 'Contract Safety'],
                      ['real_tvl', 'Real Deduplicated TVL'],
                      ['annualized_fees', 'Annualized Protocol Fees'],
                      ['fee_yield', 'Fee Yield (Fees / TVL)'],
                      ['net_lp_yield', 'Net LP Yield (vs LVR)'],
                      ['exit_slippage_250k', '$250K Exit Slippage'],
                      ['orderbook_depth_2pct', '±2% Orderbook Depth'],
                      ['governance', 'Devs & Governance'],
                      ['red_flags_count', 'Forensic Red Flags'],
                    ] as const
                  ).map(([metricKey, label]) => (
                    <tr key={metricKey}>
                      <td className="px-3 py-2.5 text-[#b6c0d2]">{label}</td>
                      {compareData.protocols.map((p) => {
                        const cell = p.metrics?.[metricKey];
                        const isLeader = compareData.leaders?.[metricKey] === p.slug;
                        return (
                          <td key={p.slug} className="px-3 py-2.5 font-mono tabular-nums text-[#eef1f6]">
                            <div>
                              <span>{cell?.display ?? '—'}</span>
                              {isLeader ? (
                                <span className="leader-tag ml-2 rounded bg-emerald-400/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                  ★ Best
                                </span>
                              ) : null}
                            </div>
                            {cell?.sub ? <p className="mt-0.5 text-[10px] text-[#6b768c]">{cell.sub}</p> : null}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="font-mono text-xs text-[#8490a6]">Loading comparison matrix…</p>
            )}
          </div>
        </div>
      ) : null}
    </section>
  );
}
