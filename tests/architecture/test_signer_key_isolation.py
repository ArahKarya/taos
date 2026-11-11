"""Kunci wallet Solana hanya dimuat proses `taos signer` (FR-SEC-04, B43).

Tidak ada modul di luar `taos.signer` yang boleh mengimpor `taos.signer.key` (tempat
`load_signer_key`), dan modul signer yang dipakai proses agent (klien, protokol) juga tidak.
`taos.cli` hanya boleh memuat `taos.signer.app` secara lazy di dalam perintah `signer`.
"""

import ast
from pathlib import Path

from tests.architecture.test_layering import imported_modules

KEY_MODULE = "taos.signer.key"
KEY_FUNCTION = "load_signer_key"
# Modul signer yang boleh diimpor proses agent/OMS: tidak boleh menyentuh kunci, langsung atau
# lewat modul signer lain.
CLIENT_SIDE = ("client.py", "protocol.py", "paths.py", "__init__.py")


def _touches_key(source: str) -> bool:
    modules = imported_modules(source)
    if any(m == KEY_MODULE or m.startswith(f"{KEY_MODULE}.") for m in modules):
        return True
    return any(m.endswith(f".{KEY_FUNCTION}") for m in modules) or KEY_FUNCTION in {
        node.id for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Name)
    }


def test_detector_sees_key_imports() -> None:
    assert _touches_key("from taos.signer.key import load_signer_key\n")
    assert _touches_key("import taos.signer.key\n")
    assert _touches_key("from taos.signer import key\n")
    assert not _touches_key("from taos.signer.client import SignerClient\n")


def test_submodule_import_of_key_is_detected() -> None:
    assert "taos.signer.key" in imported_modules("from taos.signer import key\n")


def test_nothing_outside_signer_loads_the_key(repo_root: Path) -> None:
    src = repo_root / "src" / "taos"
    offenders = [
        str(path.relative_to(src))
        for path in sorted(src.rglob("*.py"))
        if "signer" not in path.relative_to(src).parts[:1]
        and _touches_key(path.read_text(encoding="utf-8"))
    ]

    assert offenders == []


def test_client_side_signer_modules_do_not_load_the_key(repo_root: Path) -> None:
    signer = repo_root / "src" / "taos" / "signer"
    offenders = [
        name for name in CLIENT_SIDE if _touches_key((signer / name).read_text(encoding="utf-8"))
    ]

    assert offenders == []


def test_client_side_modules_only_import_client_side_signer_modules(repo_root: Path) -> None:
    signer = repo_root / "src" / "taos" / "signer"
    allowed = {f"taos.signer.{name.removesuffix('.py')}" for name in CLIENT_SIDE}
    for name in CLIENT_SIDE:
        modules = imported_modules((signer / name).read_text(encoding="utf-8"))
        signer_imports = {
            ".".join(m.split(".")[:3]) for m in modules if m.startswith("taos.signer.")
        }
        assert signer_imports <= allowed, name


def test_cli_imports_signer_app_lazily(repo_root: Path) -> None:
    tree = ast.parse((repo_root / "src" / "taos" / "cli.py").read_text(encoding="utf-8"))
    top_level = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert not any(m.startswith("taos.signer") for m in top_level)
