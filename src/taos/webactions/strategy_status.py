"""Pause / un-pause strategi dari web (U3): `active` <-> `watch`, satu-satunya edit file strategi.

"Pause" proyek ini = status `watch`: strategi tetap dievaluasi tetapi tidak membuka posisi (exit
dan stop tetap berjalan). Penulisan sama dengan kurator: satu baris `status:` diganti
(`with_status`), tmp + `os.replace` atomik, izin mengikuti folder, dan tinjauan operator atas
strategi buatan agent tetap berlaku (kode tepercaya hanya mengganti status). Scheduler daemon
diberi tahu seketika (`StrategyRunner.update_status`).

Un-pause hanya membalik pause WEB terakhir yang masih berlaku: file masih `watch`, tidak ada
un-pause web sesudahnya, dan kurator tidak mengubah statusnya sesudah pause itu.
"""

import hashlib
import os
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.config.share import keep_mode
from taos.journal import db
from taos.skills.activation import record_review, with_status
from taos.skills.drafts import DraftError
from taos.skills.loader import Strategy, load_strategies
from taos.skills.strategy_file import strategy_lock
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import ActionStore, Outcome

StatusHook = Callable[[str, str], None]
EditedSince = Callable[[str, str], bool]


class StrategyStatusActions:
    def __init__(
        self,
        paths: ProfilePaths,
        store: ActionStore,
        *,
        on_change: StatusHook | None = None,
        edited_since: EditedSince | None = None,
    ) -> None:
        self._paths = paths
        self._store = store
        self._on_change = on_change
        # U4b (B62): tulisan editor sesudah pause = un-pause tidak boleh mengaktifkan isi baru.
        self._edited_since = edited_since

    def executors(self) -> dict[str, Executor]:
        return {"strategy-pause": self._locked(self.pause),
                "strategy-unpause": self._locked(self.unpause)}  # fmt: skip

    def _locked(self, run: Executor) -> Executor:
        """Kunci yang SAMA dengan editor strategi (review A1 M4): jeda operator vs aktivasi
        autopilot tidak bisa saling menimpa baca-ubah-tulis berkas."""

        def locked(params: dict[str, object], ctx: Context) -> Outcome:
            with strategy_lock(self._paths.skills):
                return run(params, ctx)

        return locked

    def pause(self, params: dict[str, object], _ctx: Context) -> Outcome:
        strategy = self._find(str(params["strategy"]))
        if strategy.spec.status != "active":
            raise Refused("not_active", f"strategy {strategy.spec.name} is not active")
        return self._apply(strategy, "watch", "paused")

    def unpause(self, params: dict[str, object], _ctx: Context) -> Outcome:
        strategy = self._find(str(params["strategy"]))
        name = strategy.spec.name
        paused = self._store.latest("strategy-pause", name)
        resumed = self._store.latest("strategy-unpause", name)
        still = (
            strategy.spec.status == "watch"
            and paused is not None
            and (resumed is None or resumed[0] < paused[0])
            and not self._curated_since(name, paused[0])
            and not (self._edited_since is not None and self._edited_since(name, paused[0]))
        )
        if not still or paused is None:
            raise Refused("not_paused", f"strategy {name} is not paused from the web")
        # Review L5: hanya file yang persis sama dengan hasil pause web (sha256) yang dibalik.
        current = hashlib.sha256(strategy.path.read_bytes()).hexdigest()
        if paused[1].get("sha256") != current:
            raise Refused("file_changed", f"{name} changed after the web pause; edit it by hand")
        return self._apply(strategy, "active", "unpaused")

    def _find(self, name: str) -> Strategy:
        for strategy in load_strategies(self._paths.skills).strategies:
            if strategy.spec.name == name:
                return strategy
        raise Refused("unknown_strategy", f"strategy {name} does not load")

    def _curated_since(self, name: str, since: str) -> bool:
        with closing(db.open_database(self._paths.state_db, "state")) as conn:
            row = conn.execute(
                "SELECT 1 FROM strategy_curation WHERE name = ? AND evaluated_at > ?"
                " AND status_after != status_before LIMIT 1",
                (name, since),
            ).fetchone()
        return row is not None

    def _apply(self, strategy: Strategy, status: str, code: str) -> Outcome:
        before = strategy.spec.status
        raw = strategy.path.read_bytes()
        try:
            text = with_status(raw.decode("utf-8"), status)
        except (DraftError, UnicodeDecodeError, StopIteration) as exc:
            raise Refused("unreadable_strategy", f"cannot edit status: {exc}") from None
        was_reviewed = _review_matches(self._paths.state_db, strategy.spec.name, raw)
        _replace(strategy.path, text)
        if strategy.spec.created_by == "agent" and was_reviewed:
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            record_review(self._paths.state_db, strategy.spec.name, digest)
        if self._on_change is not None:
            self._on_change(strategy.spec.name, status)
        result: dict[str, object] = {
            "strategy": strategy.spec.name, "status_before": before, "status_after": status,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }  # fmt: skip
        return Outcome("done", code, result)


def _replace(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.web.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    keep_mode(path, path.parent)


def _review_matches(state_db: Path, name: str, raw: bytes) -> bool:
    with closing(db.open_database(state_db, "state")) as conn:
        row = conn.execute("SELECT sha256 FROM skill_reviews WHERE name = ?", (name,)).fetchone()
    return row is not None and row[0] == hashlib.sha256(raw).hexdigest()
