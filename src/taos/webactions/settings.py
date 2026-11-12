"""Aksi `settings-apply` / `settings-cancel` + penerap pelonggaran yang jatuh tempo (U4a, B61).

Hanya daemon yang menulis `config.yaml`. Urutan: cek `base_hash` (409 `stale_base`) -> berkas
sekarang valid -> rencana (klasifikasi) -> validasi kandidat penuh DAN kandidat langsung dengan
`parse_config` yang sama dengan CLI/daemon -> backup -> tulis atomik -> penanda guard -> audit.
"""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from taos.config.loader import ConfigError, config_hash, parse_config
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.settings.configwrite import write_config
from taos.settings.fields import DELAY_MODES, LOOSEN_DELAY_S
from taos.settings.files import SettingsWriteError, file_hash, read_bytes
from taos.settings.patch import (
    Change,
    Plan,
    PlanError,
    Row,
    apply_staged,
    file_value,
    plan,
    still_old,
)
from taos.settings.store import Record, SettingsStore, StagedRow
from taos.settings.yamltext import dump_raw, load_raw
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome

_log = logging.getLogger("taos.webactions")
TICK_S = 15.0


@dataclass(frozen=True)
class _Current:
    data: bytes
    config: TaosConfig
    raw: dict[str, Any]


@dataclass(frozen=True)
class _Written:
    backup: str
    old_hash: str
    new_hash: str
    old_config: str
    new_config: str


