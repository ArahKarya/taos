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

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.journal.db import transaction
from taos.risk.snapshot import RiskLimits
from taos.skills.drafts import DraftError, file_sha256, skill_path
from taos.skills.loader import SKILL_FILE, Strategy, StrategyError, parse_strategy
from taos.skills.schedule import Cron, CronError


@dataclass(frozen=True)
class Preview:
    name: str
    content: str
    sha256: str
    problems: tuple[str, ...]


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
    return Preview(name, content, digest, tuple(dry_run(strategy, config)))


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
    return problems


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
