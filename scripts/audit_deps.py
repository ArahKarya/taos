"""Audit kerentanan dependensi (FR-SEC-06) atas `uv.lock`, lewat pip-audit.

    uv run python scripts/audit_deps.py

- Online: gagal (exit 1) jika ada kerentanan yang diketahui, atau audit sendiri error.
- Offline (pypi.org tidak terjangkau) atau pip-audit tidak terpasang: dilaporkan sebagai
  `skipped: ...` dan exit 0, agar CI lokal di mesin tanpa jaringan (Pi) tetap bisa jalan.
  Set `TAOS_AUDIT_REQUIRED=1` (GitHub Actions) agar skip juga dianggap gagal.

Yang diaudit adalah hasil `uv export` dari lockfile (semua extra dan grup dev) dengan hash, jadi
pip-audit tidak memasang atau me-resolve apa pun: versi yang dicek = versi yang dikunci.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

INDEX_HOST = ("pypi.org", 443)  # sumber data kerentanan default pip-audit (PyPI JSON API)
CONNECT_TIMEOUT_S = 3
REQUIRED_ENV = "TAOS_AUDIT_REQUIRED"
# --require-hashes + --disable-pip: audit versi yang dikunci apa adanya, tanpa resolve/pasang.
AUDIT_FLAGS = ("--require-hashes", "--disable-pip", "--progress-spinner", "off", "-f", "json", "-o")


def online(address: tuple[str, int] = INDEX_HOST) -> bool:
    try:
        with socket.create_connection(address, timeout=CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


def findings(report: Mapping[str, object]) -> list[str]:
    """Satu baris per kerentanan: `paket versi: ID (fix: versi)`."""
    lines: list[str] = []
    for dep in cast("Sequence[Mapping[str, object]]", report.get("dependencies", [])):
        for vuln in cast("Sequence[Mapping[str, object]]", dep.get("vulns", [])):
            fixes = ", ".join(cast("Sequence[str]", vuln.get("fix_versions", []))) or "none"
            lines.append(f"{dep.get('name')} {dep.get('version')}: {vuln.get('id')} (fix: {fixes})")
    return lines


def skip(reason: str) -> int:
    print(f"dependency audit skipped: {reason}")
    if os.environ.get(REQUIRED_ENV) == "1":
        print(f"dependency audit FAILED: {REQUIRED_ENV}=1 forbids skipping", file=sys.stderr)
        return 1
    return 0


def run_audit(workdir: Path) -> tuple[int, str, Mapping[str, object] | None]:
    requirements = workdir / "requirements.txt"
    report = workdir / "audit.json"
    export = ["uv", "export", "--frozen", "--all-extras", "--no-emit-project"]
    subprocess.run(  # noqa: S603 - argumen tetap, tanpa shell
        [*export, "--format", "requirements-txt", "-o", str(requirements)],
        check=True,
        capture_output=True,
    )
    audit = subprocess.run(  # noqa: S603 - argumen tetap, tanpa shell
        [sys.executable, "-m", "pip_audit", "-r", str(requirements), *AUDIT_FLAGS, str(report)],
        check=False,
        capture_output=True,
        text=True,
    )
    parsed = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
    return audit.returncode, audit.stderr, parsed


def main() -> int:
    if shutil.which("uv") is None:
        return skip("uv not found")
    try:
        import pip_audit  # noqa: F401, PLC0415 # pyright: ignore[reportUnusedImport]
    except ImportError:
        return skip("pip-audit not installed (uv sync --group dev)")
    if not online():
        return skip("offline (pypi.org unreachable)")
    with tempfile.TemporaryDirectory() as tmp:
        code, stderr, report = run_audit(Path(tmp))
    if report is None:
        print(f"dependency audit FAILED: pip-audit produced no report\n{stderr}", file=sys.stderr)
        return 1
    problems = findings(report)
    for line in problems:
        print(f"vulnerable: {line}", file=sys.stderr)
    if problems or code != 0:
        detail = "" if problems else f" (pip-audit exit {code})\n{stderr}"
        print(
            f"dependency audit FAILED: {len(problems)} known vulnerability(ies){detail}",
            file=sys.stderr,
        )
        return 1
    count = len(cast("Sequence[object]", report.get("dependencies", [])))
    print(f"dependency audit: {count} locked packages, no known vulnerabilities")
    return 0


if __name__ == "__main__":
    sys.exit(main())
