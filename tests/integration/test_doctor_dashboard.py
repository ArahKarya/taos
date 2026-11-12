"""`taos doctor` melaporkan mode akses dashboard dan TLS-nya (B58), tanpa isi kunci."""

from pathlib import Path

import pytest

from taos import doctor_dashboard
from taos.doctor import run_doctor
from taos.privsep import Principal
from tests.integration.dashboard.seed import make_profile
from tests.unit.dashboard.certs import write_cert


def _check(profile: str, name: str) -> tuple[str, str]:
    found = {c.name: c for c in run_doctor(profile).checks}
    return found[name].status, found[name].detail


def test_token_mode_adds_no_dashboard_lines() -> None:
    make_profile("demo")

    names = [c.name for c in run_doctor("demo").checks]

    assert not [n for n in names if n.startswith("dashboard:")]


def test_tailnet_mode_warns_plainly_about_no_login() -> None:
    make_profile(
        "demo", token=None, config="equity_allocation: 1000\ndashboard:\n  auth: tailnet\n"
    )

    status, detail = _check("demo", "dashboard:auth")

    assert status == "warn"
    assert "NO login" in detail
    assert "Tailscale" in detail


def test_tls_ok_and_failure_never_print_key_material(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path)
    config = f"equity_allocation: 1000\ndashboard:\n  tls_cert: {cert}\n  tls_key: {key}\n"
    make_profile("good", config=config)
    key.chmod(0o644)
    make_profile("bad", config=config.replace("good", "bad"))

    status, detail = _check("bad", "dashboard:tls")
    key.chmod(0o600)
    ok_status, ok_detail = _check("good", "dashboard:tls")

    assert status == "fail"
    assert "chmod 600" in detail
    assert ok_status == "ok"
    assert "valid until" in ok_detail
    assert "PRIVATE KEY" not in detail + ok_detail


def _tailnet_tls_profile(tmp_path: Path, name: str) -> Path:
    cert, key = write_cert(tmp_path)
    config = (
        "equity_allocation: 1000\ndashboard:\n  auth: tailnet\n"
        f"  tls_cert: {cert}\n  tls_key: {key}\n"
    )
    make_profile(name, token=None, config=config)
    return key


def test_tls_key_of_the_dashboard_user_does_not_fail_the_daemon_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gladi Linux (U3): kunci TLS milik taos-dash (runbook) sedangkan doctor berjalan sebagai
    # taos (ExecStartPre taos-run@). Dulu: `fail` "must be owned by the user running the
    # dashboard" -> taos run tidak bisa start. Kini kunci dinilai untuk user dashboard.
    key = _tailnet_tls_profile(tmp_path, "demo")
    owner = key.stat().st_uid
    dash = Principal("taos-dash", owner, frozenset({owner}))
    monkeypatch.setattr(doctor_dashboard, "principal", lambda _user: dash)
    monkeypatch.setattr(doctor_dashboard.os, "geteuid", lambda: owner + 4242)

    status, detail = _check("demo", "dashboard:tls")

    assert status == "ok"
    assert "taos-dash" in detail
    assert "PRIVATE KEY" not in detail


def test_tls_problem_of_the_dashboard_user_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Kunci masih milik taos padahal dashboard kini taos-dash: dashboard akan menolak start,
    # tetapi itu bukan alasan menghentikan daemon trading (warn, bukan fail).
    _tailnet_tls_profile(tmp_path, "demo")
    monkeypatch.setattr(
        doctor_dashboard, "principal", lambda _user: Principal("taos-dash", 4242, frozenset())
    )

    status, detail = _check("demo", "dashboard:tls")

    assert status == "warn"
    assert "taos-dash" in detail
