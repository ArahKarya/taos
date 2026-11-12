"""Dashboard hanya-baca (#135, B46): tidak ada jalur kode yang membuka journal untuk menulis."""

import ast
import re
from pathlib import Path

# Pembuka DB yang bisa menulis (migrasi, transaksi) dan pemanggilan penulis journal.
FORBIDDEN_NAMES = frozenset({
    "open_database", "connect", "transaction", "migrate", "apply_migrations", "executescript",
    "record_signal", "record_pnl", "activate", "deactivate", "set_external_balances",
})  # fmt: skip


def _called_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
    return names


def test_detector_sees_attribute_calls() -> None:
    assert "open_database" in _called_names("db.open_database(p, 'trades')")


def test_dashboard_only_opens_readonly_connections(repo_root: Path) -> None:
    package = repo_root / "src" / "taos" / "dashboard"
    found: list[str] = []
    for path in sorted(package.rglob("*.py")):
        calls = _called_names(path.read_text(encoding="utf-8")) & FORBIDDEN_NAMES
        # readonly.py adalah satu-satunya pembuka: sqlite3.connect dengan URI mode=ro.
        allowed = {"connect"} if path.name == "readonly.py" else set[str]()
        found.extend(f"{path.name}: {name}" for name in sorted(calls - allowed))

    assert found == []


def test_readonly_module_uses_mode_ro(repo_root: Path) -> None:
    source = (repo_root / "src" / "taos" / "dashboard" / "readonly.py").read_text("utf-8")

    assert "?mode=ro" in source
    assert "query_only" in source


def _qualified_calls(source: str) -> set[str]:
    """`owner.attr` untuk panggilan atribut, nama polos untuk yang lain."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                owner = func.value.id if isinstance(func.value, ast.Name) else "?"
                names.add(f"{owner}.{func.attr}")
            elif isinstance(func, ast.Name):
                names.add(func.id)
    return names


def test_journal_browse_only_opens_readonly_connections(repo_root: Path) -> None:
    """`taos journal search|export` (FR-JRN-04) memakai pembuka hanya-baca yang sama dengan
    dashboard; satu-satunya `connect` adalah DuckDB di memori untuk menulis Parquet."""
    package = repo_root / "src" / "taos" / "browse"
    found: list[str] = []
    for path in sorted(package.rglob("*.py")):
        for call in sorted(_qualified_calls(path.read_text(encoding="utf-8"))):
            name = call.rsplit(".", 1)[-1]
            if name in FORBIDDEN_NAMES and call != "duckdb.connect":
                found.append(f"{path.name}: {call}")

    assert found == []
    assert "open_readonly" in (package / "query.py").read_text(encoding="utf-8")


# U2 (B59): log dibaca dari berkas profil. Tidak ada jalur dashboard yang membuka berkas untuk
# menulis atau mengubah sistem berkas (membuat, mengganti nama, menghapus, mengubah izin).
WRITE_MARKERS = re.compile(
    r"O_WRONLY|O_RDWR|O_CREAT|O_TRUNC|O_APPEND|write_text|write_bytes|os\.replace|os\.rename"
    r"|\.unlink\(|\.chmod\(|\.mkdir\(|\.touch\(|open\([^)]*['\"][wax+]"
)


def test_dashboard_never_writes_files(repo_root: Path) -> None:
    package = repo_root / "src" / "taos" / "dashboard"
    found = [
        f"{path.name}: {match.group(0)}"
        for path in sorted(package.rglob("*.py"))
        for match in WRITE_MARKERS.finditer(path.read_text(encoding="utf-8"))
    ]

    assert found == []


def test_write_detector_sees_write_modes() -> None:
    assert WRITE_MARKERS.search("os.open(p, os.O_RDWR)")
    assert WRITE_MARKERS.search("path.open('a')")
    assert not WRITE_MARKERS.search("os.open(p, os.O_RDONLY | os.O_NOFOLLOW)")


def test_log_reader_opens_read_only(repo_root: Path) -> None:
    source = (repo_root / "src" / "taos" / "dashboard" / "logfile.py").read_text("utf-8")

    assert "os.O_RDONLY | os.O_NOFOLLOW" in source
    assert "os.pread" in source
