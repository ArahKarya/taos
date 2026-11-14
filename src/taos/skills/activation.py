"""Aktivasi strategi buatan agent oleh operator (FR-SKL-03, B30; review #97).

`taos skill activate <nama>` menampilkan isi persis file, menguji jadwal, venue, dan override
risiko terhadap config profil, lalu (setelah dikonfirmasi) mengubah status menjadi active dan
mencatat sha256 file. `taos run` menjalankan strategi `created_by: agent` hanya bila hash file saat
ini sama dengan yang ditinjau: tambalan agent sesudah tinjauan tidak pernah ikut berjalan.
"""

import hashlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.share import keep_mode
from taos.journal import db
from taos.journal.db import transaction
from taos.risk.snapshot import RiskLimits
from taos.skills.drafts import DraftError, file_sha256, skill_path
from taos.skills.loader import SKILL_FILE, Strategy, StrategyError, parse_strategy
from taos.skills.regime import uses_funding
from taos.skills.runner import FETCH_FACTOR
from taos.skills.schedule import Cron, CronError
from taos.skills.schema import EventSignal, Regime

# Batas umum candle per permintaan REST (mis. Binance klines 1000); lebih dari ini = no_data.
MAX_CANDLES_PER_FETCH = 1000


@dataclass(frozen=True)
class Preview:
    name: str
    content: str
    sha256: str
    problems: tuple[str, ...]
    notes: tuple[str, ...] = ()  # penjelasan yang tidak memblokir (mis. bagian tanpa backtest)


def preview(paths: ProfilePaths, config: TaosConfig, name: str) -> Preview:
    path = skill_path(paths.skills, name)
    if not path.is_file():
        raise DraftError(f"skill {name!r} not found")
    raw = path.read_bytes()  # isi dan hash dari byte yang sama (re-review #97, L2)
    content = raw.decode("utf-8")
    try:
        strategy = parse_strategy(content, path)
    except StrategyError as exc:
        raise DraftError(f"invalid SKILL.md: {exc}") from None
    digest = hashlib.sha256(raw).hexdigest()
    return Preview(
        name, content, digest, tuple(dry_run(strategy, config)), tuple(explain(strategy))
    )


def dry_run(strategy: Strategy, config: TaosConfig) -> list[str]:
    """Pemeriksaan yang di `taos run` akan menghentikan startup semua strategi (review #97, M2)."""
    spec = strategy.spec
    problems: list[str] = []
    try:
        Cron.parse(spec.schedule)
    except CronError as exc:
        problems.append(f"schedule: {exc}")
    try:
        RiskLimits.from_config(config).tightened(spec.risk_overrides)
    except ValueError as exc:
        problems.append(f"risk_overrides: {exc}")
    allowed = {s for symbols in config.risk.allowlist.values() for s in symbols}
    missing = [s for s in spec.symbols if s not in allowed]
    if missing:
        problems.append(f"symbols not on the profile allowlist: {', '.join(missing)}")
    venues = set(config.risk.allowlist)
    if spec.venues and not venues & set(spec.venues):
        # Runner menolak startup bila venue profil tidak ada di `venues` (re-review #97, M1).
        problems.append(f"venues {', '.join(spec.venues)} do not include this profile's venue")
    problems.extend(_event_problems(strategy, config))
    problems.extend(_funding_problems(strategy, config))
    return problems


def _funding_problems(strategy: Strategy, config: TaosConfig) -> list[str]:
    """Funding hanya ada di perps: ditolak di profil spot, bukan diabaikan diam-diam (strategi
    akan jalan tanpa filter yang diyakini operator)."""
    if not uses_funding(strategy.spec.signals):
        return []
    perp = any(
        (venue := config.venues.get(name)) is not None and venue.market == "perp"
        for name in config.risk.allowlist
    )
    if perp:
        return []
    return [
        "regime funding_max_pct_hour needs a perp venue on the profile allowlist"
        " (spot has no funding)"
    ]


def _event_problems(strategy: Strategy, config: TaosConfig) -> list[str]:
    """Sumber event yang kanalnya mati atau host-nya tidak di allowlist tidak akan pernah aktif."""
    problems: list[str] = []
    for signal in strategy.spec.signals:
        if not isinstance(signal, EventSignal):
            continue
        for source in signal.sources:
            channel = getattr(config.research, source.channel)
            host = (urlsplit(source.url).hostname or "").lower()
            if not channel.enabled:
                problems.append(f"event source needs research.{source.channel}.enabled: true")
            elif host not in channel.allowed_hosts:
                problems.append(
                    f"event source {host} is not in research.{source.channel}.allowed_hosts"
                )
    return list(dict.fromkeys(problems))


