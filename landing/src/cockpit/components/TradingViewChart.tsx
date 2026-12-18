import { useEffect, useRef, useState } from 'react';
import type { ChartPayload } from '../types';

interface LwcSeries {
  setData: (data: unknown[]) => void;
  createPriceLine: (opts: Record<string, unknown>) => unknown;
}

interface LwcChart {
  addCandlestickSeries: (opts: Record<string, unknown>) => LwcSeries;
  addHistogramSeries: (opts: Record<string, unknown>) => LwcSeries;
  addLineSeries: (opts: Record<string, unknown>) => LwcSeries;
  timeScale: () => { fitContent: () => void };
  applyOptions: (opts: Record<string, unknown>) => void;
  remove: () => void;
}

interface LwcGlobal {
  createChart: (el: HTMLElement, opts: Record<string, unknown>) => LwcChart;
  ColorType?: { Solid: string };
  LineStyle?: { Dashed: number; Dotted: number; Solid: number };
}

declare global {
  interface Window {
    LightweightCharts?: LwcGlobal;
  }
}

export interface OverlayState {
  ema20: boolean;
  ema50: boolean;
  vwap: boolean;
}

export function TradingViewChart({
  chart,
  overlays,
  entryPrice,
  stopPrice,
  tp1Price,
  targetPrice,
  height = 310,
}: {
  chart: ChartPayload | null;
  overlays: OverlayState;
  entryPrice?: string | null;
  stopPrice?: string | null;
  tp1Price?: string | null;
  targetPrice?: string | null;
  height?: number;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [lwcReady, setLwcReady] = useState<boolean>(
    () => typeof window !== 'undefined' && typeof window.LightweightCharts?.createChart === 'function'
  );

  useEffect(() => {
    if (lwcReady) return;
    let attempts = 0;
    const timer = window.setInterval(() => {
      attempts += 1;
      if (typeof window.LightweightCharts?.createChart === 'function') {
        setLwcReady(true);
        window.clearInterval(timer);
      } else if (attempts > 40) {
        window.clearInterval(timer);
      }
    }, 80);
    return () => window.clearInterval(timer);
  }, [lwcReady]);

  useEffect(() => {
    const el = containerRef.current;
    const LWC = window.LightweightCharts;
    if (!el || !lwcReady || !LWC || !chart || !chart.candles.length) return;

    el.innerHTML = '';
    const width = Math.max(280, el.clientWidth || 640);
    const tv = LWC.createChart(el, {
      width,
      height,
      layout: {
        background: { type: LWC.ColorType?.Solid ?? 'solid', color: '#090d15' },
        textColor: '#8490a6',
        fontFamily: '"JetBrains Mono", ui-monospace, monospace',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(255, 255, 255, 0.04)' },
        horzLines: { color: 'rgba(255, 255, 255, 0.05)' },
      },
      crosshair: {
        vertLine: { color: 'rgba(56, 189, 248, 0.45)', labelBackgroundColor: '#111622' },
        horzLine: { color: 'rgba(56, 189, 248, 0.45)', labelBackgroundColor: '#111622' },
      },
      rightPriceScale: {
        borderColor: 'rgba(255, 255, 255, 0.08)',
      },
      timeScale: {
        borderColor: 'rgba(255, 255, 255, 0.08)',
        timeVisible: true,
        secondsVisible: false,
      },
    });

    const candles = tv.addCandlestickSeries({
      upColor: '#10b981',
      downColor: '#f43f5e',
      borderUpColor: '#34d399',
      borderDownColor: '#fb7185',
      wickUpColor: '#34d399',
      wickDownColor: '#fb7185',
    });

    candles.setData(
      chart.candles.map((c) => ({
        time: c.time,
        open: Number(c.o),
        high: Number(c.h),
        low: Number(c.l),
        close: Number(c.c),
      }))
    );

    const hasVol = chart.candles.some((c) => Number(c.v) > 0);
    if (hasVol) {
      const vol = tv.addHistogramSeries({
        priceFormat: { type: 'volume' },
        priceScaleId: '',
        scaleMargins: { top: 0.82, bottom: 0 },
      });
      vol.setData(
        chart.candles.map((c) => ({
          time: c.time,
          value: Number(c.v),
          color: Number(c.c) >= Number(c.o) ? 'rgba(16, 185, 129, 0.24)' : 'rgba(244, 63, 94, 0.24)',
        }))
      );
    }

    const addOverlayLine = (
      points: Array<{ time: number; value: string }> | undefined,
      color: string,
      title: string
    ) => {
      if (!points || !points.length) return;
      const line = tv.addLineSeries({
        color,
        lineWidth: 1.5,
        priceLineVisible: false,
        lastValueVisible: false,
        title,
      });
      line.setData(points.map((pt) => ({ time: pt.time, value: Number(pt.value) })));
    };

    if (overlays.ema20) addOverlayLine(chart.indicators?.ema20, '#38bdf8', 'EMA20');
    if (overlays.ema50) addOverlayLine(chart.indicators?.ema50, '#f59e0b', 'EMA50');
    if (overlays.vwap) addOverlayLine(chart.indicators?.vwap, '#e2e8f0', 'VWAP');

    const dashed = LWC.LineStyle?.Dashed ?? 2;
    const addLevel = (raw: string | null | undefined, color: string, title: string) => {
      if (!raw) return;
      const val = Number(raw);
      if (!Number.isFinite(val) || val <= 0) return;
      candles.createPriceLine({
        price: val,
        color,
        lineWidth: 1,
        lineStyle: dashed,
        axisLabelVisible: true,
        title,
      });
    };

    addLevel(entryPrice, '#94a3b8', 'ENTRY');
    addLevel(stopPrice ?? chart.invalidation_price_usd, '#f43f5e', 'STOP');
    addLevel(tp1Price, '#38bdf8', 'TP1');
    addLevel(targetPrice, '#10b981', 'TP2');

    tv.timeScale().fitContent();

    const ro = new ResizeObserver((entries) => {
      const box = entries[0]?.contentRect;
      if (box && box.width > 120) {
        tv.applyOptions({ width: Math.floor(box.width) });
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      tv.remove();
    };
  }, [chart, lwcReady, overlays.ema20, overlays.ema50, overlays.vwap, entryPrice, stopPrice, tp1Price, targetPrice, height]);

  return (
    <div
      ref={containerRef}
      data-testid="spotlight-tv-chart"
      style={{ minHeight: `${height}px` }}
      className="relative w-full overflow-hidden rounded-lg border border-white/[0.08] bg-[#090d15]"
    >
      {!chart || !chart.candles.length ? (
        <div className="flex h-[310px] items-center justify-center font-mono text-xs text-[#8490a6]">
          Loading market candles…
        </div>
      ) : null}
    </div>
  );
}

export function MiniSparkline({
  candles,
  positive,
}: {
  candles: Array<{ o: string; h: string; l: string; c: string }> | undefined;
  positive: boolean;
}) {
  if (!candles || candles.length < 2) {
    return (
      <div
        data-testid="opp-mini-chart"
        className="flex h-11 w-full items-center justify-center rounded border border-white/[0.05] bg-[#090d15] font-mono text-[10px] text-[#6b768c]"
      >
        <svg viewBox="0 0 120 36" className="h-9 w-full" aria-hidden="true">
          <rect x="4" y="17" width="112" height="2" rx="1" fill="rgba(255,255,255,0.12)" />
        </svg>
      </div>
    );
  }
  const vals = candles.slice(-24).map((c) => Number(c.c)).filter((n) => Number.isFinite(n));
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const span = max - min || 1;
  const stroke = positive ? '#34d399' : '#fb7185';
  const fill = positive ? 'rgba(16,185,129,0.22)' : 'rgba(244,63,94,0.22)';
  const step = 112 / Math.max(1, vals.length - 1);
  const pts = vals.map((v, idx) => `${(4 + idx * step).toFixed(1)},${(32 - ((v - min) / span) * 26).toFixed(1)}`).join(' ');
  return (
    <div data-testid="opp-mini-chart" className="h-11 w-full overflow-hidden rounded border border-white/[0.06] bg-[#090d15] px-1 py-1">
      <svg viewBox="0 0 120 36" className="h-full w-full" aria-hidden="true">
        {vals.map((v, idx) => {
          const y = 32 - ((v - min) / span) * 26;
          return (
            <rect
              key={idx}
              x={3 + idx * step}
              y={y}
              width={Math.max(1.5, step * 0.45)}
              height={Math.max(1.5, 34 - y)}
              fill={fill}
            />
          );
        })}
        <polyline fill="none" stroke={stroke} strokeWidth="1.6" points={pts} />
      </svg>
    </div>
  );
}
