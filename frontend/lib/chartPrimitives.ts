import type {
  ISeriesPrimitive,
  ISeriesPrimitivePaneRenderer,
  ISeriesPrimitivePaneView,
  SeriesAttachedParameter,
  SeriesType,
  Time,
  UTCTimestamp,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import type { ChartDrawing } from "./types";

const FIB_RATIOS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1] as const;

class VectorDrawingRenderer implements ISeriesPrimitivePaneRenderer {
  private readonly _drawing: ChartDrawing;
  private readonly _param: SeriesAttachedParameter<Time, SeriesType>;

  constructor(drawing: ChartDrawing, param: SeriesAttachedParameter<Time, SeriesType>) {
    this._drawing = drawing;
    this._param = param;
  }

  draw(target: CanvasRenderingTarget2D): void {
    const pts = this._drawing.points;
    if (pts.length < 2) return;
    const p1 = pts[0];
    const p2 = pts[1];
    const ts = this._param.chart.timeScale();
    const x1 = ts.timeToCoordinate(p1.time as UTCTimestamp);
    const x2 = ts.timeToCoordinate(p2.time as UTCTimestamp);
    const y1 = this._param.series.priceToCoordinate(p1.price);
    const y2 = this._param.series.priceToCoordinate(p2.price);
    if (x1 === null || x2 === null || y1 === null || y2 === null) return;

    target.useMediaCoordinateSpace(({ context: ctx }) => {
      ctx.save();
      const color = this._drawing.color || "#60a5fa";
      if (this._drawing.kind === "trendline") {
        ctx.strokeStyle = color;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(x1, y1, 3, 0, Math.PI * 2);
        ctx.arc(x2, y2, 3, 0, Math.PI * 2);
        ctx.fill();
      } else if (this._drawing.kind === "rectangle") {
        const left = Math.min(x1, x2);
        const top = Math.min(y1, y2);
        const w = Math.max(4, Math.abs(x2 - x1));
        const h = Math.max(4, Math.abs(y2 - y1));
        ctx.fillStyle = "rgba(167, 139, 250, 0.14)";
        ctx.fillRect(left, top, w, h);
        ctx.strokeStyle = color || "#a78bfa";
        ctx.lineWidth = 1.5;
        ctx.strokeRect(left, top, w, h);
      } else if (this._drawing.kind === "fibonacci") {
        const left = Math.min(x1, x2);
        const right = Math.max(x1, x2, left + 60);
        const diff = p2.price - p1.price;
        ctx.font = "10px monospace";
        for (const r of FIB_RATIOS) {
          const levelPrice = p2.price - diff * r;
          const y = this._param.series.priceToCoordinate(levelPrice);
          if (y === null) continue;
          ctx.strokeStyle = r === 0.618 || r === 0.5 ? "#fbbf24" : "#64748b";
          ctx.lineWidth = r === 0.618 ? 1.5 : 1;
          ctx.setLineDash(r === 0 || r === 1 ? [] : [4, 3]);
          ctx.beginPath();
          ctx.moveTo(left, y);
          ctx.lineTo(right, y);
          ctx.stroke();
          ctx.fillStyle = "#cbd5e1";
          ctx.fillText(`${(r * 100).toFixed(1)}% (${levelPrice.toFixed(2)})`, left + 4, y - 3);
        }
      }
      ctx.restore();
    });
  }
}

class VectorDrawingPaneView implements ISeriesPrimitivePaneView {
  private readonly _drawing: ChartDrawing;
  private readonly _param: SeriesAttachedParameter<Time, SeriesType>;

  constructor(drawing: ChartDrawing, param: SeriesAttachedParameter<Time, SeriesType>) {
    this._drawing = drawing;
    this._param = param;
  }

  zOrder(): "top" {
    return "top";
  }

  renderer(): ISeriesPrimitivePaneRenderer | null {
    return new VectorDrawingRenderer(this._drawing, this._param);
  }
}

export class ChartVectorPrimitive implements ISeriesPrimitive<Time> {
  private _drawing: ChartDrawing;
  private _attached: SeriesAttachedParameter<Time, SeriesType> | null = null;

  constructor(drawing: ChartDrawing) {
    this._drawing = drawing;
  }

  attached(param: SeriesAttachedParameter<Time, SeriesType>): void {
    this._attached = param;
    param.requestUpdate();
  }

  detached(): void {
    this._attached = null;
  }

  updateAllViews(): void {}

  paneViews(): readonly ISeriesPrimitivePaneView[] {
    if (!this._attached || this._drawing.kind === "horizontal") return [];
    return [new VectorDrawingPaneView(this._drawing, this._attached)];
  }
}

