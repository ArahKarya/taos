"""Review U4/U5 M1: pelonggaran tertunda tidak pernah menimpa pengetatan operator yang lebih baru.

Saat jatuh tempo, nilai berkas SEKARANG dibandingkan dengan nilai `old` saat ditunda; beda = baris
`stale`, audit `settings_staged_stale`, tidak ada yang ditulis.
"""

import sqlite3
from contextlib import closing
from decimal import Decimal

from taos.config.loader import load_config
from tests.integration.settings.rig import Daemon, daemon


def _status(d: Daemon) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        return conn.execute("SELECT path, status FROM settings_staged ORDER BY rowid").fetchall()


def _kinds(d: Daemon) -> list[str]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        return [r[0] for r in conn.execute("SELECT kind FROM settings_changes ORDER BY rowid")]


def _cli_edit(d: Daemon, old: str, new: str) -> None:
    text = d.paths.config.read_text()
    assert old in text
    d.paths.config.write_text(text.replace(old, new))


def test_a_staged_loosening_never_overwrites_a_later_cli_tightening() -> None:
    """Repro review: tunda 2 -> 5, operator mengetatkan ke 1 lewat CLI, 31 menit -> 5 tertulis."""
    with daemon() as d:
        assert d.apply(("risk.max_order_pct", "5"))["result_code"] == "staged"
        _cli_edit(d, "max_order_pct: 2", "max_order_pct: 1")
        before = d.paths.config.read_bytes()
        d.clock.advance(minutes=31)

        assert d.settings.apply_due() == 0

        assert d.paths.config.read_bytes() == before
        assert load_config(d.paths.config).risk.max_order_pct == Decimal(1)
        assert _status(d) == [("risk.max_order_pct", "stale")]
        assert _kinds(d)[-1] == "settings_staged_stale"


def test_a_staged_allowlist_add_is_stale_when_the_list_changed() -> None:
    with daemon() as d:
        d.apply(("risk.allowlist.binance", ["BTC/USDT", "ETH/USDT", "SOL/USDT"]))
        _cli_edit(d, "binance: [BTC/USDT, ETH/USDT]", "binance: [BTC/USDT]")
        d.clock.advance(minutes=31)

        assert d.settings.apply_due() == 0

        assert load_config(d.paths.config).risk.allowlist["binance"] == ("BTC/USDT",)
        assert _status(d) == [("risk.allowlist.binance", "stale")]


def test_an_unrelated_cli_edit_or_same_value_respelled_still_applies() -> None:
    with daemon() as d:
        d.apply(("risk.max_order_pct", "5"))
        _cli_edit(d, "max_order_pct: 2", "max_order_pct: 2.0\n  daily_loss_pct: 2")
        d.clock.advance(minutes=31)

        assert d.settings.apply_due() == 1

        config = load_config(d.paths.config)
        assert config.risk.max_order_pct == Decimal(5)
        assert config.risk.daily_loss_pct == Decimal(2)  # edit CLI lain tetap
        assert _status(d) == [("risk.max_order_pct", "applied")]
