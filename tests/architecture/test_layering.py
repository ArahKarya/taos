"""Aturan lapisan impor.

- `risk/` tidak boleh mengimpor `llm/` (CLAUDE.md aturan 6), `core/`, `tools/`, atau `skills/`
  (docs/specs/F2-trading-paper.md).
- `core/` dan `tools/` hanya memakai `taos.llm.types`, tidak pernah transport konkret
  (docs/specs/F1-agent-core.md).
- `backtest/` tidak menyentuh LLM; `eval/` murni (tanpa OMS, venue, atau LLM).
"""

import ast
from pathlib import Path

import pytest

# Review U4/U5 L6: penulis milik operator selain `taos.settings` (lihat aturan di bawah).
OPERATOR_WRITERS = (
    "taos.settings", "taos.webactions.settings", "taos.webactions.settings_ops",
    "taos.promote", "taos.promotion", "taos.webactions.strategy_edit",
    "taos.webactions.strategy_versions", "taos.skills.strategy_file",
    "taos.skills.activation",  # `record_review`: pin sha256 review (`skill_reviews`)
)  # fmt: skip
# (paket yang diperiksa, prefiks impor terlarang)
RULES = (
    ("taos.risk", "taos.llm"),
    ("taos.risk", "taos.core"),
    ("taos.risk", "taos.tools"),
    ("taos.risk", "taos.skills"),
    ("taos.core", "taos.llm.transports"),
    ("taos.tools", "taos.llm.transports"),
    # Satu jalur ke pasar (CLAUDE.md aturan 2): hanya oms/ yang berbicara dengan venue.
    ("taos.tools", "taos.venues"),
    ("taos.core", "taos.venues"),
    ("taos.skills", "taos.venues"),
    ("taos.risk", "taos.oms"),
    # Backtest hanya menjalankan bagian script (FR-SKL-06); metrik adalah fungsi murni.
    ("taos.backtest", "taos.llm"),
    ("taos.eval", "taos.llm"),
    ("taos.eval", "taos.oms"),
    ("taos.eval", "taos.venues"),
    # Riset hanya baca (#24, docs/06 R18): tidak menyentuh pasar, risk, LLM, atau tool trading.
    ("taos.research", "taos.oms"),
    ("taos.research", "taos.venues"),
    ("taos.research", "taos.risk"),
    ("taos.research", "taos.llm"),
    ("taos.research", "taos.tools"),
    # Signer (F7-2, FR-SEC-04) berdiri sendiri: tidak memuat agent, LLM, OMS, venue, atau risk,
    # sehingga proses `taos signer` tidak pernah menjalankan kode jalur agent.
    ("taos.signer", "taos.llm"),
    ("taos.signer", "taos.core"),
    ("taos.signer", "taos.tools"),
    ("taos.signer", "taos.agents"),
    ("taos.signer", "taos.oms"),
    ("taos.signer", "taos.venues"),
    ("taos.signer", "taos.risk"),
    ("taos.signer", "taos.gateway"),
    ("taos.signer", "taos.runtime"),
    # Dashboard hanya-baca (#135, B46): tidak menyentuh pasar, LLM, tool, atau RPC daemon.
    # `taos journal` (FR-JRN-04) hanya membaca journal: tanpa pasar, LLM, tool, RPC, atau OMS.
    ("taos.browse", "taos.venues"),
    ("taos.browse", "taos.llm"),
    ("taos.browse", "taos.tools"),
    ("taos.browse", "taos.rpc"),
    ("taos.browse", "taos.oms"),
    ("taos.browse", "taos.risk"),
    ("taos.dashboard", "taos.venues"),
    ("taos.dashboard", "taos.llm"),
    ("taos.dashboard", "taos.tools"),
    ("taos.dashboard", "taos.rpc"),
    ("taos.dashboard", "taos.oms.oms"),
    ("taos.dashboard", "taos.operator"),
    # Review #138 M3: dashboard tidak pernah memuat .env (kunci API), hanya dashboard.token.
    ("taos.dashboard", "taos.config.secrets"),
    # U3 (B60): dashboard hanya memakai skema aksi (validasi murni); eksekusi ada di daemon.
    ("taos.dashboard", "taos.webactions"),
    ("taos.webactions", "taos.dashboard"),
    # Papan pipeline (F8, B49): hanya analisis/usulan; tidak ada jalur ke venue, risk, atau
    # tool trade/akun/memori/delegasi.
    ("taos.pipeline", "taos.venues"),
    ("taos.pipeline", "taos.risk"),
    ("taos.pipeline", "taos.oms.oms"),
    ("taos.pipeline", "taos.tools.builtin.trade"),
    ("taos.pipeline", "taos.tools.builtin.trading"),
    ("taos.pipeline", "taos.tools.builtin.account"),
    ("taos.pipeline", "taos.tools.builtin.memory_tools"),
    ("taos.pipeline", "taos.tools.builtin.delegate_tools"),
    ("taos.pipeline", "taos.tools.builtin.journal_tools"),
    # U4a (B61): hanya operator lewat `ui.action` daemon yang mengubah config/kunci. Agent, tool,
    # chat (Telegram/web), papan, memori, dan LLM tidak punya jalur ke penulis setelan.
    *(
        (package, writer)
        for package in (
            "taos.tools",
            "taos.core",
            "taos.agents",
            "taos.gateway",
            "taos.skills",
            "taos.pipeline",
            "taos.memory",
            "taos.llm",
            "taos.prompt",
            "taos.context",
            "taos.research",
        )
        for writer in ("taos.settings", "taos.webactions.settings", "taos.webactions.settings_ops")
    ),
    # Review U4/U5 L6: promosi mode (U5), editor/riwayat strategi + pin review (U4b) juga penulis
    # milik operator. Agent, tool, LLM, chat, papan, memori, riset, webhook tidak menjangkaunya.
    *(
        (package, writer)
        for package in (
            "taos.tools",
            "taos.agents",
            "taos.llm",
            "taos.core",
            "taos.gateway",
            "taos.pipeline",
            "taos.memory",
            "taos.context",
            "taos.research",
            "taos.prompt",
            "taos.webhook",
        )
        for writer in OPERATOR_WRITERS
    ),
    # Dashboard hanya membaca model setelan; penulis (berkas, .env, guard, tabel) milik daemon.
    ("taos.dashboard", "taos.settings.files"),
    ("taos.dashboard", "taos.settings.envfile"),
    ("taos.dashboard", "taos.settings.guard"),
    ("taos.dashboard", "taos.settings.store"),
    ("taos.dashboard", "taos.settings.patch"),
    # Data Hub: agent/LLM/risk/OMS tidak menyentuh penyimpanan atau penyinkron riwayat; dashboard
    # hanya modul baca (coverage/store/names/rows/errors), tidak modul penulis/jaringan.
    *(
        (package, "taos.datahub")
        for package in (
            "taos.tools",
            "taos.agents",
            "taos.llm",
            "taos.core",
            "taos.prompt",
            "taos.context",
            "taos.pipeline",
            "taos.memory",
            "taos.risk",
            "taos.oms",
            "taos.research",
            "taos.webhook",
            "taos.signer",
        )
    ),
    *(
        ("taos.dashboard", f"taos.datahub.{writer}")
        for writer in (
            "sync",
            "fetch",
            "runner",
            "job",
            "lock",
            "perms",
            "archive",
            "restfill",
            "export",
            "cli",
            "history",
        )
    ),
)


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


