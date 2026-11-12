"""Pelonggaran setelan terbaru (review U4/U5 M2): baca saja, dipakai gerbang promosi U5.

Terpisah dari `taos.settings.store` (penulis audit) agar checklist promosi tidak mengimpor penulis
setelan (tests/architecture/test_settings_writers.py). Koneksi `mode=ro`: tidak pernah menulis
atau memigrasi.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast


def loosenings_since(state_db: Path, since: datetime) -> dict[str, datetime]:
    """path -> saat terakhir dilonggarkan (diterapkan, atau ditunda) sejak `since`, plus setiap
    path yang pelonggarannya masih tertunda (berapa pun umurnya)."""
    coarse = ((since - timedelta(days=1)).isoformat(),)
    with closing(sqlite3.connect(f"{state_db.as_uri()}?mode=ro", uri=True)) as conn:
        changes = conn.execute(
            "SELECT kind, paths, diff, created_at FROM settings_changes WHERE kind IN"
            " ('settings_applied', 'settings_staged_applied') AND created_at >= ?", coarse,
        ).fetchall()  # fmt: skip
        staged = conn.execute(
            "SELECT created_at, path, status FROM settings_staged"
            " WHERE status = 'pending' OR created_at >= ?", coarse,
        ).fetchall()  # fmt: skip
    events = [(datetime.fromisoformat(at), str(path), status == "pending")
              for at, path, status in staged]  # fmt: skip
    for kind, paths, diff, at in changes:
        events.extend((datetime.fromisoformat(at), p, False)
                      for p in _loosened(kind, paths, diff))  # fmt: skip
    found: dict[str, datetime] = {}
    for moment, path, pending in events:
        if pending or moment >= since:
            found[path] = max(moment, found.get(path, moment))
    return found


def _loosened(kind: str, paths: str, diff: str | None) -> list[str]:
    if kind == "settings_staged_applied":  # baris tertunda = selalu pelonggaran
        return [str(p) for p in json.loads(paths)]
    rows: object = json.loads(diff) if diff else []
    items = cast("list[object]", rows) if isinstance(rows, list) else []
    return [str(r.get("path")) for r in (cast("dict[str, Any]", i) for i in items
            if isinstance(i, dict)) if r.get("direction") == "loosens"
            and r.get("applied") == "now"]  # fmt: skip
