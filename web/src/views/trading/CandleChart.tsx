/**
 * Candle chart (lazy chunk). lightweight-charts plots numbers, so prices are converted to JS
 * numbers here for chart geometry only; every price shown as text (OHLC legend, markers) is
 * rendered from the API's decimal strings.
 */
import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  CrosshairMode,
  LineStyle,
  type IChartApi,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Candle, CandleSeries, Position } from "../../api/types";
import { usePrefs } from "../../app/prefs";
import Big from "big.js";
import { fmtNum, fmtPrice, toBig } from "../../lib/decimal";
import { fmtDateTime } from "../../lib/time";
import { s } from "../../i18n";

function css(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// lightweight-charts renders time in UTC; shifting by +7 h makes its axis and crosshair read WIB.
const WIB_S = 7 * 3600;
const toTime = (iso: string) => (Math.floor(Date.parse(iso) / 1000) + WIB_S) as UTCTimestamp;

/** Decimal places used by the candle strings, for axis labels. */
function decimalsOf(candles: readonly Candle[]): number {
  let dp = 0;
  for (const c of candles.slice(-20)) dp = Math.max(dp, c.close.split(".")[1]?.length ?? 0);
  return Math.min(dp, 8);
}

function groupNumber(text: string): string {
  const [int = "", frac] = text.split(".");
  const g = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return frac === undefined ? g : `${g}.${frac}`;
}
// Chart geometry only (see file comment); never used for text or arithmetic on money.
const geom = (v: string) => Number(v);

/** Marker time snapped to the candle that contains it, or null when outside the window. */
function snap(candles: readonly Candle[], iso: string): UTCTimestamp | null {
  const t = toTime(iso);
  let found: UTCTimestamp | null = null;
  for (const c of candles) {
    const ct = toTime(c.open_time);
    if (ct <= t) found = ct;
    else break;
  }
  return found;
}

/** True when a price lies within the candle range widened by one range on each side. */
function inRange(candles: readonly Candle[]): (price: string) => boolean {
  let lo: Big | null = null;
  let hi: Big | null = null;
  for (const c of candles) {
    const l = toBig(c.low);
    const h = toBig(c.high);
    if (l && (lo === null || l.lt(lo))) lo = l;
    if (h && (hi === null || h.gt(hi))) hi = h;
  }
  return (price) => {
    const p = toBig(price);
    if (!p || lo === null || hi === null) return false;
    const span = hi.minus(lo);
    return p.gte(lo.minus(span)) && p.lte(hi.plus(span));
  };
}

function themeOptions() {
  return {
    layout: {
      background: { type: ColorType.Solid, color: css("--bg") },
      textColor: css("--muted"),
      fontFamily: '"TAOS Mono", ui-monospace, monospace',
      fontSize: 12,
      attributionLogo: false,
    },
    grid: { vertLines: { color: css("--line"), style: LineStyle.Dotted }, horzLines: { color: css("--line"), style: LineStyle.Dotted } },
    rightPriceScale: { borderColor: css("--line") },
    timeScale: { borderColor: css("--line"), timeVisible: true, secondsVisible: false },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: { color: css("--line-strong"), labelBackgroundColor: css("--pri") },
      horzLine: { color: css("--line-strong"), labelBackgroundColor: css("--pri") },
    },
  };
}

interface Props {
  series: CandleSeries;
  position: Position | undefined;
}