# U1 (B58): satu-satunya pintu dashboard ke daemon adalah `dashboard/daemon.py`, dan hanya ke klien
# RPC + path socket. `rpc.handlers` (kill/panic) dan modul rpc lain tetap terlarang di mana pun.
EXCEPTIONS = {
    ("taos.dashboard", "taos.rpc"): {
        ("daemon.py", "taos.rpc.client"),
        ("daemon.py", "taos.rpc.server"),
    },
    ("taos.dashboard", "taos.webactions"): {
        ("actions.py", "taos.webactions.schema"),
        ("api_u3.py", "taos.webactions.schema"),
        ("app.py", "taos.webactions.schema"),
    },
}


def violations(package_dir: Path, forbidden: str, package: str = "") -> list[str]:
    allowed = EXCEPTIONS.get((package, forbidden), set[tuple[str, str]]())
    found: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        for module in imported_modules(path.read_text(encoding="utf-8")):
            if any(path.name == f and (module == m or module.startswith(f"{m}."))
                   for f, m in allowed):  # fmt: skip
                continue
            if module == forbidden or module.startswith(f"{forbidden}."):
                found.append(f"{path.name}: {module}")
    return found


def test_detector_finds_forbidden_imports() -> None:
    source = "from taos.llm.transports.anthropic_messages import X\nimport taos.llm\n"

    assert "taos.llm.transports.anthropic_messages" in imported_modules(source)
    assert "taos.llm" in imported_modules(source)


@pytest.mark.parametrize(("package", "forbidden"), RULES)
def test_layering(package: str, forbidden: str, repo_root: Path) -> None:
    package_dir = repo_root / "src" / Path(*package.split("."))
    if not package_dir.exists():
        pytest.skip(f"{package} belum dibuat")

    assert violations(package_dir, forbidden, package) == []


def test_dashboard_daemon_reader_only_allows_read_methods() -> None:
    from taos.dashboard.daemon import READ_METHODS, DaemonReader  # noqa: PLC0415
    from taos.rpc.handlers import METHODS  # noqa: PLC0415

    assert frozenset({"market", "candles", "activity", "regime"}) == READ_METHODS
    assert set(METHODS) >= READ_METHODS
    calls: list[str] = []
    reader = DaemonReader(caller=lambda *a, **k: calls.append(str(a[1])) or {})
    from taos.config.profile import ProfilePaths  # noqa: PLC0415

    paths = ProfilePaths(name="x", root=Path("/nonexistent"))
    for method in ("kill", "panic", "resume", "reconcile", "status"):
        with pytest.raises(ValueError, match="not a dashboard read method"):
            reader.read(paths, method)
    assert calls == []
