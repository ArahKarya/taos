"""Review U4/U5 L5: pemangkasan riwayat SKILL.md tidak pernah membuang jejak penting.

`activated`, `baseline`, `archived` tidak pernah dipangkas; `staged` punya kuota 30 sendiri
(banjir draf staged tidak menggeser versi tersimpan), jenis lain (created/saved/restored) 30.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

from taos.journal import db
from taos.webactions.strategy_versions import KEEP, Author, VersionStore

WHO = Author("alice@example.com", None)
BODY = "---\nname: ema\n---\nversi {n}\n"


def _kinds(path: Path) -> dict[str, int]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("SELECT kind, COUNT(*) FROM strategy_versions GROUP BY kind")
        return {str(k): int(c) for k, c in rows.fetchall()}


def test_protected_kinds_survive_and_staged_has_its_own_bucket(tmp_path: Path) -> None:
    state = tmp_path / "state.db"
    db.open_database(state, "state").close()
    store = VersionStore(state)
    store.add("ema", BODY.format(n="base"), "baseline", WHO)
    store.add("ema", BODY.format(n="act"), "activated", WHO)
    store.add("ema", BODY.format(n="arc"), "archived", WHO)
    for n in range(KEEP + 10):
        store.add("ema", BODY.format(n=f"s{n}"), "saved", WHO)
    for n in range(KEEP + 10):
        store.add("ema", BODY.format(n=f"st{n}"), "staged", WHO)

    kinds = _kinds(state)
    assert (kinds["baseline"], kinds["activated"], kinds["archived"]) == (1, 1, 1)
    assert kinds["staged"] == KEEP
    assert kinds["saved"] == KEEP  # staged tidak menggeser versi tersimpan
