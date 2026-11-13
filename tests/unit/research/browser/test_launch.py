"""B65 §0.5/§2: peluncuran Chromium ramah Pi (pipe, profil sementara, grup proses, lock).

Memakai 'chromium' palsu (skrip shell) sehingga tidak butuh browser sungguhan.
"""

import os
import stat
import time
from pathlib import Path

import pytest

from taos.research.browser.launch import (
    BrowserProcess,
    browser_slot,
    chromium_args,
    find_chromium,
)
from taos.research.errors import ResearchError


def _script(tmp_path: Path, body: str) -> str:
    path = tmp_path / "fake-chromium"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def _gone(pid: int, wait_s: float = 3.0) -> bool:
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        if _zombie(pid):
            return True
        time.sleep(0.05)
    return False


def _zombie(pid: int) -> bool:
    import subprocess  # noqa: PLC0415 - hanya untuk diagnosis test

    out = subprocess.run(  # noqa: S603
        ["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return out.stdout.strip().startswith("Z")


def test_find_chromium_prefers_the_configured_executable(tmp_path: Path) -> None:
    binary = _script(tmp_path, "exit 0\n")

    assert find_chromium(binary, which=lambda _n: None) == binary
    assert find_chromium(str(tmp_path / "missing"), which=lambda _n: "/usr/bin/chromium") is None


def test_find_chromium_searches_known_names() -> None:
    found = {"chromium-browser": "/usr/bin/chromium-browser"}

    assert find_chromium(None, which=found.get) == "/usr/bin/chromium-browser"
    assert find_chromium(None, which=lambda _n: None, extra_paths=()) is None


def test_args_use_the_pipe_never_a_tcp_port(tmp_path: Path) -> None:
    args = chromium_args(tmp_path, no_sandbox=False)

    for flag in ("--headless=new", "--remote-debugging-pipe", f"--user-data-dir={tmp_path}",
                 "--no-first-run", "--no-default-browser-check", "--disable-gpu",
                 "--disable-extensions", "--disable-background-networking", "--disable-sync",
                 "--mute-audio"):  # fmt: skip
        assert flag in args
    assert not any("remote-debugging-port" in a or "remote-debugging-address" in a for a in args)
    assert "--no-sandbox" not in args
    assert "--no-sandbox" in chromium_args(tmp_path, no_sandbox=True)


def test_all_traffic_goes_through_the_egress_proxy_including_loopback(tmp_path: Path) -> None:
    args = chromium_args(tmp_path, no_sandbox=False, proxy_port=43210)

    assert "--proxy-server=http://127.0.0.1:43210" in args
    # Tanpa `<-loopback>` Chromium melewati proxy untuk localhost/127.0.0.1.
    assert "--proxy-bypass-list=<-loopback>" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert not any(a.startswith("--proxy-pac-url") for a in args)


def test_pipe_fds_3_and_4_reach_the_child(tmp_path: Path) -> None:
    # fd 3 = perintah ke browser, fd 4 = balasan dari browser (kontrak §2).
    binary = _script(
        tmp_path,
        'head -c 10 <&3 >/dev/null\nprintf \'{"id":1,"result":{"ok":true}}\\000\' >&4\nsleep 30\n',
    )
    process = BrowserProcess.start(binary, extra_args=(), nice=False)
    try:
        process.transport.send({"id": 1, "method": "Browser.getVersion"})
        assert process.transport.receive(5.0) == {"id": 1, "result": {"ok": True}}
    finally:
        process.stop()


def test_stop_kills_the_whole_process_group_and_deletes_the_profile(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    binary = _script(tmp_path, f"sleep 300 &\necho $! > {pidfile}\nexec sleep 300\n")
    process = BrowserProcess.start(binary, extra_args=(), nice=False)
    profile = process.profile_dir
    assert profile.is_dir()
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text().strip():
            break
        time.sleep(0.05)
    child = int(pidfile.read_text())

    process.stop()

    assert _gone(process.pid)
    assert _gone(child), "helper process of the browser survived"
    assert not profile.exists()


def test_stop_is_idempotent(tmp_path: Path) -> None:
    process = BrowserProcess.start(_script(tmp_path, "exec sleep 300\n"), extra_args=(),
                                   nice=False)  # fmt: skip
    process.stop()
    process.stop()


def test_profile_is_fresh_per_session(tmp_path: Path) -> None:
    binary = _script(tmp_path, "exec sleep 300\n")
    first = BrowserProcess.start(binary, extra_args=(), nice=False)
    second_dir = None
    try:
        second = BrowserProcess.start(binary, extra_args=(), nice=False)
        second_dir = second.profile_dir
        second.stop()
    finally:
        first.stop()
    assert second_dir is not None
    assert first.profile_dir != second_dir


def test_missing_binary_is_setup_required(tmp_path: Path) -> None:
    with pytest.raises(ResearchError) as caught:
        BrowserProcess.start(str(tmp_path / "nope"), extra_args=(), nice=False)

    assert caught.value.code == "setup_required"


def test_only_one_browser_per_process() -> None:
    with browser_slot():
        with pytest.raises(ResearchError) as caught, browser_slot():
            pass
        assert caught.value.code == "busy"
    with browser_slot():  # lepas setelah selesai
        pass
