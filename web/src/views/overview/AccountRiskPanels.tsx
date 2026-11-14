import { useRisk } from "../../api/queries";
import type { Overview, RiskLimit, Venue } from "../../api/types";
import type { PanelDef } from "../../app/terminal";
import { checkName, fmt, s } from "../../i18n";
import { term } from "../../i18n/term";
import { fmtAmount, fmtPct } from "../../lib/decimal";
import { killText, reconHealth } from "../../lib/health";
import { fmtAgeSeconds } from "../../lib/time";
import { Meter } from "../../ui/Meter";
import { ModeBadge } from "../../ui/ModeBadge";
import { Signed } from "../../ui/Signed";
import { Empty } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { useFlash } from "../../ui/useFlash";
import { limitText } from "../risk/RiskView";
import { Row, TermPanel } from "./TermPanel";

/** The API flags `stale_pnl` after 10 minutes; colour the age the same way. */
const SNAPSHOT_STALE_S = 600;

function venueText(v: Venue): string {
  const where = v.exchange ? `${v.exchange} ${v.market}` : `${v.type} ${v.market}`;
  return `${v.name} · ${where}${v.testnet ? ` ${term.akun.testnet}` : ""}`;
}

function Equity({ ov }: { ov: Overview }) {
  const eq = ov.equity;
  const flash = useFlash(eq.value);
  if (eq.value === null) return <Empty>{s.overview.noSnapshot}</Empty>;
  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-x-1">
        <span className={`text-[2em] font-bold leading-[1.15] text-bright ${flash}`} data-testid="akun-equity">
          {fmtAmount(eq.value, ov.base_currency)}
        </span>
        <span className="text-muted">{fmt(term.akun.equityUnit, { ccy: ov.base_currency })}</span>
      </div>
      <div className={eq.age_s !== null && eq.age_s > SNAPSHOT_STALE_S ? "text-warn" : "text-muted"}>
        {fmt(s.overview.snapshotAge, { age: fmtAgeSeconds(eq.age_s) })}
      </div>
    </div>
  );
}

export function AccountPanel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  const eq = ov.equity;
  return (
    <TermPanel panel={panel}>
      <Equity ov={ov} />
      <dl className="term-rows">
        <Row label={term.akun.dayStart}>{fmtAmount(eq.day_start, ov.base_currency)}</Row>
        <Row label={term.akun.peak}>{fmtAmount(eq.peak, ov.base_currency)}</Row>
        <Row label={s.overview.pnlToday}>
          {eq.pnl_today === null ? <span className="text-muted">-</span> : <Signed value={eq.pnl_today} currency={ov.base_currency} />}
        </Row>
        <Row label={term.akun.realized}>
          <Signed value={ov.realized_pnl_total} currency={ov.base_currency} glyph={false} />
        </Row>
        <Row label={term.akun.unrealized}>
          <Signed value={ov.unrealized_pnl_total} currency={ov.base_currency} glyph={false} />
        </Row>
        <Row label={term.akun.venue}>{ov.venues.length ? ov.venues.map(venueText).join(", ") : "-"}</Row>
        <Row label={term.akun.mode}>
          <ModeBadge mode={ov.mode} />
        </Row>
      </dl>
    </TermPanel>
  );
}

function Usage({ used, limit, label }: { used: string | null; limit: string | null; label: string }) {
  return (
    <div>
      <div className="flex justify-between gap-x-1">
        <span className="text-muted">{label}</span>
        <span className="text-bright">
          {used === null ? s.overview.noUsage : fmtPct(used)} / {fmtPct(limit, 2)}
        </span>
      </div>
      {used === null ? null : <Meter used={used} limit={limit} label={label} cells={20} />}
    </div>
  );
}

/** Limits with a computed usage, other than R15/R16 (meters above), as `used / limit`; the rest is on Risiko. */
function Limits({ profile }: { profile: string }) {
  const q = useRisk(profile);
  const rows = (q.data?.data.limits ?? []).filter((l: RiskLimit) => l.check !== "R15" && l.check !== "R16" && l.value !== null && l.used !== null && l.unit !== "bool");
  if (q.isPending) return <p className="m-0 text-muted">{term.risiko.limitsLoading}</p>;
  return (
    <>
      {rows.map((l) => (
        <Row key={l.key} label={`${l.check} ${checkName(l.check) || l.key}`}>
          {limitText(l.used, l.unit)} / {limitText(l.value, l.unit)}
        </Row>
      ))}
    </>
  );
}

export function RiskPanel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  const recon = reconHealth(ov.reconciliation);
  const kill = ov.kill_switch;
  return (
    <TermPanel panel={panel}>
      <Usage used={ov.daily_loss.used_pct} limit={ov.daily_loss.limit_pct} label={`${s.overview.dailyLoss} R15`} />
      <Usage used={ov.drawdown.used_pct} limit={ov.drawdown.limit_pct} label={`${s.overview.drawdown} R16`} />
      <dl className="term-rows">
        <Limits profile={ov.profile} />
        <Row label={term.risiko.kill}>
          {kill.active ? <span className="tag tag-danger">[{killText(kill).toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}
        </Row>
        <Row label={term.risiko.recon}>
          <Tag kind={recon.tag} /> <span className={recon.tag === "fail" ? "text-loss" : "text-muted"}>{recon.text}</span>
        </Row>
      </dl>
    </TermPanel>
  );
}
