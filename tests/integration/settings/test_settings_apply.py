"""U4a (B61): settings-apply di daemon — tulis atomik + backup, konkurensi optimistis, delay."""

import json
import sqlite3
import stat
from contextlib import closing
from decimal import Decimal

from taos.config.loader import load_config
from taos.settings.files import BACKUP_DIR
from taos.settings.guard import MARKER
from tests.integration.settings.rig import PAPER, Daemon, daemon


def _changes(d: Daemon) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        return conn.execute("SELECT kind, paths FROM settings_changes ORDER BY rowid").fetchall()


def _staged(d: Daemon) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        sql = "SELECT path, status, due_at FROM settings_staged ORDER BY rowid"
        return conn.execute(sql).fetchall()


def test_tightening_is_written_atomically_with_backup_and_audit() -> None:
    with daemon() as d:
        old = d.paths.config.read_text()
        reply = d.apply(("risk.max_order_pct", "1.5"))

        assert (reply["status"], reply["result_code"]) == ("done", "applied")
        result = reply["result"]
        assert result["comments_preserved"] is False
        assert result["restart_required"] is True
        assert result["changes"][0]["direction"] == "tightens"
        assert result["old_file_hash"] != result["new_file_hash"]
        assert load_config(d.paths.config).risk.max_order_pct == Decimal("1.5")
        assert stat.S_IMODE(d.paths.config.stat().st_mode) == 0o640  # mode provisi dijaga
        backups = d.paths.root / BACKUP_DIR
        assert (backups / result["backup"]).read_text() == old  # komentar ada di backup
        assert (backups / MARKER).exists()  # guard start menunggu konfirmasi
        assert _changes(d) == [("settings_applied", '["risk.max_order_pct"]')]
        row = _ui_action(d, reply["action_id"])
        assert json.loads(row[1])["new_file_hash"] == result["new_file_hash"]


def _ui_action(d: Daemon, action_id: str) -> tuple[str, str]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        return conn.execute("SELECT status, result FROM ui_actions WHERE id = ?",
                            (action_id,)).fetchone()  # fmt: skip


def test_stale_base_is_refused_and_nothing_written() -> None:
    with daemon() as d:
        body = {"confirm": "demo", "base_hash": "0" * 64,
                "changes": [{"path": "risk.max_order_pct", "value": "1"}]}  # fmt: skip
        before = d.paths.config.read_bytes()

        reply = d.act("settings-apply", body)

        assert (reply["status"], reply["result_code"]) == ("refused", "stale_base")
        assert d.paths.config.read_bytes() == before
        assert not (d.paths.root / BACKUP_DIR / MARKER).exists()


def test_concurrent_edit_between_load_and_apply_is_refused() -> None:
    with daemon() as d:
        base = d.base()
        d.paths.config.write_text(d.paths.config.read_text() + "\n# CLI edit\n")
        body = {"confirm": "demo", "base_hash": base,
                "changes": [{"path": "risk.max_order_pct", "value": "1"}]}  # fmt: skip
        assert d.act("settings-apply", body)["result_code"] == "stale_base"


def test_invalid_combination_is_refused_by_the_same_validator() -> None:
    with daemon() as d:
        before = d.paths.config.read_bytes()
        reply = d.apply(("risk.daily_loss_pct", "0.5"))  # < rugi per trade 1%

        assert (reply["status"], reply["result_code"]) == ("refused", "config_invalid")
        assert "daily_loss_pct" in reply["message"]
        assert d.paths.config.read_bytes() == before


def test_mode_and_cli_only_paths_are_bad_requests() -> None:
    with daemon() as d:
        for path, value in (("mode", "live"), ("dashboard.operators", ["x"]),
                            ("venues.binance.testnet", False)):  # fmt: skip
            reply = d.apply((path, value))
            assert (reply["status"], reply["result_code"]) == ("refused", "bad_request")


def test_paper_loosening_applies_immediately() -> None:
    with daemon(PAPER) as d:
        reply = d.apply(("risk.daily_loss_pct", "4"))
        assert reply["result_code"] == "applied"
        assert load_config(d.paths.config).risk.daily_loss_pct == Decimal(4)


def test_allowlist_removal_now_addition_staged_in_live_micro() -> None:
    with daemon() as d:
        reply = d.apply(("risk.allowlist.binance", ["BTC/USDT", "SOL/USDT"]))

        assert reply["result_code"] == "applied_and_staged"
        assert load_config(d.paths.config).risk.allowlist["binance"] == ("BTC/USDT",)
        assert [(p, s) for p, s, _ in _staged(d)] == [("risk.allowlist.binance", "pending")]
        d.clock.advance(minutes=31)
        assert d.settings.apply_due() == 1
        assert load_config(d.paths.config).risk.allowlist["binance"] == ("BTC/USDT", "SOL/USDT")


def test_cancel_and_tightening_drop_the_staged_change() -> None:
    with daemon() as d:
        staged = d.apply(("risk.max_order_pct", "3"))["result"]["staged"][0]
        cancel = d.act("settings-cancel", {"staged_id": staged})
        assert cancel["result_code"] == "cancelled"
        assert cancel["result"]["path"] == "risk.max_order_pct"
        assert d.act("settings-cancel", {"staged_id": staged})["result_code"] == "not_staged"

        d.apply(("risk.max_order_pct", "3"))
        d.apply(("risk.max_order_pct", "1"))  # tightening -> pending dibuang
        d.clock.advance(hours=2)
        assert d.settings.apply_due() == 0
        assert load_config(d.paths.config).risk.max_order_pct == Decimal(1)
        assert [s for _, s, _ in _staged(d)] == ["cancelled", "superseded"]


def test_due_change_that_became_invalid_is_not_written() -> None:
    with daemon() as d:
        d.apply(("risk.max_risk_per_trade_pct", "2"))  # loosening -> staged
        d.apply(("risk.daily_loss_pct", "1.5"))  # tightening, valid with per-trade 1%
        d.clock.advance(minutes=31)
        before = d.paths.config.read_bytes()

        assert d.settings.apply_due() == 0  # 2% per trade > 1.5% harian = tidak valid
        assert d.paths.config.read_bytes() == before
        assert [s for _, s, _ in _staged(d)] == ["failed"]
        assert ("settings_staged_failed", '["risk.max_risk_per_trade_pct"]') in _changes(d)
