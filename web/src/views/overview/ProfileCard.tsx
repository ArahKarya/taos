import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router";
import type { Result } from "../../api/client";
import { useEquity } from "../../api/queries";
import type { Overview } from "../../api/types";
import { fmt, s } from "../../i18n";
import { fmtAmount, fmtPct, fmtTokens, fmtUsdSmall } from "../../lib/decimal";
import { feedHealth, killText, pnlTodayPct, reconHealth } from "../../lib/health";
import { fmtAgeSeconds } from "../../lib/time";
import { Meter } from "../../ui/Meter";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Signed, direction } from "../../ui/Signed";
import { Spark } from "../../ui/Spark";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { useFlash } from "../../ui/useFlash";

/** The API flags `stale_pnl` after 10 minutes; colour the age the same way. */
const SNAPSHOT_STALE_S = 600;
/** Fewer points than this make a misleading blob, not a curve. */
const MIN_CURVE_POINTS = 6;

function UsageLine({ used, limit, label }: { used: string | null; limit: string | null; label: string }) {
  if (used === null) {
    return (
      <span className="text-muted">
        {s.overview.noUsage} · {s.overview.limit} {fmtPct(limit, 1)}
      </span>
    );
  }
  return <Meter used={used} limit={limit} label={label} cells={16} caption={`${fmtPct(used)} / ${fmtPct(limit, 1)}`} />;
}

function EquityLine({ ov }: { ov: Overview }) {
  const eq = ov.equity;
  const flash = useFlash(eq.value);
  const series = useEquity(ov.profile, "7d").data?.data.points.map((p) => p.equity) ?? [];
  if (eq.value === null) return <Empty>{s.overview.noSnapshot}</Empty>;
  const pct = pnlTodayPct(eq);
  return (
    <div className="grid gap-x-3 gap-y-0 sm:grid-cols-[auto_1fr]">
      <div>
        <div className="text-muted">{s.overview.equity}</div>
        <div className="whitespace-nowrap">
          <span className={`text-[1.5em] font-bold leading-[1.2] text-bright ${flash}`}>{fmtAmount(eq.value, ov.base_currency)}</span>{" "}
          <span className="text-muted">{ov.base_currency}</span>
        </div>
        <div className={eq.age_s !== null && eq.age_s > SNAPSHOT_STALE_S ? "text-warn" : "text-muted"}>
          {fmt(s.overview.snapshotAge, { age: fmtAgeSeconds(eq.age_s) })}
        </div>
      </div>
      <div className="min-w-0">
        <div className="text-muted">{s.overview.pnlToday}</div>
        <div className="flex flex-wrap gap-x-2">
          {eq.pnl_today === null ? (
            <span className="text-muted">{s.overview.noDayStart}</span>
          ) : (
            <>
              <Signed value={eq.pnl_today} currency={ov.base_currency} className="font-bold" />
              {pct !== null ? <Signed value={pct} pct glyph={false} /> : null}
            </>
          )}
        </div>
        <div className="overflow-hidden whitespace-nowrap" title={s.overview.curve}>
          {series.length >= MIN_CURVE_POINTS ? (
            <>
              <Spark values={series} cells={28} label={`${s.overview.curve}`} tone={direction(eq.pnl_today)} />{" "}
              <span className="text-muted">{s.overview.curve}</span>
            </>
          ) : (
            <span className="text-muted">{fmt(s.overview.curveShort, { n: series.length })}</span>
          )}
        </div>
      </div>
    </div>
  );
}

