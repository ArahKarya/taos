"""`GET /profiles/{p}/logs` (U2, B59): log `taos run` dari `<profil>/logs/taos.log`, terbaru dulu.

Parameter filter divalidasi ketat (juga dipakai ekor log di stream SSE); cursor terikat ke
filter yang sama sehingga cursor dari filter lain ditolak `bad_cursor`.
"""

import re
import threading

from taos.dashboard.api_journal import Result
from taos.dashboard.apictx import ProfileFiles, Query
from taos.dashboard.apijson import ApiError
from taos.dashboard.logfile import LEVELS, LOG_NAME, LogFilter, read_page
from taos.dashboard.paging import decode_cursor, encode_cursor

DEFAULT_LIMIT = 100
# Pemindaian log memakan CPU (urai + redaksi): paling banyak dua sekaligus per server (M4).
MAX_SCANS = 2
SCANS = threading.BoundedSemaphore(MAX_SCANS)
BUSY = ApiError(503, "busy", "too many log scans right now; retry", (("Retry-After", "1"),))
_SOURCE = re.compile(r"[a-z0-9_.]{1,64}")


def log_filter(query: Query) -> LogFilter:
    level = query.get("level")
    if level is not None and level not in LEVELS:
        raise ApiError(400, "bad_request", f"level must be one of {', '.join(LEVELS)}")
    source = query.get("source")
    if source is not None and not _SOURCE.fullmatch(source):
        raise ApiError(400, "bad_request", "source must be a logger name like taos.oms")
    text = query.text("q", max_len=100)
    return LogFilter(min_level=LEVELS[level] if level else None, source=source, query=text)


def _scope(flt: LogFilter, query: Query) -> str:
    return f"logs:{query.get('level') or ''}:{flt.source or ''}:{flt.query or ''}"


def _cursor(scope: str, raw: str | None) -> tuple[int, int] | None:
    if raw is None:
        return None
    ino, offset = decode_cursor(scope, raw, shape="ii")
    if int(ino) < 0 or int(offset) < 0:
        raise ApiError(400, "bad_cursor", "cursor is not valid for this request")
    return int(ino), int(offset)


def logs(files: ProfileFiles) -> Result:
    flt = log_filter(files.query)
    limit = files.query.limit(default=DEFAULT_LIMIT)
    scope = _scope(flt, files.query)
    cursor = _cursor(scope, files.query.get("cursor"))
    if not SCANS.acquire(blocking=False):
        raise BUSY
    try:
        page = read_page(files.paths.logs, flt, cursor, limit)
    finally:
        SCANS.release()
    next_cursor = encode_cursor(scope, page.next_cursor) if page.next_cursor else None
    meta: dict[str, object] = {
        "limit": limit,
        "next_cursor": next_cursor,
        "available": page.available,
        "source": "file",
        "file": LOG_NAME,
        "scanned_bytes": page.scanned_bytes,
        "scan_limited": page.scan_limited,
        "cursor_expired": page.cursor_expired,
    }
    return [r.json() for r in page.records], meta
