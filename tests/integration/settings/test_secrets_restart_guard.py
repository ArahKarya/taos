"""U4a (B61) sabotase: nilai rahasia tidak pernah keluar; restart & guard start anti-brick."""

import hashlib
import json
import logging
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values
from typer.testing import CliRunner

from taos.cli import app
from taos.config.loader import load_config
from taos.run import RUN_MODES, _load  # pyright: ignore[reportPrivateUsage]
from taos.settings import guard
from taos.settings.files import BACKUP_DIR, backup, file_hash
from taos.webactions.settings_ops import RESTART_EXIT_CODE
from tests.integration.settings.rig import BINANCE_KEY, PAPER, PROFILE, Daemon, daemon

NEW_KEY = "PLANTEDnew" + "K8" * 27
SYSTEMD = {"INVOCATION_ID": "0123456789abcdef"}
REPO = Path(__file__).resolve().parents[3]


def _db_bytes(d: Daemon) -> bytes:
    return b"".join(p.read_bytes() for p in d.paths.root.glob("state.db*"))


def _everything_but_env(d: Daemon, replies: list[object]) -> list[bytes]:
    texts = [json.dumps(replies).encode(), _db_bytes(d), d.paths.config.read_bytes()]
    texts += [p.read_bytes() for p in (d.paths.root / "logs").rglob("*") if p.is_file()]
    return texts


def test_secret_value_never_appears_in_reply_audit_db_or_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with daemon(PAPER) as d:  # kunci venue di live = CLI saja (review L3)
        body = {"confirm": PROFILE, "name": "BINANCE_API_KEY", "value": NEW_KEY}
        replies: list[object] = [d.act("secret-set", body)]
        replies.append(d.act("secret-set", {**body, "value": NEW_KEY + "\nX=1"}))  # ditolak
        replies.append(d.act("secret-unset", {"confirm": PROFILE, "name": "GITHUB_TOKEN"}))
        replies.append(d.ops.info({}))

        assert replies[0]["result_code"] == "secret_set"  # pyright: ignore[reportIndexIssue]
        assert replies[1]["result_code"] == "bad_secret_format"  # pyright: ignore[reportIndexIssue]
        assert dotenv_values(d.paths.env)["BINANCE_API_KEY"] == NEW_KEY
        assert stat.S_IMODE(d.paths.env.stat().st_mode) == 0o600
        digest = hashlib.sha256(NEW_KEY.encode()).hexdigest().encode()
        # Sidik idempotensi U3 bila nilai polos ikut di-hash (harus TIDAK pernah tersimpan).
        plain = {"a": "secret-set", "p": {"name": "BINANCE_API_KEY", "value": NEW_KEY}, "r": None}
        plain_print = hashlib.sha256(json.dumps(plain, sort_keys=True).encode()).hexdigest()
        for blob in [*_everything_but_env(d, replies), caplog.text.encode()]:
            for needle in (NEW_KEY.encode(), b"PLANTED", digest, plain_print.encode()):
                assert needle not in blob
        assert b"BINANCE_API_KEY" in _db_bytes(d)  # nama tercatat, nilai tidak


def test_backups_of_env_stay_private() -> None:
    with daemon(PAPER) as d:
        d.act("secret-set", {"confirm": PROFILE, "name": "BINANCE_API_KEY", "value": NEW_KEY})
        envs = list((d.paths.root / BACKUP_DIR).glob(".env.*"))
        assert envs
        assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in envs)
        assert stat.S_IMODE((d.paths.root / BACKUP_DIR).stat().st_mode) == 0o700


def test_restart_outside_systemd_is_refused() -> None:
    with daemon() as d:
        reply = d.act("daemon-restart", {"confirm": PROFILE})
        assert reply["result_code"] == "not_supervised"
        assert d.restarts == []


def test_restart_needs_a_startable_config() -> None:
    with daemon(environ=SYSTEMD) as d:
        d.act("secret-unset", {"confirm": PROFILE, "name": "BINANCE_API_SECRET"})
        reply = d.act("daemon-restart", {"confirm": PROFILE})
        assert reply["result_code"] == "secrets_invalid"  # live_micro butuh kunci binance
        with d.paths.env.open("a") as env:  # kunci venue di live: lewat shell (review L3)
            env.write(f"BINANCE_API_SECRET={'B' * 64}\n")
        reply = d.act("daemon-restart", {"confirm": PROFILE})
        assert (reply["result_code"], reply["result"]["exit_code"]) == ("restarting", 75)
        assert d.restarted.wait(5)
        assert d.act("daemon-restart", {"confirm": PROFILE})["result_code"] == "restart_pending"
    assert RESTART_EXIT_CODE == 75


