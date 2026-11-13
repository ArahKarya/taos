"""Satu sesi kanal browser (B65) di dalam sandbox `taos-run@`, dijalankan oleh checks_browser.py.

    systemd-run ... /opt/taos/.venv/bin/python browser_session.py <url> <alamat> <port>

Izin test (khusus gladi, tidak bisa diatur lewat config): SATU titik akhir non-publik
(alamat, port) server halaman palsu. Mencetak satu baris JSON hasil pengukuran ke stdout.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

from taos.research.browser.hosts import AddressGuard, HostAllowlist, UrlPolicy
from taos.research.browser.launch import find_chromium
from taos.research.browser.runner import Limits, chromium_factory
from taos.research.browser.session import run_steps
from taos.research.browser.steps import parse_steps


def _group(pgid: int) -> list[int]:
    pids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        fields = stat.rsplit(")", 1)[1].split()
        if int(fields[2]) == pgid:  # field 5 (pgrp) setelah nama proses
            pids.append(int(entry.name))
    return pids


def _kb(pid: int, path: str, key: str) -> int:
    try:
        for line in Path(f"/proc/{pid}/{path}").read_text().splitlines():
            if line.startswith(key):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def _listening_inodes() -> dict[str, int]:
    found: dict[str, int] = {}
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(table).read_text().splitlines()[1:]:
            cols = line.split()
            if cols[3] == "0A":  # LISTEN
                found[cols[9]] = int(cols[1].rsplit(":", 1)[1], 16)
    return found


def _tcp_listeners(pids: list[int]) -> list[int]:
    inodes = _listening_inodes()
    ports = []
    for pid in pids:
        try:
            fds = list(Path(f"/proc/{pid}/fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                ports.append(inodes[target[8:-1]])
    return sorted(set(ports))


class Sampler(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.pgid = 0
        self.peak_pss = self.peak_rss = self.peak_procs = 0
        self.listeners: set[int] = set()
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            if self.pgid:
                pids = _group(self.pgid)
                self.peak_procs = max(self.peak_procs, len(pids))
                pss = sum(_kb(p, "smaps_rollup", "Pss:") for p in pids)
                rss = sum(_kb(p, "status", "VmRSS:") for p in pids)
                self.peak_pss, self.peak_rss = max(self.peak_pss, pss), max(self.peak_rss, rss)
                self.listeners.update(_tcp_listeners(pids))
            time.sleep(0.1)


def main() -> int:
    url, address, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
    guard = AddressGuard(allowed_endpoints=frozenset({(address, port)}))
    policy = UrlPolicy(HostAllowlist(frozenset({address}), frozenset()), guard)
    sampler = Sampler()
    started: dict[str, object] = {}

    def on_start(process: object, proxy: object) -> None:
        sampler.pgid = process.pid  # type: ignore[attr-defined]
        started["profile"] = str(process.profile_dir)  # type: ignore[attr-defined]
        started["proxy"] = proxy

    result: dict[str, object] = {"chromium": find_chromium(None)}
    sampler.start()
    begin = time.monotonic()
    try:
        factory = chromium_factory(None, on_start=on_start)
        with factory(policy, Limits(30.0, 120.0)) as driver:
            items = run_steps(parse_steps([{"action": "open", "url": url}]), driver, policy,
                              text_limit=20_000)  # fmt: skip
        result["text"] = items[0].text
        result["title"] = items[0].title
    except Exception as exc:  # dilaporkan sebagai hasil cek
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["seconds"] = round(time.monotonic() - begin, 2)
    time.sleep(0.3)
    sampler.stop.set()
    sampler.join(2)
    proxy = started.get("proxy")
    result.update(
        pgid=sampler.pgid,
        group_left=_group(sampler.pgid) if sampler.pgid else None,
        profile_left=Path(str(started.get("profile", "/nonexistent"))).exists(),
        tcp_listeners=sorted(sampler.listeners),
        peak_procs=sampler.peak_procs,
        peak_pss_mb=round(sampler.peak_pss / 1024, 1),
        peak_rss_mb=round(sampler.peak_rss / 1024, 1),
        proxy_connected=getattr(proxy, "connected", None),
        proxy_refused=getattr(proxy, "refused", None),
        uid=os.getuid(),
    )
    print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
