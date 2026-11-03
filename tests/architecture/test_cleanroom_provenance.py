"""Kode TAOS tidak boleh memuat nama atau path proyek rujukan yang dikarantina.

Sumber daftar: `docs/03-catatan-provenance.md` (dua proyek rujukan). Pola dirakit dari potongan
string agar file ini sendiri tidak cocok dengan pola yang dicarinya.
"""

import re
from pathlib import Path

import pytest

_FRAGMENTS: tuple[tuple[str, ...], ...] = (
    ("her", "mes"),  # nama proyek rujukan (juga menangkap varian -agent / _agent)
    ("nous", "research"),  # organisasi pemiliknya
    ("nous", r"[\s_-]+", "research"),
    ("up", "stream", r"[/\\]"),  # folder salinan lokal di luar repo
    ("0aab", "6dcf"),  # commit rujukan
    # Sumber kedua (toolset research), lihat bagian "Sumber kedua" di provenance.
    ("agent", "[-_]?", "reach"),
    ("pannian", "tong"),
    ("7a38", "047a"),
)
FORBIDDEN = re.compile("|".join("".join(parts) for parts in _FRAGMENTS), re.IGNORECASE)
SCANNED_DIRS = ("src", "tests")
SKIPPED_SUFFIXES = {".pyc", ".db", ".db-wal", ".db-shm"}


def find_forbidden(text: str) -> list[str]:
    return sorted({match.group(0).lower() for match in FORBIDDEN.finditer(text)})


def _scanned_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for directory in SCANNED_DIRS:
        for path in (root / directory).rglob("*"):
            if (
                path.is_file()
                and path.suffix not in SKIPPED_SUFFIXES
                and "__pycache__" not in path.parts
            ):
                files.append(path)
    return files


def test_detector_catches_quarantined_names() -> None:
    sample = (
        "from " + "her" + "mes_agent import x  # see " + "Nous" + "Research/" + "up" + "stream/"
    )

    assert find_forbidden(sample) == sorted({"her" + "mes", "nous" + "research", "up" + "stream/"})


@pytest.mark.parametrize("text", ["thermostat", "upstreaming data", "nervous research"])
def test_detector_ignores_lookalikes(text: str) -> None:
    assert find_forbidden(text) == []


def test_source_and_tests_contain_no_quarantined_names(repo_root: Path) -> None:
    offenders: dict[str, list[str]] = {}
    for path in _scanned_files(repo_root):
        hits = find_forbidden(path.read_text(encoding="utf-8", errors="replace"))
        hits.extend(find_forbidden(str(path.relative_to(repo_root))))
        if hits:
            offenders[str(path.relative_to(repo_root))] = sorted(set(hits))

    assert offenders == {}, f"quarantined reference found: {offenders}"


def test_scan_covers_source_and_tests(repo_root: Path) -> None:
    scanned = {path.relative_to(repo_root).parts[0] for path in _scanned_files(repo_root)}

    assert scanned == set(SCANNED_DIRS)


@pytest.mark.parametrize("parts", [("agent", "-reach"), ("agent", "_reach"), ("Agent", "Reach")])
def test_detector_catches_second_source(parts: tuple[str, str]) -> None:
    assert find_forbidden("import " + "".join(parts)) != []
