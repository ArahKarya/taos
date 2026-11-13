#!/usr/bin/python3
"""Semua cek gladi bersih, berurutan (root, di dalam container, setelah setup.sh).

    checks.py <taos.tar> [--stable-seconds N]

Hasil: satu baris PASS/FAIL per cek di stdout dan /var/log/taos-rehearsal/results.jsonl.
Exit 0 hanya bila semua PASS.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import checks_browser
import checks_http
import checks_privsep
import checks_services
import checks_suite
import checks_u45
from rh_common import RESULTS, guarded, sh

UNITS = ("taos-run@binance-testnet", "taos-run@hl-perps-paper", "taos-dashboard@binance-testnet")


def _no_tracebacks_since_boot() -> tuple[bool, str]:
    counts = {}
    for unit in UNITS:
        log = sh(["journalctl", "-b", "-u", unit, "-o", "cat", "--no-pager"]).stdout
        counts[unit] = log.count("Traceback")
    files = checks_services._file_tracebacks()
    return not any(counts.values()) and not files, f"journal {counts}; logs/*.log {files or 0}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--stable-seconds", type=int, default=120)
    parser.add_argument("--skip-suite", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    phases = [
        ("privsep", checks_privsep.run),
        ("http", checks_http.run),
        ("u4-u5", checks_u45.run),
        ("files", checks_services.files),
        ("browser", checks_browser.run),
        ("suite", lambda: None if args.skip_suite else checks_suite.run(args.archive)),
        ("stability", lambda: checks_services.stability(args.stable_seconds)),
        ("restart", checks_services.restarts),
        (
            "http-after-restart",
            lambda: guarded("http: session ok after restarts", checks_http._session),
        ),
        (
            "journal",
            lambda: guarded(
                "services: zero tracebacks in all TAOS units since boot", _no_tracebacks_since_boot
            ),
        ),
    ]
    for name, phase in phases:
        print(f"== phase {name} ({time.monotonic() - started:.0f} s)", flush=True)
        phase()
    rows = [json.loads(line) for line in RESULTS.read_text().splitlines() if line.strip()]
    failed = [r["name"] for r in rows if not r["ok"]]
    print(
        f"== checks done in {time.monotonic() - started:.0f} s:"
        f" {len(rows) - len(failed)} PASS, {len(failed)} FAIL",
        flush=True,
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
