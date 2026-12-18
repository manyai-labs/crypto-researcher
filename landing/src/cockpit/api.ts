import { useEffect, useRef, useState } from 'react';
import type { WsLiveTick } from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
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
      const parsed = (await res.json()) as { detail?: string };
      if (parsed.detail) detail = parsed.detail;
    } catch {
      // keep status fallback
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export function fmtUsd(raw: string | number | null | undefined, compact = false): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const num = Number(raw);
  if (!Number.isFinite(num)) return '—';
  const sign = num < 0 ? '-' : '';
  const abs = Math.abs(num);
  if (compact) {
    if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
    if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  }
  return `${sign}$${abs.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtSignedUsd(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const num = Number(raw);
  if (!Number.isFinite(num)) return '—';
  const prefix = num > 0 ? '+' : num < 0 ? '-' : '';
  return `${prefix}$${Math.abs(num).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtSignedPct(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const num = Number(raw);
  if (!Number.isFinite(num)) return '—';
  const prefix = num > 0 ? '+' : '';
  return `${prefix}${num.toFixed(2)}%`;
}

export function fmtPrice(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === '') return '—';
  const num = Number(raw);
  if (!Number.isFinite(num)) return '—';
  if (num >= 1000) return `$${num.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  if (num >= 1) return `$${num.toFixed(3)}`;
  if (num >= 0.01) return `$${num.toFixed(4)}`;
  return `$${num.toFixed(6)}`;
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

    const clearPing = () => {
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${proto}//${window.location.host}/ws/live?interval=2`;
      try {
        ws = new WebSocket(url);
      } catch {
        setConnected(false);
        return;
      }

      ws.onopen = () => {
        if (closed) return;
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
          return;
        }
        retryTimer = window.setTimeout(connect, backoffMs);
        backoffMs = Math.min(15000, backoffMs * 1.5);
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