def test_guard_runnable_modes_match_taos_run() -> None:
    assert guard.RUNNABLE_MODES == RUN_MODES


def _web_write(d: Daemon, text: str) -> str:
    """Seolah penulis web (berkode cacat) menulis `text`: backup + penanda + berkas baru."""
    name = backup(d.paths.config, d.paths.config.read_bytes())
    d.paths.config.write_text(text)
    guard.mark(d.paths, "config.yaml", name, file_hash(text.encode()))
    return name


def test_a_web_written_config_that_cannot_load_is_rolled_back_before_start() -> None:
    with daemon() as d:
        good = d.paths.config.read_text()
        _web_write(d, good.replace("max_order_pct: 2", "max_order_pct: 200"))

        paths, config = _load(PROFILE, lambda _line: None)  # jalur start `taos run`

        assert paths.config.read_text() == good
        assert config.risk.max_order_pct == 2
        assert not (d.paths.root / BACKUP_DIR / guard.MARKER).exists()
        assert b"config_rolled_back" in _db_bytes(d)


def test_a_start_that_never_confirmed_is_not_rolled_back_when_the_file_starts() -> None:
    """Review M3: crash/doctor-jaringan setelah memuat berkas yang VALID tidak memulihkan apa pun
    (sebelumnya: start kedua tanpa konfirmasi = backup pertama dipulihkan)."""
    with daemon() as d:
        reply = d.apply(("risk.max_order_pct", "1.5"))
        assert reply["result_code"] == "applied"
        for _start in range(3):  # ExecStartPre, taos run, lalu percobaan systemd berikutnya
            assert guard.recover(d.paths) is None
        assert str(load_config(d.paths.config).risk.max_order_pct) == "1.5"


def test_a_confirmed_start_keeps_the_change() -> None:
    with daemon() as d:
        d.apply(("risk.max_order_pct", "1.5"))
        assert guard.recover(d.paths) is None
        guard.confirm(d.paths)
        assert guard.recover(d.paths) is None
        assert str(load_config(d.paths.config).risk.max_order_pct) == "1.5"


def test_a_cli_edit_after_the_web_write_is_never_reverted() -> None:
    with daemon() as d:
        d.apply(("risk.max_order_pct", "1.5"))
        d.paths.config.write_text("mode: paper\nrisk: {max_order_pct: 9000}\n")  # rusak, CLI

        assert guard.recover(d.paths) is None
        assert "9000" in d.paths.config.read_text()


def test_a_broken_web_config_after_two_tightenings_keeps_both() -> None:
    with daemon() as d:
        d.apply(("risk.max_order_pct", "1.5"))
        d.apply(("risk.max_order_pct", "1.2"))
        _web_write(d, d.paths.config.read_text().replace("1.2", "9000"))

        assert guard.recover(d.paths) is not None
        assert str(load_config(d.paths.config).risk.max_order_pct) == "1.2"


def test_an_env_unset_that_breaks_start_is_never_undone() -> None:
    """Review M3: kunci yang dihapus/dirotasi dari web tidak pernah kembali lewat guard."""
    with daemon() as d:
        d.act("secret-unset", {"confirm": PROFILE, "name": "BINANCE_API_KEY"})  # wajib di live

        found = guard.recover(d.paths)

        assert found is not None
        assert not found.rolled_back
        assert "BINANCE_API_KEY" not in dotenv_values(d.paths.env)
        assert BINANCE_KEY not in d.paths.env.read_text()
        assert stat.S_IMODE(d.paths.env.stat().st_mode) == 0o600


def test_config_recover_cli_is_the_first_exec_start_pre() -> None:
    unit = (REPO / "deploy" / "taos-run@.service").read_text()
    pre = [line for line in unit.splitlines() if line.startswith("ExecStartPre=")]
    assert pre[0].endswith("taos config-recover --profile %i")
    assert "RestartForceExitStatus=75" in unit
    assert "Restart=on-failure" in unit
    with daemon() as d:
        _web_write(d, "mode: paper\nrisk: {max_order_pct: 9000}\n")
        out = CliRunner().invoke(app, ["config-recover", "--profile", PROFILE])
        assert out.exit_code == 0, out.output
        assert "rolled back" in out.output
        assert "max_order_pct: 2" in d.paths.config.read_text()
