import { Activity, BarChart3, FlaskConical, LogOut, RefreshCw, ShieldAlert } from 'lucide-react';
import { fmtSignedUsd } from '../api';
import type { CockpitSurface, JournalSummary, WorkerHealth } from '../types';

const SURFACES: Array<{ id: CockpitSurface; label: string; shortLabel: string; icon: typeof Activity }> = [
  { id: 'trade', label: 'Trade Desk', shortLabel: 'Trade', icon: Activity },
  { id: 'portfolio', label: 'Portfolio & Risk OS', shortLabel: 'Risk OS', icon: ShieldAlert },
  { id: 'lab', label: 'Proof & Strategy Lab', shortLabel: 'Proof Lab', icon: FlaskConical },
];

export function Topbar({
  activeSurface,
  onSelectSurface,
  wsConnected,
  workerHealth,
  journalSummary,
  authEnabled,
  scanning,
  onOpenAlphaHud,
  onRunScan,
  onLogout,
}: {
  activeSurface: CockpitSurface;
  onSelectSurface: (s: CockpitSurface) => void;
  wsConnected: boolean;
  workerHealth: WorkerHealth | null;
  journalSummary: JournalSummary | null;
  authEnabled: boolean;
  scanning: boolean;
  onOpenAlphaHud: () => void;
  onRunScan: () => void;
  onLogout: () => void;
}) {
  const totalNet =
    journalSummary?.total_pnl_usd ??
    journalSummary?.total_combined_pnl_usd ??
    journalSummary?.total_unrealized_pnl_usd ??
    null;
  const totalNum = totalNet !== null ? Number(totalNet) : null;
  const backendLabel =
    workerHealth?.backend === 'timescaledb'
      ? 'TimescaleDB'
      : workerHealth?.backend === 'postgres'
        ? 'PostgreSQL'
        : 'SQLite';

  return (
    <header
      data-testid="cockpit-topbar"
      className="topbar sticky top-0 z-40 h-[58px] w-full border-b border-white/[0.09] bg-[#06080d]/92 backdrop-blur-md"
    >
      <div className="mx-auto flex h-full max-w-[1480px] items-center justify-between gap-1.5 px-2.5 sm:gap-2 sm:px-5">
        {/* Left: Brand + Overview link */}
        <div className="flex shrink-0 items-center gap-2 sm:gap-3">
          <button
            type="button"
            onClick={() => onSelectSurface('trade')}
            className="inline-flex items-center gap-2 rounded-md text-left focus-visible:outline-none"
            aria-label="Crux v3 Trade Desk"
          >
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-white/[0.14] bg-[#0c1018] shadow-[inset_0_1px_0_0_rgba(255,255,255,0.09)]">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M8 1.5L14.5 8L8 14.5L1.5 8L8 1.5Z" stroke="#eef1f6" strokeWidth="1.25" />
                <path d="M8 4.75V11.25M4.75 8H11.25" stroke="#34d399" strokeWidth="1.25" strokeLinecap="square" />
              </svg>
            </span>
            <span className="hidden text-[14px] font-bold tracking-[-0.02em] text-[#eef1f6] sm:inline">CRUX</span>
            <span className="hidden rounded border border-emerald-400/25 bg-emerald-400/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 sm:inline-block">
              v3
            </span>
          </button>

          <a
            href="/"
            data-testid="link-back-overview"
            className="hidden rounded-md border border-white/[0.08] px-2 py-1 text-[11.5px] font-medium text-[#8490a6] transition-colors hover:border-white/[0.18] hover:text-[#eef1f6] md:inline-flex"
          >
            Overview
          </a>
        </div>

        {/* Center: 3 Primary Surfaces */}
        <nav aria-label="Primary cockpit surfaces" className="flex items-center gap-0.5 rounded-lg border border-white/[0.08] bg-[#0c1018] p-0.5 sm:gap-1 sm:p-1">
          {SURFACES.map((surf) => {
            const Icon = surf.icon;
            const active = activeSurface === surf.id;
            return (
              <button
                key={surf.id}
                type="button"
                data-testid={`nav-surface-${surf.id}`}
                aria-current={active ? 'page' : undefined}
                onClick={() => onSelectSurface(surf.id)}
                className={[
                  'inline-flex items-center gap-1 whitespace-nowrap rounded-md px-2 py-1.5 text-[11px] font-medium transition-colors sm:gap-1.5 sm:px-3 sm:text-[12.5px]',
                  active
                    ? 'bg-white/[0.11] text-[#eef1f6] shadow-[inset_0_1px_0_0_rgba(255,255,255,0.12)]'
                    : 'text-[#8490a6] hover:bg-white/[0.04] hover:text-[#eef1f6]',
                ].join(' ')}
              >
                <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span className="hidden sm:inline">{surf.label}</span>
                <span className="sm:hidden">{surf.shortLabel}</span>
              </button>
            );
          })}
        </nav>

        {/* Right: WS status + Alpha HUD + Scan + Logout */}
        <div className="flex items-center gap-1.5 sm:gap-2">
          <div
            data-testid="ws-status-pill"
            className="hidden items-center gap-1.5 rounded-full border border-white/[0.09] bg-[#0c1018] px-2.5 py-1 font-mono text-[10.5px] text-[#b6c0d2] xl:inline-flex"
            title={wsConnected ? `Streaming /ws/live · ${backendLabel}` : `REST fallback · ${backendLabel}`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${wsConnected ? 'bg-emerald-400' : 'bg-amber-400'}`}
              aria-hidden="true"
            />
            <span>{wsConnected ? 'WS LIVE' : 'SYNC'}</span>
            <span className="text-[#6b768c]">·</span>
            <span className="text-[#8490a6]">{backendLabel}</span>
          </div>

          <button
            type="button"
            data-testid="btn-alpha-hud"
            onClick={onOpenAlphaHud}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.12] bg-[#0c1018] px-2.5 text-[12px] font-medium text-[#eef1f6] transition-colors hover:border-emerald-400/40 hover:bg-[#111622]"
          >
            <BarChart3 className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
            <span className="hidden md:inline">Alpha HUD</span>
            <span
              className={[
                'font-mono text-[11.5px] font-semibold tabular-nums',
                totalNum === null
                  ? 'text-[#8490a6]'
                  : totalNum >= 0
                    ? 'text-emerald-400'
                    : 'text-rose-400',
              ].join(' ')}
            >
              {totalNet !== null ? fmtSignedUsd(totalNet) : '—'}
            </span>
          </button>

          <button
            type="button"
            data-testid="btn-scan-now"
            onClick={onRunScan}
            disabled={scanning}
            className="btn-primary-luminous hidden h-8 items-center gap-1.5 rounded-lg px-3 text-[12px] disabled:opacity-60 lg:inline-flex"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanning ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>{scanning ? 'Scanning…' : 'Scan'}</span>
          </button>

          {authEnabled ? (
            <button
              type="button"
              id="btn-logout"
              data-testid="btn-logout"
              onClick={onLogout}
              aria-label="Sign out"
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-white/[0.10] bg-[#0c1018] text-[#8490a6] transition-colors hover:border-rose-400/40 hover:text-rose-300"
              title="Sign out"
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>
    </header>
  );
}