function Health({ ov }: { ov: Overview }) {
  const recon = reconHealth(ov.reconciliation);
  const feed = feedHealth(ov.market_data);
  const pidText = ov.daemon.pid === -1 ? "pid ?" : ov.daemon.pid ? `pid ${ov.daemon.pid}` : "";
  return (
    <dl className="kv m-0 [&_dd]:text-left">
      <dt>{s.overview.daemon}</dt>
      <dd>
        <Tag kind={ov.daemon.running ? "ok" : "fail"} label={ov.daemon.running ? undefined : "DOWN"} /> <span className="text-muted">{pidText}</span>
      </dd>
      <dt>{s.overview.recon}</dt>
      <dd>
        <Tag kind={recon.tag} /> <span className={recon.tag === "fail" ? "text-loss" : "text-muted"}>{recon.text}</span>
      </dd>
      <dt>{s.overview.feed}</dt>
      <dd>
        <Tag kind={feed.tag} /> <span className="text-muted">{feed.text}</span>
      </dd>
      <dt>{s.overview.llm}</dt>
      <dd>
        <Meter
          used={ov.llm.spent_today_usd}
          limit={ov.llm.budget_today_usd}
          label={s.overview.llm}
          cells={12}
          caption={`${fmtUsdSmall(ov.llm.spent_today_usd)}/${fmtUsdSmall(ov.llm.budget_today_usd)} USD`}
        />
        {ov.llm.unpriced_calls_today > 0 ? <span className="ml-1 text-warn">{fmt(s.overview.unpriced, { n: ov.llm.unpriced_calls_today })}</span> : null}
        {ov.llm.calls_today !== undefined ? (
          <div className="text-muted" data-testid="llm-tokens">
            {fmt(s.overview.tokens, { in: fmtTokens(ov.llm.input_tokens_today), out: fmtTokens(ov.llm.output_tokens_today), n: ov.llm.calls_today })}
          </div>
        ) : null}
      </dd>
    </dl>
  );
}

function Body({ ov }: { ov: Overview }) {
  const kill = ov.kill_switch;
  return (
    <div className="flex flex-col gap-[0.5lh]">
      <EquityLine ov={ov} />
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{s.overview.realized}</dt>
        <dd>
          <Signed value={ov.realized_pnl_total} currency={ov.base_currency} glyph={false} />
          <span className="text-muted"> · {s.overview.unrealized} </span>
          <Signed value={ov.unrealized_pnl_total} currency={ov.base_currency} glyph={false} />
        </dd>
        <dt>{s.overview.dailyLoss}</dt>
        <dd>
          <UsageLine used={ov.daily_loss.used_pct} limit={ov.daily_loss.limit_pct} label={`${s.overview.dailyLoss} R15`} />
        </dd>
        <dt>{s.overview.drawdown}</dt>
        <dd>
          <UsageLine used={ov.drawdown.used_pct} limit={ov.drawdown.limit_pct} label={`${s.overview.drawdown} R16`} />
        </dd>
        <dt>{s.overview.kill}</dt>
        <dd>{kill.active ? <span className="tag tag-danger">[{killText(kill).toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}</dd>
      </dl>
      <div>
        <div className="text-muted" aria-hidden="true">
          ── {s.overview.health}
        </div>
        <Health ov={ov} />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-x-2 border-t border-dashed border-line pt-[0.25lh]">
        <span className="text-muted">
          <span className="text-fg">{ov.counts.open_positions}</span> {s.overview.positions} · <span className="text-fg">{ov.counts.open_orders}</span> {s.overview.orders} ·{" "}
          <span className="text-fg">{ov.counts.strategies}</span> {s.overview.strategies}
        </span>
        <Link to={`/trading/${encodeURIComponent(ov.profile)}`} className="btn no-underline">
          {s.overview.open} <span aria-hidden="true">›</span>
        </Link>
      </div>
    </div>
  );
}

export function ProfileCard({ profile, query }: { profile: string; query: UseQueryResult<Result<Overview>> }) {
  const ov = query.data?.data;
  return (
    <Pane title={profile} id={`profile-${profile}`} active={ov?.mode === "live"} aside={<ModeBadge mode={ov?.mode} />}>
      {query.isPending ? <Skeleton lines={8} /> : null}
      {query.error && !ov ? <ErrorState error={query.error} onRetry={() => void query.refetch()} /> : null}
      {ov ? <Body ov={ov} /> : null}
    </Pane>
  );
}
