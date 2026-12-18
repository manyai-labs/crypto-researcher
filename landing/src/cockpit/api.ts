import { useEffect, useRef, useState } from 'react';
import type { WsLiveTick } from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function formatErrorDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const msgs = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const rec = item as { msg?: unknown; loc?: unknown };
          const loc = Array.isArray(rec.loc) ? rec.loc.filter((p) => p !== 'body').join('.') : '';
          if (typeof rec.msg === 'string') return loc ? `${loc}: ${rec.msg}` : rec.msg;
        }
        return JSON.stringify(item);
      })
      .filter(Boolean);
    if (msgs.length > 0) return msgs.join('; ');
  }
  return fallback;
}

export async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: 'same-origin',
    ...init,
    headers: {
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if (res.status === 401) {
    const next = encodeURIComponent(window.location.pathname + window.location.search);
    window.location.assign(`/login?next=${next}`);
    throw new ApiError(401, 'Authentication required');
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const parsed = (await res.json()) as { detail?: unknown };
      detail = formatErrorDetail(parsed.detail, detail);
    } catch {
      // keep status fallback
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export function parseFiniteNum(raw: string | number | null | undefined): number | null {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === 'string' && raw.trim() === '') return null;
  const num = typeof raw === 'number' ? raw : Number(raw.trim());
  return Number.isFinite(num) ? num : null;
}

export function pnlTextColor(raw: string | number | null | undefined): string {
  const num = parseFiniteNum(raw);
  if (num === null) return 'text-[#8490a6]';
  if (num > 0) return 'text-emerald-400';
  if (num < 0) return 'text-rose-400';
  return 'text-[#eef1f6]';
}

export function fmtUsd(raw: string | number | null | undefined, compact = false): string {
  const num = parseFiniteNum(raw);
  if (num === null) return '—';
  const rounded = Math.abs(Number(num.toFixed(2))) === 0 ? 0 : num;
  const sign = rounded < 0 ? '-' : '';
  const abs = Math.abs(rounded);
  if (compact) {
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  }
  return `${sign}$${abs.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtSignedUsd(raw: string | number | null | undefined): string {
  const num = parseFiniteNum(raw);
  if (num === null) return '—';
  const rounded = Number(num.toFixed(2));
  if (Object.is(rounded, -0) || rounded === 0) return '$0.00';
  const prefix = rounded > 0 ? '+' : '-';
  return `${prefix}$${Math.abs(rounded).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtSignedPct(raw: string | number | null | undefined): string {
  const num = parseFiniteNum(raw);
  if (num === null) return '—';
  const rounded = Number(num.toFixed(2));
  if (Object.is(rounded, -0) || rounded === 0) return '0.00%';
  const prefix = rounded > 0 ? '+' : '-';
  return `${prefix}${Math.abs(rounded).toFixed(2)}%`;
}

export function fmtPrice(raw: string | number | null | undefined): string {
  const num = parseFiniteNum(raw);
  if (num === null) return '—';
  const sign = num < 0 ? '-' : '';
  const abs = Math.abs(num);
  if (abs === 0) return '$0.00';
  if (abs >= 1000) return `${sign}$${abs.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  if (abs >= 1) return `${sign}$${abs.toFixed(3)}`;
  if (abs >= 0.01) return `${sign}$${abs.toFixed(4)}`;
  return `${sign}$${abs.toFixed(6)}`;
}

export function fmtScore(raw: string | number | null | undefined): string {
  const num = parseFiniteNum(raw);
  return num === null ? '—' : num.toFixed(1);
}

export function shortAddr(addr: string): string {
  if (addr.length <= 14) return addr;
  return `${addr.slice(0, 6)}…${addr.slice(-4)}`;
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return 'never';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

export function isShortDir(dir: string | null | undefined): boolean {
  return (dir ?? '').toUpperCase().includes('SHORT');
}

export function isWatchDir(dir: string | null | undefined): boolean {
  return (dir ?? '').toUpperCase().includes('WATCH');
}

export function isSafeHttpsUrl(raw: string | null | undefined): boolean {
  if (!raw) return false;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

export function useLiveSocket(onTick: (tick: WsLiveTick) => void): {
  connected: boolean;
  lastTickUtc: string | null;
} {
  const [connected, setConnected] = useState(false);
  const [lastTickUtc, setLastTickUtc] = useState<string | null>(null);
  const callbackRef = useRef(onTick);
  callbackRef.current = onTick;

  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;
    let pingTimer: number | null = null;
    let backoffMs = 1500;
    let consecutivePreOpenDrops = 0;

    const clearPing = () => {
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const scheduleReconnect = () => {
      if (closed) return;
      retryTimer = window.setTimeout(connect, backoffMs);
      backoffMs = Math.min(15000, backoffMs * 1.5);
    };

    const redirectToLogin = () => {
      const next = encodeURIComponent(window.location.pathname + window.location.search);
      window.location.assign(`/login?next=${next}`);
    };

    const connect = () => {
      if (closed) return;
      let opened = false;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${proto}//${window.location.host}/ws/live?interval=2`;
      try {
        ws = new WebSocket(url);
      } catch {
        setConnected(false);
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        if (closed) return;
        opened = true;
        consecutivePreOpenDrops = 0;
        backoffMs = 1500;
        setConnected(true);
        clearPing();
        pingTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send('ping');
          }
        }, 25000);
      };

      ws.onmessage = (evt) => {
        if (closed) return;
        try {
          const msg = JSON.parse(String(evt.data)) as WsLiveTick;
          if (msg.type === 'tick') {
            setLastTickUtc(msg.ts_utc);
            callbackRef.current(msg);
          }
        } catch {
          // ignore malformed frames
        }
      };

      ws.onclose = (ev) => {
        if (closed) return;
        clearPing();
        setConnected(false);
        if (ev.code === 4401) {
          redirectToLogin();
          return;
        }
        if (!opened && ev.code === 1006) {
          consecutivePreOpenDrops += 1;
          if (consecutivePreOpenDrops >= 3) {
            // Probe authenticated endpoint to distinguish expired session (401) from transient network outage
            fetch('/api/overview', { credentials: 'same-origin' })
              .then((r) => {
                if (r.status === 401 && !closed) {
                  redirectToLogin();
                } else {
                  scheduleReconnect();
                }
              })
              .catch(() => scheduleReconnect());
            return;
          }
        }
        scheduleReconnect();
      };

      ws.onerror = () => {
        ws?.close();
      };
    };

    connect();

    return () => {
      closed = true;
      clearPing();
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      ws?.close();
    };
  }, []);

  return { connected, lastTickUtc };
}
