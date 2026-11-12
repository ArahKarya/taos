"""`taos profile promote` (PRD 9, F3-2): syarat naik mode dan konfirmasi operator.

Naik mode tidak pernah otomatis. Urutannya paper -> shadow -> live_micro; `live` penuh ditolak
sampai modal live diputuskan (T3).
- paper -> shadow: profil BARU di samping profil paper (journal live harus bersih, dan paper terus
  berjalan berdampingan untuk perbandingan). Perintah ini hanya menilai syarat dan memandu.
- shadow -> live_micro: profil yang sama; `mode` di config.yaml diganti setelah syarat terpenuhi
  dan operator mengonfirmasi.
- B39: profil yang semua venue live-nya Hyperliquid testnet (uang mainan) tidak wajib punya
  riwayat shadow: paper diarahkan langsung ke profil live_micro baru, shadow boleh langsung naik.
  Mainnet dan venue lain tetap lewat shadow.

U5 (B63): `assess` adalah evaluator murni (tanpa cetak, tanpa tulis) yang dipakai CLI DAN daemon
untuk promosi dari web; `promote` = `assess` + terapkan (`--yes`). Penulisan `mode:` lewat
`taos.promotion.config_write` (atomik + backup) dan dicatat di `promotion_events`.
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from taos.backtest.command import BacktestSource
from taos.config.loader import load_config
from taos.config.profile import profile_paths
from taos.config.schema import TaosConfig
from taos.config.validate import HYPERLIQUID
from taos.eval import journal as ej
from taos.eval.compare import Comparison, compare, signal_decisions
from taos.promote_eval import EvalRequest, Evaluation, empty_evaluation, evaluate
from taos.promotion.journal import record_cli_apply

_log = logging.getLogger("taos.promote")
PAPER_DAYS = 14
PAPER_TRADES = 30
SHADOW_DAYS = 7


@dataclass(frozen=True)
class Criterion:
    name: str
    ok: bool
    detail: str
    # U5: nilai terukur dan ambang untuk checklist web; CLI tetap hanya mencetak `detail`.
    value: str | None = None
    threshold: str | None = None

    @property
    def id(self) -> str:
        return self.name.replace(" ", "_")


@dataclass(frozen=True)
class Promotion:
    profile: str
    current: str
    target: str | None
    criteria: tuple[Criterion, ...]
    guidance: str
    comparison: Comparison | None = None
    applied: bool = False
    # FR-EVAL-04: hanya informasi dan peringatan; tidak ikut menentukan `ready`.
    evaluation: Evaluation | None = None

    @property
    def ready(self) -> bool:
        return self.target is not None and all(c.ok for c in self.criteria)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def shadow_required(config: TaosConfig) -> bool:
    """False hanya bila ada venue live dan SEMUANYA Hyperliquid testnet (B39)."""
    live = [venue for venue in config.venues.values() if venue.type != "paper"]
    return not live or not all(v.exchange == HYPERLIQUID and v.testnet for v in live)


@dataclass(frozen=True)
class EvalOptions:
    """FR-EVAL-04. Baseline butuh data pasar, jadi mati secara default; CLI menyalakannya."""

    script_profile: str | None = None
    baselines: bool = False
    source: BacktestSource | None = None


def promote(
    profile: str,
    *,
    paper_profile: str | None = None,
    yes: bool = False,
    now: Callable[[], datetime] = _utcnow,
    options: EvalOptions | None = None,
) -> Promotion:
    at = now()
    result = assess(profile, paper_profile=paper_profile, at=at, options=options)
    if yes and applies_here(result):
        # Review L6: penulis config diimpor saat dipakai saja; dashboard (yang memuat modul ini
        # lewat checklist promosi) tidak pernah memuat penulis setelan.
        from taos.promotion.config_write import write_mode  # noqa: PLC0415

        backup = write_mode(profile_paths(profile), "live_micro", now=at)
        _journal_cli(profile, result, backup, at)
        return replace(result, applied=True)
    return result


def assess(
    profile: str,
    *,
    paper_profile: str | None = None,
    at: datetime,
    options: EvalOptions | None = None,
) -> Promotion:
    """Syarat + evaluasi, tanpa mencetak dan tanpa menulis: aturan yang SAMA untuk CLI dan web."""
    result = _assess(profile, paper_profile, at)
    if result.target is not None:
        result = replace(result, evaluation=_evaluation(result, options or EvalOptions(), at))
    return result


def in_place(result: Promotion) -> bool:
    """Hanya shadow -> live_micro mengganti `mode:` profil INI; paper butuh profil baru."""
    return result.target is not None and result.current == "shadow"


def applies_here(result: Promotion) -> bool:
    return result.ready and in_place(result)


def _journal_cli(profile: str, result: Promotion, backup: str, at: datetime) -> None:
    """Jejak `--yes` CLI. Gagal mencatat tidak membatalkan promosi yang sudah ditulis, dan
    keluaran CLI tidak berubah (log di bawah ambang lastResort)."""
    try:
        record_cli_apply(profile_paths(profile), result.current, "live_micro", backup, at)
    except Exception as exc:
        _log.info("promotion of %s not journaled: %s", profile, type(exc).__name__)


def _evaluation(result: Promotion, options: EvalOptions, until: datetime) -> Evaluation:
    """Periode evaluasi sama dengan syarat modenya: seluruh paper, atau 7 hari terakhir shadow."""
    if result.current == "shadow":
        since = until - timedelta(days=SHADOW_DAYS)
    else:
        path = profile_paths(result.profile).trades_db
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            first = ej.first_activity(conn)
        finally:
            conn.close()
        if first is None:
            return empty_evaluation(result.profile, until, "no trading activity recorded yet")
        since = first
    request = EvalRequest(result.profile, since, until, options.script_profile, options.baselines)
    return evaluate(request, source=options.source)


def _assess(profile: str, paper_profile: str | None, at: datetime) -> Promotion:
    paths = profile_paths(profile)
    if not paths.config.exists() or not paths.trades_db.exists():
        raise ValueError(f"profile {profile!r} not found or has no trading journal")
    config = load_config(paths.config)
    mode = config.mode
    conn = sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        direct = not shadow_required(config)
        if mode == "paper":
            result = _paper(profile, conn, at, direct=direct)
        elif mode == "shadow":
            result = (
                _testnet_direct(profile) if direct else _shadow(profile, conn, at, paper_profile)
            )
        else:
            reason = (
                "full live needs the live capital decision (T3) first"
                if mode == "live_micro"
                else "already at the highest mode"
            )
            result = Promotion(profile, mode, None, (), reason)
    finally:
        conn.close()
    return result


def _paper(profile: str, conn: sqlite3.Connection, now: datetime, *, direct: bool) -> Promotion:
    first = _first(conn, "SELECT MIN(at) FROM pnl_snapshots")
    days = (now - first).days if first else 0
    trades = int(
        conn.execute("SELECT COUNT(*) FROM trades WHERE closed_at IS NOT NULL").fetchone()[0]
    )
    criteria = (
        Criterion(
            "days running",
            days >= PAPER_DAYS,
            f"{days} of {PAPER_DAYS} days",
            str(days),
            f">= {PAPER_DAYS}",
        ),
        Criterion(
            "closed trades",
            trades >= PAPER_TRADES,
            f"{trades} of {PAPER_TRADES} trades",
            str(trades),
            f">= {PAPER_TRADES}",
        ),
    )
    if direct:
        return Promotion(profile, "paper", "live_micro", criteria, _direct_guidance(profile))
    guidance = (
        "Shadow runs as a NEW profile next to this paper profile (live journals start clean and "
        f"paper keeps running for comparison): taos init {profile}-shadow, set mode: shadow and a "
        "Binance venue in its config.yaml, add the keys to its .env, copy the strategy SKILL.md, "
        f"then: taos doctor --profile {profile}-shadow --live. Also confirm the strategy passed "
        "taos backtest and no critical bug is open."
    )
    return Promotion(profile, "paper", "shadow", criteria, guidance)


def _direct_guidance(profile: str) -> str:
    return (
        "Hyperliquid testnet uses play money, so shadow is not required (B39). Live runs as a NEW "
        f"profile (its journal starts clean): taos init {profile}-hl, set mode: live_micro, "
        "base_currency: USDC and the Hyperliquid venue (testnet: true) in its config.yaml, add "
        "HYPERLIQUID_ACCOUNT_ADDRESS and HYPERLIQUID_API_WALLET_KEY (an approved API wallet, never "
        f"the main key) to its .env, copy the strategy SKILL.md, then: taos doctor --profile "
        f"{profile}-hl --live."
    )


def _testnet_direct(profile: str) -> Promotion:
    criterion = Criterion(
        "shadow history", True, "not required on Hyperliquid testnet (B39, play money)"
    )
    guidance = (
        "Promotion switches THIS profile to live_micro on Hyperliquid testnet: real orders with "
        "play money and the micro caps. Re-run with --yes to apply."
    )
    return Promotion(profile, "shadow", "live_micro", (criterion,), guidance)


def _shadow(
    profile: str, conn: sqlite3.Connection, now: datetime, paper_profile: str | None
) -> Promotion:
    since = now - timedelta(days=SHADOW_DAYS)
    started = _first(conn, "SELECT MIN(recorded_at) FROM external_baselines")
    days = (now - started).days if started else 0
    bad = int(conn.execute(
        "SELECT COUNT(*) FROM reconciliations WHERE status IN ('mismatch', 'error') AND at >= ?",
        (since.isoformat(),),
    ).fetchone()[0])  # fmt: skip
    criteria = [
        Criterion("days in shadow", days >= SHADOW_DAYS, f"{days} of {SHADOW_DAYS} days",
                  str(days), f">= {SHADOW_DAYS}"),
        Criterion("clean reconciliation", bad == 0, f"{bad} mismatch/error in the last 7 days",
                  str(bad), "0"),
    ]  # fmt: skip
    comparison = None
    if paper_profile is None:
        criteria.append(Criterion("compared with paper", False, "pass --paper <paper profile>"))
    else:
        comparison = _compare_with(conn, paper_profile, since)
        pct = comparison.agreement_pct
        criteria.append(Criterion(
            "behaves like paper", comparison.matched > 0,
            f"{comparison.agree}/{comparison.matched} shared signals agree"
            + (f" ({pct:.1f}%)" if pct is not None else "") + "; review the differences",
            f"{comparison.agree}/{comparison.matched}", "matched > 0",
        ))  # fmt: skip
    guidance = (
        "Promotion switches THIS profile to live_micro: real orders, equity_allocation as capital "
        "(default USD 300) and the micro caps. Re-run with --yes to apply."
    )
    return Promotion(profile, "shadow", "live_micro", tuple(criteria), guidance, comparison)


def _compare_with(conn: sqlite3.Connection, paper_profile: str, since: datetime) -> Comparison:
    paper_paths = profile_paths(paper_profile)
    if not paper_paths.trades_db.exists():
        raise ValueError(f"paper profile {paper_profile!r} has no trading journal")
    paper = sqlite3.connect(f"{paper_paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return compare(signal_decisions(conn, since=since), signal_decisions(paper, since=since))
    finally:
        paper.close()


def _first(conn: sqlite3.Connection, query: str) -> datetime | None:
    row = conn.execute(query).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None
