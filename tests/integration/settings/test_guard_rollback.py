"""Review U4/U5 M3: guard anti-brick tidak pernah membatalkan pengetatan.

Rollback HANYA bila berkas sekarang benar-benar tidak bisa start (parse/validasi/mode, atau
pemeriksaan doctor offline yang deterministik untuk berkas: izin `.env`, rahasia wajib, kunci
Hyperliquid, adapter live). Kegagalan start sementara (jaringan, OOM, log tidak bisa ditulis)
tidak pernah memulihkan apa pun. Pemulihan tidak pernah lebih longgar dari berkas sekarang di
field risiko mana pun (termasuk `mode`), dan `.env` tidak pernah dikembalikan (kunci yang dicabut
tidak pernah kembali).
"""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import pytest
from dotenv import dotenv_values

from taos.config.loader import load_config
from taos.settings import guard
from taos.settings.files import BACKUP_DIR, backup, file_hash
from tests.integration.settings.rig import BINANCE_KEY, PAPER, PROFILE, Daemon, daemon


def _web_write(d: Daemon, text: str) -> str:
    """Seolah penulis web (berkode cacat) menulis `text`: backup + penanda + berkas baru."""
    name = backup(d.paths.config, d.paths.config.read_bytes())
    d.paths.config.write_text(text)
    guard.mark(d.paths, "config.yaml", name, file_hash(text.encode()))
    return name


def _audit(d: Daemon, kind: str) -> list[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(d.paths.state_db)) as conn:
        return conn.execute(
            "SELECT paths, diff, detail, backup FROM settings_changes WHERE kind = ?"
            " ORDER BY rowid", (kind,),
        ).fetchall()  # fmt: skip


def _max_order(d: Daemon) -> Decimal:
    return load_config(d.paths.config).risk.max_order_pct


def test_a_transient_start_failure_never_undoes_a_tightening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repro review: pengetatan 2 -> 1, start gagal sementara, start berikutnya -> kembali 2."""
    with daemon() as d:
        assert d.apply(("risk.max_order_pct", "1"))["result_code"] == "applied"
        for start in range(5):  # tiap percobaan systemd = INVOCATION_ID baru, tanpa konfirmasi
            monkeypatch.setenv("INVOCATION_ID", f"inv-{start}")
            assert guard.recover_and_record(d.paths) is None
        assert _max_order(d) == Decimal(1)
        assert _audit(d, "config_rolled_back") == []


def test_a_transient_failure_never_undoes_an_env_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    new_key = "ROTATED" + "Z9" * 28 + "q"
    with daemon(PAPER) as d:  # kunci venue di live = CLI saja (review L3)
        body = {"confirm": PROFILE, "name": "BINANCE_API_KEY", "value": new_key}
        assert d.act("secret-set", body)["result_code"] == "secret_set"
        for start in range(3):
            monkeypatch.setenv("INVOCATION_ID", f"inv-{start}")
            assert guard.recover(d.paths) is None
        assert dotenv_values(d.paths.env)["BINANCE_API_KEY"] == new_key


def test_a_broken_write_restores_the_latest_startable_file_not_the_first_backup() -> None:
    with daemon() as d:
        d.apply(("risk.max_order_pct", "1.5"))
        d.apply(("risk.max_order_pct", "1.2"))
        text = d.paths.config.read_text()
        _web_write(d, text.replace("max_order_pct: 1.2", "max_order_pct: 9000"))

        found = guard.recover_and_record(d.paths)

        assert found is not None
        assert found.rolled_back
        assert _max_order(d) == Decimal("1.2")  # bukan backup pertama (2)


def test_restoring_reapplies_tightenings_of_the_broken_file() -> None:
    """Berkas rusak (rahasia wajib hilang) juga MENGETATKAN: pengetatan itu tetap berlaku."""
    with daemon() as d:
        d.apply(("risk.max_order_pct", "1"))
        broken = d.paths.config.read_text().replace("max_order_pct: 1", "max_order_pct: 0.5")
        broken += "gateway:\n  telegram:\n    allowed_user_ids: [123]\n"  # butuh TELEGRAM token
        _web_write(d, broken)
        assert guard.file_problem(d.paths) is not None

        found = guard.recover_and_record(d.paths)

        assert found is not None
        assert found.rolled_back
        config = load_config(d.paths.config)
        assert config.risk.max_order_pct == Decimal("0.5")
        assert config.gateway.telegram.allowed_user_ids == ()
        [(paths, diff, detail, _backup)] = _audit(d, "config_rolled_back")
        rows = {r["path"]: r for r in json.loads(diff)}
        assert rows["gateway.telegram.allowed_user_ids"] == {
            "path": "gateway.telegram.allowed_user_ids",
            "from": [123],
            "to": [],
        }
        assert "risk.max_order_pct" not in rows  # pengetatan dipertahankan = tidak berubah
        assert "secrets" in detail
        assert "gateway.telegram.allowed_user_ids" in json.loads(paths)


def test_restoring_never_undoes_a_demotion() -> None:
    with daemon() as d:
        text = d.paths.config.read_text().replace("mode: live_micro", "mode: shadow")
        _web_write(d, text + "gateway:\n  telegram:\n    allowed_user_ids: [123]\n")

        found = guard.recover(d.paths)

        assert found is not None
        assert found.rolled_back
        config = load_config(d.paths.config)
        assert config.mode == "shadow"  # backup = live_micro; mode berkas sekarang lebih ketat
        assert config.gateway.telegram.allowed_user_ids == ()


def test_an_unset_secret_is_never_restored_even_when_the_daemon_cannot_start() -> None:
    with daemon() as d:
        d.act("secret-unset", {"confirm": PROFILE, "name": "BINANCE_API_KEY"})  # wajib di live
        assert guard.file_problem(d.paths) is not None

        found = guard.recover_and_record(d.paths)

        assert found is not None
        assert not found.rolled_back
        assert "BINANCE_API_KEY" not in dotenv_values(d.paths.env)
        assert _audit(d, "config_rolled_back") == []
        [(_paths, _diff, detail, _backup)] = _audit(d, "config_rollback_skipped")
        assert ".env" in detail
        assert not (d.paths.root / BACKUP_DIR / guard.MARKER).exists()
        assert BINANCE_KEY not in d.paths.env.read_text()


def test_no_startable_candidate_leaves_the_file_and_records_why() -> None:
    with daemon() as d:
        d.act("secret-unset", {"confirm": PROFILE, "name": "BINANCE_API_SECRET"})
        before = d.paths.config.read_text()
        _web_write(d, before.replace("max_order_pct: 2", "max_order_pct: 1"))

        found = guard.recover_and_record(d.paths)

        assert found is not None
        assert not found.rolled_back
        assert d.paths.config.read_text() == before.replace("max_order_pct: 2", "max_order_pct: 1")
        assert len(_audit(d, "config_rollback_skipped")) == 1


def test_a_legacy_marker_is_still_honoured() -> None:
    with daemon() as d:
        good = d.paths.config.read_text()
        name = backup(d.paths.config, d.paths.config.read_bytes())
        bad = good.replace("max_order_pct: 2", "max_order_pct: 9000")
        d.paths.config.write_text(bad)
        legacy = {"files": {"config.yaml": {"backup": name, "new_hash": file_hash(bad.encode())}},
                  "starts": 1, "invocation": "old"}  # fmt: skip
        (d.paths.root / BACKUP_DIR / guard.MARKER).write_text(json.dumps(legacy))

        found = guard.recover(d.paths)

        assert found is not None
        assert found.rolled_back
        assert d.paths.config.read_text() == good
