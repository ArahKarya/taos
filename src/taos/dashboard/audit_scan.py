"""Sumber audit yang mahal bila dipindai naif (review U2 M5): awal episode rekonsiliasi dan hash
config risiko pertama.

Awal episode dicari per venue dengan lompatan indeks `(venue, status, at)` (migrasi trades 0014):
baris buruk terakhir sebelum batas -> baris sehat terakhir sebelum itu -> baris buruk PERTAMA
sesudahnya. Biaya per awal episode O(log n), berapa pun panjang deretan mismatch.

Hash config pertama: satu GROUP BY atas indeks penutup, di-cache per versi data
(`MAX(rowid)` risk_decisions; journal hanya menambah baris), jadi tidak dihitung ulang per halaman.
"""

import sqlite3
import threading

BAD = ("mismatch", "error")
GOOD = ("ok", "dust_only")
MAX_ROWID = 2**62
_LAST_BAD = (
    "SELECT at, rowid FROM reconciliations WHERE venue = ? AND status = ?"
    " AND (at, rowid) < (?, ?) ORDER BY at DESC, rowid DESC LIMIT 1"
)
_LAST_GOOD = (
    "SELECT at FROM reconciliations WHERE venue = ? AND status = ? AND at < ?"
    " ORDER BY at DESC LIMIT 1"
)
_FIRST_BAD = (
    "SELECT at, rowid FROM reconciliations WHERE venue = ? AND status = ? AND at > ?"
    " AND (at, rowid) <= (?, ?) ORDER BY at, rowid LIMIT 1"
)
_ROW = "SELECT at, rowid, id, venue, status, diffs_json FROM reconciliations WHERE rowid = ?"
_NEXT_VENUE = "SELECT MIN(venue) FROM reconciliations WHERE venue > ?"
EPISODE_QUERIES = (_LAST_BAD, _LAST_GOOD, _FIRST_BAD, _NEXT_VENUE)

type Key = tuple[str, int]
type Row = tuple[object, ...]


def venues(conn: sqlite3.Connection) -> list[str]:
    """Venue berbeda lewat lompatan indeks (bukan DISTINCT yang memindai tabel)."""
    found: list[str] = []
    while True:
        row = conn.execute(_NEXT_VENUE, (found[-1] if found else "",)).fetchone()
        if row is None or row[0] is None:
            return found
        found.append(str(row[0]))


def _one(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> Row | None:
    row = conn.execute(sql, params).fetchone()
    return tuple(row) if row is not None else None


def _episode_start(conn: sqlite3.Connection, venue: str, upper: Key) -> Key | None:
    """Awal episode buruk terbaru yang dimulai sebelum `upper` (eksklusif)."""
    bads = [_one(conn, _LAST_BAD, (venue, s, *upper)) for s in BAD]
    last = max(((str(b[0]), int(str(b[1]))) for b in bads if b), default=None)
    if last is None:
        return None
    goods = [_one(conn, _LAST_GOOD, (venue, s, last[0])) for s in GOOD]
    healthy = max((str(g[0]) for g in goods if g), default="")
    firsts = [_one(conn, _FIRST_BAD, (venue, s, healthy, *last)) for s in BAD]
    return min((str(f[0]), int(str(f[1]))) for f in firsts if f)


def episode_rows(conn: sqlite3.Connection, upper: Key, limit: int) -> list[Row]:
    """Baris awal episode (semua venue) sebelum `upper`, paling banyak `limit` per venue."""
    rows: list[Row] = []
    for venue in venues(conn):
        bound = upper
        for _ in range(limit):
            start = _episode_start(conn, venue, bound)
            if start is None:
                break
            row = _one(conn, _ROW, (start[1],))
            if row is not None:
                rows.append(row)
            bound = start
    return rows


CONFIG_SQL = (
    "SELECT config_hash, MIN(decided_at), MIN(rowid) FROM risk_decisions GROUP BY config_hash"
)
_VERSION_SQL = "SELECT MAX(rowid) FROM risk_decisions"
CONFIG_CACHE: dict[tuple[str, int], list[tuple[str, str, int]]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 32


def config_first_seen(conn: sqlite3.Connection, db_key: str) -> list[tuple[str, str, int]]:
    """`[(hash, waktu keputusan pertama, rowid pertama)]`, di-cache per versi data journal."""
    version_row = conn.execute(_VERSION_SQL).fetchone()
    key = (db_key, int(version_row[0] or 0))
    with _CACHE_LOCK:
        cached = CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    rows = [(str(h), str(at), int(r)) for h, at, r in conn.execute(CONFIG_SQL).fetchall()]
    with _CACHE_LOCK:
        for old in [k for k in CONFIG_CACHE if k[0] == db_key]:
            del CONFIG_CACHE[old]  # versi lama journal yang sama tidak dipakai lagi
        if len(CONFIG_CACHE) >= _CACHE_MAX:
            CONFIG_CACHE.clear()
        CONFIG_CACHE[key] = rows
    return rows