export default function CandleChart({ series, position }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const { prefs } = usePrefs();
  const [hover, setHover] = useState<Candle | null>(null);
  const byTime = useMemo(() => new Map(series.candles.map((c) => [toTime(c.open_time) as number, c])), [series.candles]);
  const last = series.candles[series.candles.length - 1] ?? null;
  const byTimeRef = useRef(byTime);
  useEffect(() => {
    byTimeRef.current = byTime;
  }, [byTime]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const chart = createChart(el, { ...themeOptions(), autoSize: true });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: css("--profit"),
      downColor: css("--loss"),
      borderVisible: false,
      wickUpColor: css("--profit"),
      wickDownColor: css("--loss"),
      priceLineVisible: false,
    });
    chartRef.current = chart;
    seriesRef.current = candles;
    chart.subscribeCrosshairMove((param) => {
      const t = param.time as number | undefined;
      setHover(t === undefined ? null : (byTimeRef.current.get(t) ?? null));
    });
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, []);


  // Re-read colours when the scheme changes.
  useEffect(() => {
    const raf = requestAnimationFrame(() => {
      chartRef.current?.applyOptions(themeOptions());
      seriesRef.current?.applyOptions({ upColor: css("--profit"), downColor: css("--loss"), wickUpColor: css("--profit"), wickDownColor: css("--loss") });
    });
    return () => cancelAnimationFrame(raf);
  }, [prefs.scheme]);

  useEffect(() => {
    const s = seriesRef.current;
    if (!s) return;
    s.setData(series.candles.map((c) => ({ time: toTime(c.open_time), open: geom(c.open), high: geom(c.high), low: geom(c.low), close: geom(c.close) })));
    const markers: SeriesMarker<Time>[] = [];
    for (const m of series.markers) {
      if (m.kind === "stop" || !m.at) continue;
      const time = snap(series.candles, m.at);
      if (time === null) continue;
      const entry = m.kind === "entry";
      markers.push({
        time,
        position: m.side === "buy" ? "belowBar" : "aboveBar",
        shape: m.side === "buy" ? "arrowUp" : "arrowDown",
        color: entry ? css("--pri") : css("--info"),
        text: entry ? "E" : "X",
      });
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    const plugin = createSeriesMarkers(s, markers);
    // Price lines far outside the candles would squash or mislabel the axis; list them instead.
    const visible = inRange(series.candles);
    const lines = [
      ...series.markers
        .filter((m) => m.kind === "stop" && visible(m.price))
        .map((m) => s.createPriceLine({ price: geom(m.price), color: css("--loss"), lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: true, title: "stop" })),
      ...(position?.avg_entry && visible(position.avg_entry)
        ? [s.createPriceLine({ price: geom(position.avg_entry), color: css("--pri"), lineStyle: LineStyle.Dotted, lineWidth: 1, axisLabelVisible: true, title: `entry ${position.side}` })]
        : []),
      ...(position?.liquidation_price && visible(position.liquidation_price)
        ? [s.createPriceLine({ price: geom(position.liquidation_price), color: css("--warn"), lineStyle: LineStyle.SparseDotted, lineWidth: 1, axisLabelVisible: true, title: "liq" })]
        : []),
    ];
    const dp = decimalsOf(series.candles);
    chartRef.current?.applyOptions({ localization: { priceFormatter: (p: number) => groupNumber(p.toFixed(dp)) } });
    chartRef.current?.timeScale().fitContent();
    return () => {
      // On unmount the chart effect (declared first) has already disposed the chart.
      if (!chartRef.current) return;
      plugin.detach();
      for (const l of lines) s.removePriceLine(l);
    };
  }, [series, position, prefs.scheme]);

  const shown = hover ?? last;
  const visible = useMemo(() => inRange(series.candles), [series.candles]);
  const offRange = [
    ...series.markers.filter((m) => m.kind === "stop" && !visible(m.price)).map((m) => `stop ${fmtPrice(m.price, series.symbol)}`),
    ...(position?.avg_entry && !visible(position.avg_entry) ? [`entry ${fmtPrice(position.avg_entry, series.symbol)}`] : []),
  ];
  return (
    <div>
      <div className="flex flex-wrap gap-x-2 text-muted" aria-live="off">
        <span className="text-bright">{series.symbol}</span>
        <span>{series.timeframe}</span>
        {shown ? (
          <>
            <span>{fmtDateTime(shown.open_time)}</span>
            <span>
              O <span className="text-fg">{fmtPrice(shown.open, series.symbol)}</span>
            </span>
            <span>
              H <span className="text-fg">{fmtPrice(shown.high, series.symbol)}</span>
            </span>
            <span>
              L <span className="text-fg">{fmtPrice(shown.low, series.symbol)}</span>
            </span>
            <span>
              C <span className="text-bright">{fmtPrice(shown.close, series.symbol)}</span>
            </span>
            <span>
              V <span className="text-fg">{fmtNum(shown.volume)}</span>
            </span>
          </>
        ) : null}
      </div>
      {offRange.length ? (
        <p className="m-0 text-muted">
          <span className="text-warn">⚠</span> {s.trading.offRange}: {offRange.join(" · ")}
        </p>
      ) : null}
      <div ref={box} className="h-[22lh] w-full md:h-[24lh]" role="img" aria-label={`Grafik candle ${series.symbol} ${series.timeframe}, ${series.candles.length} candle`} />
    </div>
  );
}
