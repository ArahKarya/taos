"""U4a (B61): siapa yang boleh mencapai penulis config/`.env` (allowlist impor, seluruh src/).

Aturan #2 CLAUDE.md tetap untuk agent/tool/chat: penulis setelan hanya dirakit oleh `taos run`
(aksi web operator di daemon) dan `taos config-recover` (guard start). Modul lain yang mengimpor
penulis = gagal.
"""

import subprocess
import sys
from pathlib import Path

from tests.architecture.test_layering import imported_modules

WRITERS = (
    "taos.settings.files", "taos.settings.envfile", "taos.settings.guard", "taos.settings.store",
    "taos.webactions.settings", "taos.webactions.settings_ops",
    # U5 (B63) menulis `mode:` lewat penulis U4a yang sama.
    "taos.settings.configwrite", "taos.promotion.config_write",
)  # fmt: skip
ALLOWED = {
    "settings/envfile.py", "settings/guard.py", "settings/store.py",
    "webactions/settings.py", "webactions/settings_ops.py", "webactions/wiring.py",
    "run.py", "cli.py",
    # U5 (B63): promosi mode (CLI `profile promote --yes` + aksi web daemon) = penulis U4a.
    "settings/configwrite.py", "promotion/config_write.py", "promotion/actions.py", "promote.py",
}  # fmt: skip


def _importers(repo_root: Path) -> set[str]:
    package = repo_root / "src" / "taos"
    found: set[str] = set()
    for path in package.rglob("*.py"):
        modules = imported_modules(path.read_text(encoding="utf-8"))
        if any(m == w or m.startswith(f"{w}.") for m in modules for w in WRITERS):
            found.add(path.relative_to(package).as_posix())
    return found


def test_only_the_daemon_assembly_reaches_the_settings_writers(repo_root: Path) -> None:
    found = _importers(repo_root)

    assert found <= ALLOWED
    assert {"run.py", "cli.py", "webactions/wiring.py"} <= found


def test_no_tool_chat_or_rpc_code_names_a_settings_action(repo_root: Path) -> None:
    for folder in ("tools", "gateway", "agents", "core", "pipeline", "rpc", "memory", "skills"):
        for path in (repo_root / "src" / "taos" / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for needle in ("settings-apply", "secret-set", "secret-unset", "daemon-restart",
                           "strategy-activate", "promote-commit", '"promote"', "'promote'",
                           '"demote"', "'demote'"):  # fmt: skip
                assert needle not in text, path


def test_the_dashboard_process_never_loads_a_settings_writer() -> None:
    """Review L6: dashboard memuat checklist promosi (`taos.promote`) tanpa penulis config."""
    code = (
        "import sys, taos.dashboard.app, taos.dashboard.api_u5, taos.dashboard.api_settings;"
        "print(sorted(m for m in sys.modules if m in {"
        "'taos.promotion.config_write', 'taos.settings.configwrite', 'taos.settings.guard',"
        " 'taos.settings.envfile', 'taos.settings.files', 'taos.webactions.settings'}))"
    )
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,  # noqa: S603
                           check=True, timeout=120)  # fmt: skip
    assert found.stdout.strip() == "[]", found.stdout
