import { useCandles } from "../../api/queries";
import type { Overview, Quote } from "../../api/types";
import type { PanelDef } from "../../app/terminal";
import { fmt } from "../../i18n";
import { term } from "../../i18n/term";
import { fmtPrice, toBig } from "../../lib/decimal";
import { feedHealth, QUOTE_STALE_S } from "../../lib/health";
import { fmtAgeSeconds } from "../../lib/time";
import { Signed, direction } from "../../ui/Signed";
import { Spark } from "../../ui/Spark";
import { NotAvailable } from "../../ui/States";
import { useFlash } from "../../ui/useFlash";
import { TermPanel } from "./TermPanel";

const PREFERRED = "BTC/USDT";
const TIMEFRAME = "1m";
const SPARK_CELLS = 40;

/** BTC/USDT when the daemon quotes it, else the first quoted symbol. */
export function pickQuote(quotes: readonly Quote[]): Quote | null {
  return quotes.find((q) => q.symbol === PREFERRED) ?? quotes[0] ?? null;
}

/** ask − bid as a decimal string; null without both sides. */
export function spreadOf(q: Quote): string | null {
  const bid = toBig(q.bid);
  const ask = toBig(q.ask);
  return bid === null || ask === null ? null : ask.minus(bid).toFixed();
}

/** Change from the first candle's open to the last close of the loaded window. */
export function windowChange(candles: readonly { open: string; close: string }[]): { abs: string; pct: string } | null {
  const first = toBig(candles[0]?.open);
  const last = toBig(candles[candles.length - 1]?.close);
  if (first === null || last === null || first.eq(0)) return null;
  const abs = last.minus(first);
  return { abs: abs.toFixed(), pct: abs.div(first).times(100).toFixed(4) };
}

function Candles({ profile, symbol }: { profile: string; symbol: string }) {
  const q = useCandles(profile, symbol, TIMEFRAME);
  const candles = q.data?.data.candles ?? [];
  if (q.isPending) return null;
  if (candles.length === 0) return <p className="m-0 text-muted">{fmt(term.pasar.noCandles, { tf: TIMEFRAME })}</p>;
  const change = windowChange(candles);
  const label = fmt(term.pasar.closes, { n: candles.length, tf: TIMEFRAME });
  return (
    <div className="min-w-0">
      <div className="overflow-hidden whitespace-nowrap" title={label}>
        <Spark values={candles.map((c) => c.close)} cells={SPARK_CELLS} label={label} tone={direction(change?.abs ?? null)} />
      </div>
      {change ? (
        <div className="flex flex-wrap gap-x-1" data-testid="pasar-window">
          <span className="text-muted">{fmt(term.pasar.window, { n: candles.length, tf: TIMEFRAME })}</span>
          <Signed value={change.abs} />
          <Signed value={change.pct} pct glyph={false} />
        </div>
      ) : null}
    </div>
  );
}

function Body({ ov, quote }: { ov: Overview; quote: Quote }) {
  const flash = useFlash(quote.last);
  const spread = spreadOf(quote);
  const stale = quote.age_s !== null && quote.age_s > QUOTE_STALE_S;
  const feed = feedHealth(ov.market_data);
  return (
    <>
      <div className="flex flex-wrap items-baseline gap-x-1">
        <span className={`text-[1.6em] font-bold leading-[1.15] text-bright ${flash}`} data-testid="pasar-last">
          {fmtPrice(quote.last, quote.symbol)}
        </span>
        <span className={stale ? "text-warn" : "text-muted"}>
          {term.pasar.age} {fmtAgeSeconds(quote.age_s)} · feed {feed.text}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-2 text-fg">
        <span>
          <span className="text-muted">{term.pasar.bid}</span> {fmtPrice(quote.bid, quote.symbol)}
        </span>
        <span>
          <span className="text-muted">{term.pasar.ask}</span> {fmtPrice(quote.ask, quote.symbol)}
        </span>
        <span>
          <span className="text-muted">{term.pasar.spread}</span> {spread === null ? "-" : fmtPrice(spread, quote.symbol)}
        </span>
      </div>
      <Candles profile={ov.profile} symbol={quote.symbol} />
    </>
  );
}

export function MarketPanel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  const quote = ov.market_data.available ? pickQuote(ov.market_data.quotes) : null;
  const title = quote ? `${quote.symbol} · ${TIMEFRAME}` : undefined;
  return (
    <TermPanel panel={panel} title={title}>
      {quote ? <Body ov={ov} quote={quote} /> : <NotAvailable>{ov.market_data.reason ?? term.pasar.noQuote}</NotAvailable>}
    </TermPanel>
  );
}
