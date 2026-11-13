"""Test suite penuh di Linux: venv dev terpisah di /home/admin/taos-test, BUKAN /opt/taos."""

import re
import shlex
import shutil
from pathlib import Path

from rh_common import RESULTS, guarded, sh

WORK = Path("/home/admin/taos-test")
# Folder sementara pytest di DISK, bukan /tmp: /tmp container adalah tmpfs 2 GB (= RAM). Suite
# penuh menulis ±1,8 GB TAOS_HOME per test di sana; bersama Chromium (test kanal browser, B65)
# di VM 4 GB itu memicu ENOSPC (INTERNALERROR pytest) dan OOM. Path pendek untuk socket Unix.
BASETEMP = Path("/home/admin/pt")
PYTEST = f"uv run --frozen pytest -p no:cacheprovider --basetemp={BASETEMP}"
LOG = RESULTS.parent / "pytest.log"
UV_ENV = {
    "UV_OFFLINE": "1",
    "UV_CACHE_DIR": "/var/cache/uv",
    "UV_PYTHON_DOWNLOADS": "never",
    "UV_PYTHON": "/usr/bin/python3",
}  # .python-version (3.12) ≠ Python Pi (3.13)
# Alasan skip test yang hanya berjalan di Linux (netif ioctl, prctl, rlimit+DuckDB); di sini tidak
# boleh ada yang dilewati dengan alasan ini.
LINUX_ONLY = re.compile(r"hanya Linux|hanya di Linux|perilaku Linux")


def _prepare(archive: Path) -> None:
    shutil.rmtree(WORK, ignore_errors=True)
    shutil.rmtree(BASETEMP, ignore_errors=True)
    sh(["install", "-d", "-o", "admin", "-g", "admin", str(WORK)])
    sh(["install", "-d", "-o", "admin", "-g", "admin", str(BASETEMP)])
    sh(["tar", "-xf", str(archive), "-C", str(WORK)])  # arsip di /root: dibaca root
    sh(["chown", "-R", "admin:admin", str(WORK)])
    done = sh(
        ["bash", "-c", f"cd {WORK} && uv sync --frozen -q --python /usr/bin/python3"],
        user="admin",
        env=UV_ENV,
        timeout=600,
    )
    if done.returncode != 0:
        raise RuntimeError(f"uv sync (dev) failed: {done.stderr.strip()[-300:]}")


def _suite(archive: Path) -> tuple[bool, str]:
    _prepare(archive)
    cmd = f"cd {WORK} && {PYTEST} -q -n auto"
    done = sh(["bash", "-c", cmd], user="admin", env=UV_ENV, timeout=3600)
    output = done.stdout + done.stderr
    LOG.write_text(output)
    lines = [ln for ln in output.splitlines() if ln.strip()]
    summary = next((ln for ln in reversed(lines) if re.search(r"\d+ (passed|failed)", ln)), "?")
    linux_skips = [ln for ln in lines if ln.startswith("SKIPPED") and LINUX_ONLY.search(ln)]
    failed = [ln for ln in lines if ln.startswith(("FAILED", "ERROR"))]
    detail = summary.strip("= ")
    if linux_skips:
        detail += f"; Linux-only tests still skipped: {linux_skips[:3]}"
    if failed:
        detail += f"; {failed[:8]}"
    ok = done.returncode == 0
    if not ok and failed and len(failed) <= 3:
        # Test timing yang flaky di bawah beban -n auto: ulang SEKALI secara serial dan laporkan
        # terus terang. Kegagalan yang berulang tetap FAIL.
        nodes = " ".join(shlex.quote(ln.split()[1]) for ln in failed)
        again = sh(
            ["bash", "-c", f"cd {WORK} && {PYTEST} -q {nodes}"],
            user="admin",
            env=UV_ENV,
            timeout=600,
        )
        last = (again.stdout.strip().splitlines() or ["?"])[-1]
        ok = again.returncode == 0
        detail += f"; serial re-run of those: {last.strip('= ')} ({'FLAKY' if ok else 'REAL'})"
    return ok and not linux_skips, detail + f" (log: {LOG})"


def _linux_only_ran() -> tuple[bool, str]:
    """Test yang di macOS dilewati benar-benar berjalan (dan lulus) di sini."""
    names = (
        "tests/unit/dashboard/test_netif.py",
        "tests/unit/webactions/test_schema.py",
        "tests/integration/signer/test_process_hardening.py",
        "tests/integration/dashboard/test_privsep_sqlite.py",
    )
    cmd = f"cd {WORK} && {PYTEST} -q -rA " + " ".join(names)
    done = sh(["bash", "-c", cmd], user="admin", env=UV_ENV, timeout=600)
    lines = done.stdout.splitlines()
    skipped = [ln for ln in lines if ln.startswith("SKIPPED") and LINUX_ONLY.search(ln)]
    passed = sum(1 for ln in lines if ln.startswith("PASSED"))
    summary = next((ln for ln in reversed(lines) if "passed" in ln), "?").strip("= ")
    return (
        done.returncode == 0 and not skipped,
        f"{summary}; PASSED lines {passed}; skipped {skipped[:3]}",
    )


def run(archive: Path) -> None:
    guarded("suite: full test suite on Linux (uv run pytest -q -n auto)", lambda: _suite(archive))
    guarded(
        "suite: Linux-only tests run (netif, prctl/peercred signer, rlimit+DuckDB, privsep SQLite)",
        _linux_only_ran,
    )
