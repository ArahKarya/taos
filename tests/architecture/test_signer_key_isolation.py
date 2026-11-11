"""Kunci wallet Solana hanya dimuat proses `taos signer` (FR-SEC-04, B43).

Tidak ada modul di luar `taos.signer` yang boleh mengimpor `taos.signer.key` (tempat
`load_signer_key`), dan modul signer yang dipakai proses agent (klien, protokol) juga tidak.
`taos.cli` hanya boleh memuat `taos.signer.app` secara lazy di dalam perintah `signer`.
"""

import ast
from pathlib import Path

import pytest

from tests.architecture.signer_imports import dynamic_import_findings, resolved_imports
from tests.architecture.test_layering import imported_modules

KEY_MODULE = "taos.signer.key"
KEY_FUNCTION = "load_signer_key"
# Modul signer yang boleh diimpor proses agent/OMS: tidak boleh menyentuh kunci, langsung atau
# lewat modul signer lain.
CLIENT_SIDE = ("client.py", "protocol.py", "paths.py", "__init__.py")


def _touches_key(source: str, module: str = "taos.signer.client") -> bool:
    # Detektor yang me-resolve impor relatif (review #133 LOW-3): `from .key import ...` di
    # modul sisi-klien juga tertangkap.
    modules = resolved_imports(source, module) | imported_modules(source)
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


@pytest.mark.parametrize(
    ("source", "module"),
    [
        ("from .key import WalletKey\n", "taos.signer.client"),
        ("from . import key\n", "taos.signer.protocol"),
        ("from .key import WalletKey\n", "taos.signer.__init__"),
        ("from ..signer.key import WalletKey\n", "taos.signer.paths"),
    ],
)
def test_client_side_check_sees_relative_key_imports(source: str, module: str) -> None:
    assert _touches_key(source, module)
    assert "taos.signer.key" in _signer_imports(source, module)


def _module_name(name: str) -> str:
    return f"taos.signer.{name.removesuffix('.py')}"


def _signer_imports(source: str, module: str) -> set[str]:
    return {
        ".".join(m.split(".")[:3])
        for m in resolved_imports(source, module)
        if m.startswith("taos.signer.")
    }


def test_submodule_import_of_key_is_detected() -> None:
    assert "taos.signer.key" in imported_modules("from taos.signer import key\n")


def test_nothing_outside_signer_loads_the_key(repo_root: Path) -> None:
    src = repo_root / "src" / "taos"
    offenders = [
        str(path.relative_to(src))
        for path in sorted(src.rglob("*.py"))
        if "signer" not in path.relative_to(src).parts[:1]
        and _touches_key(
            path.read_text(encoding="utf-8"),
            "taos." + ".".join(path.relative_to(src).with_suffix("").parts),
        )
    ]

    assert offenders == []


def test_client_side_signer_modules_do_not_load_the_key(repo_root: Path) -> None:
    signer = repo_root / "src" / "taos" / "signer"
    offenders = [
        name
        for name in CLIENT_SIDE
        if _touches_key((signer / name).read_text(encoding="utf-8"), _module_name(name))
    ]

    assert offenders == []


def test_client_side_modules_only_import_client_side_signer_modules(repo_root: Path) -> None:
    signer = repo_root / "src" / "taos" / "signer"
    allowed = {_module_name(name) for name in CLIENT_SIDE}
    for name in CLIENT_SIDE:
        source = (signer / name).read_text(encoding="utf-8")
        assert _signer_imports(source, _module_name(name)) <= allowed, name


def test_cli_imports_signer_app_lazily(repo_root: Path) -> None:
    tree = ast.parse((repo_root / "src" / "taos" / "cli.py").read_text(encoding="utf-8"))
    top_level = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert not any(m.startswith("taos.signer") for m in top_level)


# --- review #133 M5 -------------------------------------------------------------------------

SERVER_SIDE = ("taos.signer.key", "taos.signer.app", "taos.signer.service", "taos.signer.policy")


def test_detector_resolves_relative_imports() -> None:
    source = "from .key import load_signer_key\n"

    assert "taos.signer.key" in resolved_imports(source, "taos.signer.client")
    assert "taos.signer.key" in resolved_imports("from ..signer import key\n", "taos.oms.x")


def test_detector_flags_string_and_dynamic_imports() -> None:
    assert dynamic_import_findings('importlib.import_module("taos.signer.key")\n')
    assert dynamic_import_findings('__import__("taos.signer.app")\n')
    assert dynamic_import_findings('NAME = "taos.signer.service"\n')
    assert not dynamic_import_findings('NAME = "taos.signer.client"\n')


def test_no_dynamic_or_string_references_to_server_side_signer(repo_root: Path) -> None:
    src = repo_root / "src" / "taos"
    offenders = {
        str(path.relative_to(src)): found
        for path in sorted(src.rglob("*.py"))
        if path.relative_to(src).parts[0] != "signer"
        and (found := dynamic_import_findings(path.read_text(encoding="utf-8")))
    }

    assert offenders == {}


def test_only_client_side_signer_modules_imported_outside_signer(repo_root: Path) -> None:
    src = repo_root / "src" / "taos"
    allowed = {f"taos.signer.{n.removesuffix('.py')}" for n in CLIENT_SIDE} | {"taos.signer"}
    offenders: dict[str, set[str]] = {}
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src)
        if rel.parts[0] == "signer":
            continue
        module = "taos." + ".".join(rel.with_suffix("").parts)
        found = {
            ".".join(m.split(".")[:3])
            for m in resolved_imports(path.read_text(encoding="utf-8"), module)
            if m.startswith("taos.signer")
        } - allowed
        if rel.as_posix() == "cli.py":
            found -= {"taos.signer.app"}  # impor lazy di perintah `signer` (dicek terpisah)
        if found:
            offenders[rel.as_posix()] = found

    assert offenders == {}


def test_agent_entrypoints_do_not_load_the_key_module() -> None:
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    code = (
        "import sys, taos.cli, taos.run, taos.runtime, taos.live_runtime, taos.chat; "
        "print(sorted(m for m in sys.modules if m.startswith('taos.signer')))"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout

    loaded = eval(out)  # noqa: S307 - output repr list dari subprocess sendiri
    assert not set(loaded) & set(SERVER_SIDE)
