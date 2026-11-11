"""Gerbang coverage per paket (NFR-05): keseluruhan >= 80%, `taos.risk` dan `taos.oms` >= 95%.

`fail_under` di pyproject hanya menjaga angka total; angka itu bisa tetap hijau walaupun Risk
Engine atau stop guardian turun di bawah 95%. Skrip ini membaca data coverage yang ditulis
`pytest --cov` dan gagal (exit 1) dengan pesan per paket.

    uv run pytest --cov && uv run python scripts/check_coverage.py [--data-file .coverage]

Persentase dihitung seperti laporan coverage dengan `branch = true`:
(baris tereksekusi + cabang tereksekusi) / (baris + cabang).
"""

import argparse
import json
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

TOTAL = "TOTAL"
THRESHOLDS: Mapping[str, int] = {TOTAL: 80, "taos.risk": 95, "taos.oms": 95}


@dataclass(frozen=True)
class Tally:
    covered: int = 0
    measurable: int = 0

    def add(self, summary: Mapping[str, int]) -> "Tally":
        covered = summary["covered_lines"] + summary.get("covered_branches", 0)
        measurable = summary["num_statements"] + summary.get("num_branches", 0)
        return Tally(self.covered + covered, self.measurable + measurable)

    @property
    def percent(self) -> float:
        return 100.0 * self.covered / self.measurable if self.measurable else 0.0


def module_of(path: str) -> str | None:
    """`src/taos/risk/engine.py` -> `taos.risk.engine`; None untuk berkas di luar paket taos."""
    parts = PurePosixPath(path.replace("\\", "/")).with_suffix("").parts
    if "taos" not in parts:
        return None
    return ".".join(parts[parts.index("taos") :])


def tally(files: Mapping[str, Mapping[str, int]], packages: list[str]) -> dict[str, Tally]:
    """Jumlahkan ringkasan per berkas ke tiap paket (dan TOTAL)."""
    result = {name: Tally() for name in [TOTAL, *packages]}
    for path, summary in files.items():
        result[TOTAL] = result[TOTAL].add(summary)
        module = module_of(path)
        if module is None:
            continue
        for package in packages:
            if module == package or module.startswith(f"{package}."):
                result[package] = result[package].add(summary)
    return result


def failures(tallies: Mapping[str, Tally], thresholds: Mapping[str, int]) -> list[str]:
    """Pesan untuk tiap paket di bawah ambang; paket tanpa data juga gagal (fail-closed)."""
    found: list[str] = []
    for name, minimum in thresholds.items():
        current = tallies.get(name, Tally())
        if current.measurable == 0:
            found.append(f"{name}: no coverage data (package not measured)")
        elif current.percent < minimum:
            found.append(f"{name}: {current.percent:.2f}% < {minimum}% required")
    return found


def load_summaries(data_file: Path) -> dict[str, Mapping[str, int]]:
    import coverage  # noqa: PLC0415 - hanya dibutuhkan saat dijalankan sebagai gerbang

    cov = coverage.Coverage(data_file=str(data_file))
    cov.load()
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "coverage.json"
        cov.json_report(outfile=str(out))
        report = json.loads(out.read_text(encoding="utf-8"))
    return {path: info["summary"] for path, info in report["files"].items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-file", type=Path, default=Path(".coverage"))
    args = parser.parse_args(argv)
    data_file: Path = args.data_file
    if not data_file.exists():
        print(f"coverage gate: {data_file} not found; run pytest --cov first", file=sys.stderr)
        return 1
    tallies = tally(load_summaries(data_file), [p for p in THRESHOLDS if p != TOTAL])
    for name, minimum in THRESHOLDS.items():
        print(f"coverage {name:<10} {tallies[name].percent:6.2f}%  (min {minimum}%)")
    problems = failures(tallies, THRESHOLDS)
    for problem in problems:
        print(f"coverage gate FAILED: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