class SettingsActions:
    def __init__(self, paths: ProfilePaths, store: SettingsStore, *,  # noqa: PLR0913
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 delay_s: int = LOOSEN_DELAY_S, running_mode: str | None = None,
                 promotion_pending: Callable[[], bool] = lambda: False) -> None:  # fmt: skip
        self._paths = paths
        self._store = store
        self._clock = clock
        self._delay_s = delay_s
        # Review M2: mode daemon yang BERJALAN dan stage promosi ke live ikut menentukan delay.
        self._running_mode = running_mode
        self._promotion_pending = promotion_pending
        self.lock = threading.Lock()  # satu penulis config/.env per profil

    def delay_reason(self, file_mode: str) -> str | None:
        """Review M2: kenapa pelonggaran ditunda (None = tidak ditunda). Mode BERKAS atau mode
        BERJALAN live/live_micro, atau stage promosi ke sana. Demosi (berkas langsung `shadow`)
        tidak memperpendek tunda selama daemon live berjalan atau promosi menunggu cool-off.
        Satu aturan untuk `settings-apply` dan `GET settings` (`delay_applies`/`delay_reason`)."""
        if file_mode in DELAY_MODES:
            return "file_mode_live"
        if self._running_mode in DELAY_MODES:
            return "running_mode_live"
        try:
            return "promotion_stage_open" if self._promotion_pending() else None
        except Exception:
            _log.exception("could not read the promotion stage; delaying the loosening")
            return "promotion_stage_unknown"  # fail-closed

    def delays_loosening(self, file_mode: str) -> bool:
        return self.delay_reason(file_mode) is not None

    def executors(self) -> dict[str, Executor]:
        return {"settings-apply": self.apply, "settings-cancel": self.cancel}

    # --- membaca + menulis -------------------------------------------------------------------

    def _current(self) -> _Current:
        try:
            data = read_bytes(self._paths.config)
            config = parse_config(data.decode("utf-8"))
            return _Current(data, config, load_raw(data.decode("utf-8")))
        except (ConfigError, UnicodeDecodeError) as exc:
            message = f"config.yaml is not valid now: {str(exc)[:240]}"
            raise Refused("config_invalid", message) from None
        except SettingsWriteError as exc:
            raise Refused("config_unreadable", str(exc)) from None

    def _write(self, current: _Current, raw: dict[str, Any]) -> _Written:
        parsed: list[TaosConfig] = []

        def render(name: str) -> bytes:
            text = dump_raw(raw, name)
            parsed.append(parse_config(text))  # sama dengan yang dimuat start berikutnya
            return text.encode("utf-8")

        done = write_config(self._paths, current.data, render, now=self._clock(), web=True)
        return _Written(done.backup, done.old_hash, done.new_hash, config_hash(current.config),
                        config_hash(parsed[0]))  # fmt: skip

    # --- settings-apply ----------------------------------------------------------------------

    def apply(self, params: dict[str, object], ctx: Context) -> Outcome:
        changes = [Change(str(c["path"]), c["value"]) for c in _changes(params)]
        with self.lock:
            current = self._current()
            if file_hash(current.data) != params.get("base_hash"):
                raise Refused(
                    "stale_base", "config.yaml changed since you loaded it; reload settings"
                )
            delay = self.delays_loosening(current.config.mode)
            try:
                found = plan(current.raw, current.config, changes, delay=delay)
            except PlanError as exc:
                raise Refused(exc.code, exc.message) from None
            _validate(found)
            written = self._write(current, found.now_raw) if found.writes else None
            return self._finish(found, written, ctx)

    def _finish(self, found: Plan, written: _Written | None, ctx: Context) -> Outcome:
        staged_paths = {s.path for s in found.staged}
        dropped = self._store.supersede(sorted(found.touched - staged_paths), ctx.action_id)
        if dropped:  # pengetatan/nilai sama membuang pelonggaran tertunda path itu: tercatat
            self._store.record(Record("settings_staged_cancelled", ctx.action_id, ctx.who.login,
                                      tuple(dropped), detail="superseded"))  # fmt: skip
        ids = self._store.stage(found.staged, login=ctx.who.login, action_id=ctx.action_id,
                                delay_s=self._delay_s)  # fmt: skip
        by_path = {s.path: ids[i] for i, s in enumerate(found.staged)}
        rows = [_row_json(r, by_path) for r in found.rows]
        hashes = _hashes(written)
        if written is not None:
            self._store.record(Record("settings_applied", ctx.action_id, ctx.who.login,
                                      _paths(found.rows, "now"), None, hashes, written.backup,
                                      rows))  # fmt: skip
        if found.staged:
            self._store.record(Record("settings_staged", ctx.action_id, ctx.who.login,
                                      tuple(sorted(staged_paths)), diff=rows))  # fmt: skip
        result: dict[str, object] = {
            "written": written is not None, "old_file_hash": hashes[0], "new_file_hash": hashes[1],
            "old_config_hash": hashes[2], "new_config_hash": hashes[3],
            "backup": written.backup if written else None, "comments_preserved": False,
            "restart_required": written is not None, "changes": rows,
            "staged": [i for i, _ in ids],
        }  # fmt: skip
        return Outcome("done", _code(written is not None, bool(found.staged)), result)

    # --- settings-cancel ---------------------------------------------------------------------

    def cancel(self, params: dict[str, object], ctx: Context) -> Outcome:
        staged_id = str(params["staged_id"])
        with self.lock:
            row = self._store.get(staged_id)
            done = row is not None and self._store.finish(staged_id, "cancelled", ctx.action_id)
            if row is None or not done:
                raise Refused("not_staged", "this staged change is no longer pending")
            self._store.record(Record("settings_staged_cancelled", ctx.action_id, ctx.who.login,
                                      (row.path,)))  # fmt: skip
        return Outcome("done", "cancelled", {"staged_id": staged_id, "path": row.path})

    # --- jatuh tempo -------------------------------------------------------------------------

    def apply_due(self) -> int:
        """Pelonggaran yang tundanya habis, ditulis di atas berkas SEKARANG; jumlah yang terapan."""
        now = self._clock()
        applied = 0
        with self.lock:
            for row in [r for r in self._store.pending() if r.due_at <= now]:
                applied += self._apply_one(row)
        return applied

    def _apply_one(self, row: StagedRow) -> int:
        try:
            current = self._current()
            if not still_old(current.config, row.staged()):
                return self._stale(row, file_value(current.config, row.staged()))
            raw = apply_staged(current.raw, [row.staged()])
            written = self._write(current, raw)
        except (Refused, PlanError, ConfigError, SettingsWriteError) as exc:
            detail = getattr(exc, "message", None) or str(exc)
            self._store.finish(row.id, "failed", detail)
            self._store.record(Record("settings_staged_failed", row.action_id, row.login,
                                      (row.path,), detail=detail))  # fmt: skip
            _log.warning("staged setting %s not applied: %s", row.path, detail[:200])
            return 0
        self._store.finish(row.id, "applied")
        self._store.record(Record("settings_staged_applied", row.action_id, row.login, (row.path,),
                                  None, _hashes(written), written.backup,
                                  {"value": row.value}))  # fmt: skip
        _log.warning("staged setting %s applied after the loosening delay", row.path)
        return 1

    def _stale(self, row: StagedRow, now_value: object) -> int:
        """Review M1: path ini diubah di luar web sejak ditunda -> tidak ditulis, tercatat."""
        detail = "config.yaml changed this value since it was staged; not applied"
        self._store.finish(row.id, "stale", detail)
        self._store.record(Record("settings_staged_stale", row.action_id, row.login, (row.path,),
                                  diff={"value": row.value, "staged_old": row.old,
                                        "file": now_value}, detail=detail))  # fmt: skip
        _log.warning("staged setting %s is stale (file value changed since staging)", row.path)
        return 0

    def serve(self, stop: threading.Event) -> threading.Thread:
        def loop() -> None:
            while not stop.is_set():
                try:
                    self.apply_due()
                except Exception:
                    _log.exception("staged settings check failed")
                stop.wait(TICK_S)

        thread = threading.Thread(target=loop, name="taos-settings-due", daemon=True)
        thread.start()
        return thread


def _validate(found: Plan) -> None:
    for raw in (found.full_raw, found.now_raw):
        try:
            parse_config(dump_raw(raw, None))
        except ConfigError as exc:
            raise Refused("config_invalid", str(exc)[:300]) from None


def _changes(params: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", params.get("changes") or [])


def _hashes(written: _Written | None) -> tuple[str | None, str | None, str | None, str | None]:
    if written is None:
        return None, None, None, None
    return written.old_hash, written.new_hash, written.old_config, written.new_config


def _paths(rows: Sequence[Row], applied: str) -> tuple[str, ...]:
    return tuple(sorted({r.path for r in rows if r.applied == applied}))


def _row_json(row: Row, staged: dict[str, tuple[str, datetime]]) -> dict[str, object]:
    found = staged.get(row.path) if row.applied == "staged" else None
    return {
        "path": row.path, "label": row.label, "old": row.old, "new": row.new,
        "direction": row.direction, "applied": row.applied,
        "staged_id": found[0] if found else None,
        "due_at": zulu(found[1]) if found else None,
        "added": list(row.added) if row.added is not None else None,
        "removed": list(row.removed) if row.removed is not None else None,
    }  # fmt: skip


def zulu(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _code(written: bool, staged: bool) -> str:
    if written and staged:
        return "applied_and_staged"
    return "applied" if written else ("staged" if staged else "no_change")