def explain(strategy: Strategy) -> list[str]:
    """Catatan untuk operator tentang sumber sinyal B52; tidak memblokir aktivasi."""
    notes: list[str] = []
    signals = strategy.spec.signals
    wanted = strategy.spec.lookback * FETCH_FACTOR
    if wanted > MAX_CANDLES_PER_FETCH:
        notes.append(
            f"lookback: the runner asks for {wanted} candles per decision, more than the"
            f" {MAX_CANDLES_PER_FETCH} most venues return per fetch; without enough closed"
            " candles runs may end as no_data. Shorten trend_ema/vol_lookback/er_period"
        )
    if any(isinstance(s, Regime) for s in signals):
        notes.append(
            "regime: deterministic filter on closed candles; it is backtested and only limits"
            " which side may open, never exits"
        )
    if uses_funding(signals):
        notes.append(
            "regime funding: long is forbidden above funding_max_pct_hour and short below its"
            " negative; without funding data no side opens (fail-closed). Perps only, and not"
            " backtestable (no historical funding): judge it in paper/live forward tests"
        )
    for signal in signals:
        if isinstance(signal, EventSignal):
            notes.append(
                f"event ({signal.role}): classified by the aux LLM from research feeds; it only"
                " CONFIRMS script entries (never opens or exits alone) and is asked only when an"
                " entry is possible. It is not backtested (FR-SKL-06); judge it in paper/shadow."
                " Without an LLM key, with today's LLM budget used up, or with no fresh"
                " directional news the strategy does not enter. Events expire after at most"
                f" {signal.ttl_minutes} min and are re-classified every"
                f" {signal.refresh_minutes} min. Size and stop are still computed by code and"
                " every order goes through the Risk Engine"
            )
    return notes


def activate(paths: ProfilePaths, config: TaosConfig, name: str, expected_sha256: str) -> str:
    """Aktifkan bila isi file masih sama dengan yang dilihat operator; kembalikan hash baru."""
    shown = preview(paths, config, name)
    if shown.sha256 != expected_sha256:
        raise DraftError("the file changed since you reviewed it; review it again")
    if shown.problems:
        raise DraftError("cannot activate: " + "; ".join(shown.problems))
    path = skill_path(paths.skills, name)
    text = with_status(shown.content, "active")
    parse_strategy(text, path)
    raw = text.encode("utf-8")
    tmp = path.with_name(f".{SKILL_FILE}.activate.tmp")
    tmp.write_bytes(raw)
    if file_sha256(path) != expected_sha256:  # diubah tepat sebelum diganti: batalkan
        tmp.unlink(missing_ok=True)
        raise DraftError("the file changed while activating; review it again")
    os.replace(tmp, path)
    keep_mode(path, path.parent)  # tetap terbaca dashboard di profil yang dibagi (U3, B60)
    digest = hashlib.sha256(raw).hexdigest()
    _record(paths.state_db, name, digest)
    return digest


def with_status(content: str, status: str) -> str:
    """Ganti satu baris `status:` di frontmatter; bagian lain file tidak disentuh."""
    lines = content.split("\n")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    found = [i for i in range(1, end) if lines[i].startswith("status:")]
    if len(found) != 1:
        raise DraftError("frontmatter must have exactly one 'status:' line")
    lines[found[0]] = f"status: {status}"
    return "\n".join(lines)


def record_review(state_db: Path, name: str, digest: str) -> None:
    """Untuk kurator: perubahan status oleh kode tepercaya tidak membatalkan tinjauan operator."""
    _record(state_db, name, digest)


def reviewed(state_db: Path, strategy: Strategy) -> bool:
    if not state_db.exists():
        return False
    try:
        conn = sqlite3.connect(f"{state_db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT sha256 FROM skill_reviews WHERE name = ?", (strategy.spec.name,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False  # tabel belum ada / DB tak terbuka: belum terbukti ditinjau (fail-closed)
    return row is not None and row[0] == file_sha256(strategy.path)


def _record(state_db: Path, name: str, digest: str) -> None:
    conn = db.open_database(state_db, "state")
    try:
        with transaction(conn):
            conn.execute(
                "INSERT INTO skill_reviews (name, sha256, reviewed_at) VALUES (?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET sha256 = excluded.sha256,"
                " reviewed_at = excluded.reviewed_at",
                (name, digest, datetime.now(UTC).isoformat()),
            )
    finally:
        conn.close()
