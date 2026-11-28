"use client";

import { useEffect, useRef } from "react";
import { createChart, type IChartApi, type ISeriesApi, type UTCTimestamp } from "lightweight-charts";
import type { Candle, OverlayPoint, SRZone, TradeSetup } from "../lib/types";

type OverlayToggles = {
  ema20: boolean;
  ema50: boolean;
  vwap: boolean;
  bb: boolean;
  sr: boolean;
};

type Props = {
  candles: Candle[];
  mode: "candle" | "line";
  overlays?: Record<string, OverlayPoint[]>;
  srZones?: SRZone[];
  toggles?: OverlayToggles;
  activeSetup?: TradeSetup | null;
};

export default function PriceChart({
  candles,
  mode,
  overlays,
  srZones,
  toggles,
  activeSetup,
}: Props) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const chart: IChartApi = createChart(node, {
      layout: { background: { color: "#14181f" }, textColor: "#8b97a8" },
      grid: { vertLines: { color: "#222833" }, horzLines: { color: "#222833" } },
      rightPriceScale: { borderColor: "#2a3140" },
      timeScale: { borderColor: "#2a3140", timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
      autoSize: true,
    });
    const rows = candles.filter((bar) => bar.open && bar.high && bar.low && bar.close);
    let mainSeries: ISeriesApi<"Candlestick"> | ISeriesApi<"Line">;
    if (mode === "line") {
      const series = chart.addLineSeries({ color: "#d7dee8", lineWidth: 2 });
      series.setData(
        rows.map((bar) => ({ time: bar.time as UTCTimestamp, value: Number(bar.close) })),
      );
      mainSeries = series;
    } else {
      const series: ISeriesApi<"Candlestick"> = chart.addCandlestickSeries({
        upColor: "#3dd68c",
        downColor: "#f07178",
        borderVisible: false,
        wickUpColor: "#3dd68c",
        wickDownColor: "#f07178",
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
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [candles, mode, overlays, srZones, toggles, activeSetup]);

  return <div ref={ref} className="h-[420px] w-full" />;
}
