"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createChart, type IChartApi, type ISeriesApi, type UTCTimestamp } from "lightweight-charts";
import { ChartVectorPrimitive } from "../lib/chartPrimitives";
import {
  API_URL,
  type Candle,
  type ChartDrawing,
  type ChartDrawingPoint,
  fetchJson,
  type OverlayPoint,
  type SRZone,
  type TradeSetup,
} from "../lib/types";

type OverlayToggles = {
  ema20: boolean;
  ema50: boolean;
  vwap: boolean;
  bb: boolean;
  sr: boolean;
};

type DrawingTool = "none" | "horizontal" | "trendline" | "fibonacci" | "rectangle";

type Props = {
  candles: Candle[];
  mode: "candle" | "line";
  overlays?: Record<string, OverlayPoint[]>;
  srZones?: SRZone[];
  toggles?: OverlayToggles;
  activeSetup?: TradeSetup | null;
  exchange?: string;
  tradingsymbol?: string;
  timeframe?: string;
  isSimulated?: boolean;
  isDark?: boolean;
};

export default function PriceChart({
  candles,
  mode,
  overlays,
  srZones,
  toggles,
  activeSetup,
  exchange = "NSE",
  tradingsymbol = "NIFTY 50",
  timeframe = "5m",
  isSimulated = false,
  isDark = false,
}: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [drawTool, setDrawTool] = useState<DrawingTool>("none");
  const [pendingPt, setPendingPt] = useState<ChartDrawingPoint | null>(null);
  const [drawings, setDrawings] = useState<ChartDrawing[]>([]);

  const toolRef = useRef<DrawingTool>(drawTool);
  const pendingRef = useRef<ChartDrawingPoint | null>(pendingPt);
  const ctxRef = useRef({ exchange, tradingsymbol, timeframe });
  const chartRef = useRef<IChartApi | null>(null);
  const visibleRangeRef = useRef<{ from: number; to: number } | null>(null);
  const seriesKeyRef = useRef<string>("");

  useEffect(() => {
    toolRef.current = drawTool;
  }, [drawTool]);
  useEffect(() => {
    pendingRef.current = pendingPt;
  }, [pendingPt]);
  useEffect(() => {
    ctxRef.current = { exchange, tradingsymbol, timeframe };
  }, [exchange, tradingsymbol, timeframe]);

  const storageKey = `drawings:${exchange}:${tradingsymbol}:${timeframe}`;

  const persistLocal = useCallback(
    (next: ChartDrawing[]) => {
      try {
        window.localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {
        // Ignore storage quota errors cleanly
      }
    },
    [storageKey],
  );

  // Load persisted drawings per symbol & timeframe
  useEffect(() => {
    let active = true;
    let localItems: ChartDrawing[] = [];
    try {
      const raw = window.localStorage.getItem(storageKey);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) localItems = parsed;
      }
    } catch {
      localItems = [];
    }
    setDrawings(localItems);
    setPendingPt(null);

    const qs = new URLSearchParams({ exchange, tradingsymbol, timeframe });
    void fetchJson<{ drawings: ChartDrawing[] }>(`${API_URL}/api/chart/drawings?${qs.toString()}`)
      .then((res) => {
        if (!active) return;
        const remote = res.drawings ?? [];
        const byId = new Map<string, ChartDrawing>();
        for (const d of localItems) byId.set(d.id, d);
        for (const d of remote) byId.set(d.id, d);
        const merged = Array.from(byId.values());
        setDrawings(merged);
        persistLocal(merged);
      })
      .catch(() => {
        // Keep localStorage drawings when backend offline
      });
    return () => {
      active = false;
    };
  }, [exchange, tradingsymbol, timeframe, storageKey, persistLocal]);

  const addDrawing = useCallback(
    (item: ChartDrawing) => {
      setDrawings((prev) => {
        const next = [...prev, item];
        persistLocal(next);
        return next;
      });
      void fetchJson(`${API_URL}/api/chart/drawings`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(item),
      }).catch(() => undefined);
    },
    [persistLocal],
  );

  const undoDrawing = () => {
    setDrawings((prev) => {
      if (prev.length === 0) return prev;
      const removed = prev[prev.length - 1];
      const next = prev.slice(0, -1);
      persistLocal(next);
      void fetchJson(`${API_URL}/api/chart/drawings/${encodeURIComponent(removed.id)}`, {
        method: "DELETE",
      }).catch(() => undefined);
      return next;
    });
  };

  const clearDrawings = () => {
    const existing = drawings;
    setDrawings([]);
    setPendingPt(null);
    persistLocal([]);
    for (const d of existing) {
      void fetchJson(`${API_URL}/api/chart/drawings/${encodeURIComponent(d.id)}`, {
        method: "DELETE",
      }).catch(() => undefined);
    }
  };

  const zoomBy = (factor: number) => {
    const chart = chartRef.current;
    if (!chart) return;
    const range = chart.timeScale().getVisibleLogicalRange();
    if (!range) return;
    const span = range.to - range.from;
    const nextSpan = Math.max(12, Math.min(500, span * factor));
    const right = range.to;
    const nextRange = { from: right - nextSpan, to: right };
    visibleRangeRef.current = nextRange;
    chart.timeScale().setVisibleLogicalRange(nextRange);
  };

  const resetZoom = () => {
    const chart = chartRef.current;
    if (!chart) return;
    const total = candles.filter((bar) => bar.open && bar.high && bar.low && bar.close).length;
    if (total === 0) return;
    const nextRange =
      total > 75 ? { from: total - 75, to: total + 3 } : { from: -2, to: total + 2 };
    visibleRangeRef.current = nextRange;
    chart.timeScale().setVisibleLogicalRange(nextRange);
  };

  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const seriesKey = `${exchange}:${tradingsymbol}:${timeframe}`;
    if (seriesKeyRef.current !== seriesKey) {
      seriesKeyRef.current = seriesKey;
      visibleRangeRef.current = null;
    }

    const chart: IChartApi = createChart(node, {
      layout: {
        background: { color: isDark ? "#0b101b" : "#ffffff" },
        textColor: isDark ? "rgba(226, 232, 240, 0.7)" : "#475569",
      },
      grid: {
        vertLines: { color: isDark ? "rgba(255, 255, 255, 0.04)" : "#f1f5f9" },
        horzLines: { color: isDark ? "rgba(255, 255, 255, 0.04)" : "#f1f5f9" },
      },
      rightPriceScale: { borderColor: isDark ? "rgba(255, 255, 255, 0.08)" : "#e2e8f0" },
      timeScale: {
        borderColor: isDark ? "rgba(255, 255, 255, 0.08)" : "#e2e8f0",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 4,
        barSpacing: 9,
        minBarSpacing: 2,
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true,
      },
      handleScale: {
        axisPressedMouseMove: true,
        mouseWheel: true,
        pinch: true,
      },
      crosshair: { mode: 0 },
      autoSize: true,
    });
    chartRef.current = chart;
    const rows = candles.filter((bar) => bar.open && bar.high && bar.low && bar.close);
    let mainSeries: ISeriesApi<"Candlestick"> | ISeriesApi<"Line">;
    if (mode === "line") {
      const series = chart.addLineSeries({ color: isDark ? "#38bdf8" : "#00b386", lineWidth: 2 });
      series.setData(
        rows.map((bar) => ({ time: bar.time as UTCTimestamp, value: Number(bar.close) })),
      );
      mainSeries = series;
    } else {
      const series: ISeriesApi<"Candlestick"> = chart.addCandlestickSeries({
        upColor: "#00b386",
        downColor: "#eb5b3c",
        borderVisible: false,
        wickUpColor: "#00b386",
        wickDownColor: "#eb5b3c",
      });
      series.setData(
        rows.map((bar) => ({
          time: bar.time as UTCTimestamp,
          open: Number(bar.open),
          high: Number(bar.high),
          low: Number(bar.low),
          close: Number(bar.close),
        })),
      );
      mainSeries = series;
    }

    const addLineOverlay = (pts: OverlayPoint[] | undefined, color: string) => {
      if (!pts || pts.length === 0) return;
      const line = chart.addLineSeries({
        color,
        lineWidth: 1,
        priceLineVisible: false,
        lastValueVisible: false,
      });
      line.setData(pts.map((pt) => ({ time: pt.time as UTCTimestamp, value: pt.value })));
    };

    if (toggles?.ema20) addLineOverlay(overlays?.ema_20, "#60a5fa");
    if (toggles?.ema50) addLineOverlay(overlays?.ema_50, "#fbbf24");
    if (toggles?.vwap) addLineOverlay(overlays?.vwap, "#c084fc");
    if (toggles?.bb) {
      addLineOverlay(overlays?.bb_upper, "#64748b");
      addLineOverlay(overlays?.bb_lower, "#64748b");
    }

    if (toggles?.sr && srZones) {
      for (const zone of srZones) {
        mainSeries.createPriceLine({
          price: Number(zone.level),
          color: zone.kind === "support" ? "#3dd68c" : "#f07178",
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: true,
          title: zone.kind === "support" ? "S" : "R",
        });
      }
    }

    if (activeSetup && activeSetup.status === "actionable") {
      if (activeSetup.entry_low) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.entry_low),
          color: "#60a5fa",
          lineWidth: 1,
          lineStyle: 0,
          axisLabelVisible: true,
          title: "ENTRY",
        });
      }
      if (activeSetup.entry_high && activeSetup.entry_high !== activeSetup.entry_low) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.entry_high),
          color: "#93c5fd",
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: false,
          title: "ENTRY HI",
        });
      }
      if (activeSetup.stop_loss) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.stop_loss),
          color: "#f07178",
          lineWidth: 2,
          lineStyle: 0,
          axisLabelVisible: true,
          title: "STOP",
        });
      }
      if (activeSetup.target_1) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.target_1),
          color: "#3dd68c",
          lineWidth: 2,
          lineStyle: 0,
          axisLabelVisible: true,
          title: "T1",
        });
      }
      if (activeSetup.target_2) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.target_2),
          color: "#22c55e",
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "T2",
        });
      }
      if (activeSetup.target_3) {
        mainSeries.createPriceLine({
          price: Number(activeSetup.target_3),
          color: "#16a34a",
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "T3",
        });
      }
    }

    // Render saved drawing primitives
    const attachedPrimitives: ChartVectorPrimitive[] = [];
    for (const d of drawings) {
      if (d.kind === "horizontal" && d.points[0]) {
        mainSeries.createPriceLine({
          price: d.points[0].price,
          color: d.color || "#38bdf8",
          lineWidth: 1,
          lineStyle: 1,
          axisLabelVisible: true,
          title: d.label || "H-LINE",
        });
      } else {
        const prim = new ChartVectorPrimitive(d);
        mainSeries.attachPrimitive(prim);
        attachedPrimitives.push(prim);
      }
    }

    const volumes = rows.filter((bar) => bar.volume !== null);
    if (volumes.length > 0) {
      const volume = chart.addHistogramSeries({
        priceFormat: { type: "volume" },
        priceScaleId: "volume",
      });
      chart.priceScale("volume").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      volume.setData(
        volumes.map((bar) => ({
          time: bar.time as UTCTimestamp,
          value: Number(bar.volume),
          color: Number(bar.close) >= Number(bar.open) ? "#1f6b45" : "#7a3036",
        })),
      );
    }

    chart.subscribeClick((param) => {
      const activeTool = toolRef.current;
      if (activeTool === "none" || !param.point || param.time == null) return;
      const priceVal = mainSeries.coordinateToPrice(param.point.y);
      if (priceVal === null || !Number.isFinite(priceVal)) return;
      const tVal = typeof param.time === "number" ? param.time : Number(param.time);
      if (!Number.isFinite(tVal)) return;

      const clickPt: ChartDrawingPoint = {
        time: tVal,
        price: Number(Number(priceVal).toFixed(2)),
      };
      const meta = ctxRef.current;
      if (activeTool === "horizontal") {
        addDrawing({
          id: `draw-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          exchange: meta.exchange,
          tradingsymbol: meta.tradingsymbol,
          timeframe: meta.timeframe,
          kind: "horizontal",
          points: [clickPt],
          label: `LVL ${clickPt.price}`,
          color: "#38bdf8",
        });
        setDrawTool("none");
        return;
      }

      const first = pendingRef.current;
      if (!first) {
        setPendingPt(clickPt);
        return;
      }
      const colors: Record<Exclude<DrawingTool, "none" | "horizontal">, string> = {
        trendline: "#60a5fa",
        fibonacci: "#fbbf24",
        rectangle: "#a78bfa",
      };
      addDrawing({
        id: `draw-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        exchange: meta.exchange,
        tradingsymbol: meta.tradingsymbol,
        timeframe: meta.timeframe,
        kind: activeTool,
        points: [first, clickPt],
        label: activeTool.toUpperCase(),
        color: colors[activeTool],
      });
      setPendingPt(null);
      setDrawTool("none");
    });

    if (visibleRangeRef.current) {
      chart.timeScale().setVisibleLogicalRange(visibleRangeRef.current);
    } else if (rows.length > 75) {
      const initialRange = { from: rows.length - 75, to: rows.length + 3 };
      visibleRangeRef.current = initialRange;
      chart.timeScale().setVisibleLogicalRange(initialRange);
    } else {
      chart.timeScale().fitContent();
    }

    const onRangeChange = (range: { from: number; to: number } | null) => {
      if (range) visibleRangeRef.current = range;
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(onRangeChange);

    return () => {
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRangeChange);
      chartRef.current = null;
      for (const p of attachedPrimitives) {
        try {
          mainSeries.detachPrimitive(p);
        } catch {
          // Ignore teardown detach errors
        }
      }
      chart.remove();
    };
  }, [candles, mode, overlays, srZones, toggles, activeSetup, drawings, addDrawing, exchange, tradingsymbol, timeframe, isDark]);

  return (
    <div className="relative">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-white/[0.08] px-4 py-2 text-[11px] text-white/55">
        <span>Draw:</span>
        {(
          [
            { key: "none", label: "Pan" },
            { key: "horizontal", label: "H-Line" },
            { key: "trendline", label: "Trendline" },
            { key: "fibonacci", label: "Fib Retrace" },
            { key: "rectangle", label: "Rectangle" },
          ] as const
        ).map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => {
              setDrawTool(item.key);
              setPendingPt(null);
            }}
            className={`rounded-lg px-2 py-0.5 transition-all ${
              drawTool === item.key ? "glass-pill-active" : "glass-btn text-white/60"
            }`}
          >
            {item.label}
          </button>
        ))}
        {drawings.length > 0 ? (
          <>
            <button
              type="button"
              onClick={undoDrawing}
              className="glass-btn px-2 py-0.5"
            >
              Undo ({drawings.length})
            </button>
            <button
              type="button"
              onClick={clearDrawings}
              className="glass-btn px-2 py-0.5 hover:text-down"
            >
              Clear
            </button>
          </>
        ) : null}
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            onClick={() => zoomBy(0.7)}
            title="Zoom in"
            className="glass-btn px-2 py-0.5 font-mono"
          >
            +
          </button>
          <button
            type="button"
            onClick={() => zoomBy(1.4)}
            title="Zoom out"
            className="glass-btn px-2 py-0.5 font-mono"
          >
            -
          </button>
          <button
            type="button"
            onClick={resetZoom}
            title="Reset zoom to last 75 candles"
            className="glass-btn px-2 py-0.5"
          >
            Reset
          </button>
        </div>
        {drawTool !== "none" ? (
          <span className="text-amber-300">
            {drawTool === "horizontal"
              ? "Click chart to place horizontal level"
              : pendingPt
                ? `Anchor 1 @ ${pendingPt.price} — click 2nd point`
                : "Click 1st anchor point on chart"}
          </span>
        ) : null}
        {activeSetup && activeSetup.status === "actionable" ? (
          <span className="rounded-full border border-up/40 bg-up/10 px-2 py-0.5 text-[10px] text-up">
            Overlay: {activeSetup.setup_type} ({activeSetup.entry_low} / STOP {activeSetup.stop_loss} / T1 {activeSetup.target_1})
          </span>
        ) : null}
      </div>
      <div className="relative h-[420px] w-full">
        <div ref={ref} className="h-full w-full" />
        {isSimulated ? (
          <div
            className={`pointer-events-none absolute bottom-3 left-3 z-10 rounded-lg border px-2.5 py-1 text-[10px] font-semibold uppercase tracking-widest backdrop-blur-md ${
              isDark
                ? "border-amber-300/40 bg-[#060911]/85 text-amber-300"
                : "border-amber-300 bg-amber-50/95 text-amber-800"
            }`}
          >
            SIMULATED / FIXTURE DATA — NOT LIVE MARKET
          </div>
        ) : null}
      </div>
    </div>
  );
}
