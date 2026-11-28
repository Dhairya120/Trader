"use client";

import { useEffect, useRef } from "react";
import { createChart, type IChartApi, type ISeriesApi, type UTCTimestamp } from "lightweight-charts";
import type { Candle } from "../lib/types";

type Props = {
  candles: Candle[];
  mode: "candle" | "line";
};

export default function PriceChart({ candles, mode }: Props) {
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
    if (mode === "line") {
      const series = chart.addLineSeries({ color: "#d7dee8", lineWidth: 2 });
      series.setData(
        rows.map((bar) => ({ time: bar.time as UTCTimestamp, value: Number(bar.close) })),
      );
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
  }, [candles, mode]);

  return <div ref={ref} className="h-[420px] w-full" />;
}
