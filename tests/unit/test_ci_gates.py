"""Skrip gerbang CI: coverage per paket (NFR-05) dan audit dependensi (FR-SEC-06)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"ci_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


coverage_gate = _load("check_coverage")
audit = _load("audit_deps")


def _summary(lines: int, covered: int, branches: int = 0, hit: int = 0) -> dict[str, int]:
    return {
        "num_statements": lines,
        "covered_lines": covered,
        "num_branches": branches,
        "covered_branches": hit,
    }


# --- coverage per paket -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "module"),
    [
        ("src/taos/risk/engine.py", "taos.risk.engine"),
        ("/abs/site-packages/taos/oms/guardian.py", "taos.oms.guardian"),
        ("src\\taos\\oms\\panic.py", "taos.oms.panic"),
        ("scripts/other.py", None),
    ],
)
def test_module_of(path: str, module: str | None) -> None:
    assert coverage_gate.module_of(path) == module


def test_tally_counts_lines_and_branches_per_package_without_prefix_collisions() -> None:
    files = {
        "src/taos/risk/engine.py": _summary(90, 90, 10, 5),
        "src/taos/oms/oms.py": _summary(100, 99),
        "src/taos/omsx/other.py": _summary(100, 0),  # bukan bagian taos.oms
    }

    tallies = coverage_gate.tally(files, ["taos.risk", "taos.oms"])

    assert tallies["taos.risk"].percent == pytest.approx(95.0)
    assert tallies["taos.oms"].percent == pytest.approx(99.0)
    assert tallies["TOTAL"].measurable == 300


def test_gate_names_every_package_below_its_threshold() -> None:
    tallies = coverage_gate.tally(
        {"src/taos/risk/a.py": _summary(100, 94), "src/taos/oms/b.py": _summary(100, 95)},
        ["taos.risk", "taos.oms"],
    )

    problems = coverage_gate.failures(tallies, {"taos.risk": 95, "taos.oms": 95, "TOTAL": 80})

    assert problems == ["taos.risk: 94.00% < 95% required"]


def test_gate_fails_closed_when_a_package_was_not_measured() -> None:
    tallies = coverage_gate.tally({"src/taos/risk/a.py": _summary(10, 10)}, ["taos.oms"])

    assert coverage_gate.failures(tallies, {"taos.oms": 95}) == [
        "taos.oms: no coverage data (package not measured)"
    ]


def test_gate_thresholds_match_nfr_05() -> None:
    assert dict(coverage_gate.THRESHOLDS) == {"TOTAL": 80, "taos.risk": 95, "taos.oms": 95}


def test_gate_without_data_file_fails(tmp_path: Path) -> None:
    assert coverage_gate.main(["--data-file", str(tmp_path / "missing")]) == 1


# --- audit dependensi ---------------------------------------------------------------------


def test_findings_lists_each_vulnerability_with_its_fix() -> None:
    report = {
        "dependencies": [
            {"name": "ok", "version": "1.0", "vulns": []},
            {
                "name": "bad",
                "version": "2.0",
                "vulns": [{"id": "PYSEC-1", "fix_versions": ["2.1"]}],
            },
            {"name": "local", "skip_reason": "not on PyPI"},
        ]
    }

    assert audit.findings(report) == ["bad 2.0: PYSEC-1 (fix: 2.1)"]


def test_offline_is_a_labelled_skip_unless_required(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(audit, "online", lambda: False)
    monkeypatch.delenv(audit.REQUIRED_ENV, raising=False)

    assert audit.main() == 0
    assert "skipped: offline" in capsys.readouterr().out

    monkeypatch.setenv(audit.REQUIRED_ENV, "1")
    assert audit.main() == 1


def test_known_vulnerability_fails_the_audit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = {"dependencies": [{"name": "bad", "version": "2.0", "vulns": [{"id": "GHSA-x"}]}]}
    monkeypatch.setattr(audit, "online", lambda: True)
    monkeypatch.setattr(audit, "run_audit", lambda _workdir: (1, "", report))

    assert audit.main() == 1
    assert "bad 2.0: GHSA-x (fix: none)" in capsys.readouterr().err


def test_audit_without_report_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit, "online", lambda: True)
    monkeypatch.setattr(audit, "run_audit", lambda _workdir: (2, "boom", None))

    assert audit.main() == 1


def test_clean_audit_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    report = {"dependencies": [{"name": "ok", "version": "1.0", "vulns": []}]}
    monkeypatch.setattr(audit, "online", lambda: True)
    monkeypatch.setattr(audit, "run_audit", lambda _workdir: (0, "", report))

    assert audit.main() == 0
