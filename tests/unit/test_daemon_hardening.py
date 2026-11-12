"""Review U4/U5 L7: daemon `taos run` tanpa core dump dan (Linux) tidak bisa di-ptrace/dibaca
`/proc/<pid>/mem` oleh proses lain milik user yang sama. Helper yang sama dengan signer."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos import cli, hardening
from taos.signer import hardening as signer_hardening

REPO = Path(__file__).resolve().parents[2]


def test_the_run_unit_disables_core_dumps() -> None:
    unit = (REPO / "deploy" / "taos-run@.service").read_text(encoding="utf-8")
    assert "LimitCORE=0" in unit.splitlines()


def test_the_signer_reuses_the_same_helper() -> None:
    assert signer_hardening.harden_process is hardening.harden_process


@pytest.mark.parametrize(("environ", "hardened"), [({"INVOCATION_ID": "abc"}, 1), ({}, 0)])
def test_taos_run_under_systemd_hardens_the_process(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], hardened: int
) -> None:
    calls: list[str] = []
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(cli, "harden_process", lambda: calls.append("harden"))
    monkeypatch.setattr(cli, "run_profile", lambda *_a, **_k: 0)

    result = CliRunner().invoke(cli.app, ["run", "--profile", "demo"], env=environ)

    assert result.exit_code == 0, result.output
    assert len(calls) == hardened
