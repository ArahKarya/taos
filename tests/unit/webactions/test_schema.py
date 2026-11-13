"""U3 (B60): validasi body aksi (dipakai dashboard dan daemon), batas laju, argumen backtest."""

import os
import subprocess
import sys
from collections.abc import Mapping
from typing import cast

import pytest

from taos.webactions.backtests import (
    CPU_LIMIT_S,
    MAX_OUTPUT,
    MEMORY_LIMIT,
    NICE,
    _parse,
    build_argv,
    child_env,
    spawn_child,
    summary,
)
from taos.webactions.schema import SPECS, RateLimiter, ValidationError, validate

KEY = "abcdefghijklmnop"


def _code(name: str, body: Mapping[str, object], profile: str = "demo") -> str:
    with pytest.raises(ValidationError) as caught:
        validate(name, body, profile)
    return caught.value.code


def test_every_dangerous_action_needs_typed_confirmation() -> None:
    dangerous = {n for n, s in SPECS.items() if s.confirm}

    assert dangerous == {
        "kill", "panic", "resume", "strategy-unpause",
        # U4a (B61): operator mengubah setelan/kunci dan me-restart daemon.
        "settings-apply", "secret-set", "secret-unset", "daemon-restart",
        # U4b (B62): aktivasi/arsip/pulihkan strategi.
        "strategy-activate", "strategy-archive", "strategy-restore",
        # U5 (B63): promosi/demosi mode.
        "promote", "promote-commit", "demote",
        # A1 (B66): mematikan autopilot (hanya state.db; config tidak disentuh).
        "autopilot-off",
        # A1: siklus sekarang (hanya `next_run_at` job autopilot; LLM bisa bertindak).
        "autopilot-run-now",
    }  # fmt: skip
    for name in dangerous:
        assert _code(name, {"idempotency_key": KEY, "confirm": "DEMO"}) == "confirm_mismatch"


def test_only_the_u4a_operator_actions_touch_config_or_keys() -> None:
    """B61: hanya lima aksi operator U4a (identitas whois + konfirmasi) yang menyentuh config,
    kunci, atau proses daemon; tidak ada aksi lain, dan agent/tool tetap tidak punya jalur.
    U5 (B63): promote/demote hanya mengganti baris `mode:` (lewat penulis U4a) dengan checklist
    yang sama dengan CLI (tanpa override); batas risiko, allowlist, dan kunci tidak."""
    assert set(SPECS) == {
        "kill", "panic", "resume", "strategy-pause", "strategy-unpause", "pipeline-run",
        "backtest", "backtest-cancel", "memory-accept", "memory-reject", "chat", "chat-new",
        "settings-apply", "settings-cancel", "secret-set", "secret-unset", "daemon-restart",
        # U4b (B62): hanya SKILL.md lewat daemon; tidak ada config/batas/kunci.
        "strategy-save", "strategy-create", "strategy-activate", "strategy-archive",
        "strategy-restore",
        "promote", "promote-commit", "promote-cancel", "demote",
        # A1 (B66): hanya `autopilot_state` di state.db; menyalakan = settings-apply (U4a).
        "autopilot-off",
        # A1: hanya `scheduler_jobs.next_run_at` job `autopilot`; tanpa parameter apa pun.
        "autopilot-run-now",
    }  # fmt: skip


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"idempotency_key": "short"},
        {"idempotency_key": KEY + "!"},
        {"idempotency_key": KEY, "confirm": "demo", "venue": "../x"},
        {"idempotency_key": KEY, "confirm": "demo", "extra": 1},
    ],
)
def test_bad_bodies(body: dict[str, object]) -> None:
    assert _code("kill", body) == "bad_request"


def test_resume_reason_rules() -> None:
    base = {"idempotency_key": KEY, "confirm": "demo"}

    assert _code("resume", base) == "reason_required"
    assert _code("resume", {**base, "reason": "x" * 501}) == "reason_required"
    assert _code("resume", {**base, "reason": "a\x00b"}) == "reason_required"
    assert validate("resume", {**base, "reason": " ok "}, "demo").reason == "ok"


def test_backtest_rules() -> None:
    base = {"idempotency_key": KEY, "strategy": "ema", "from": "2026-01-01", "to": "2026-02-01"}

    assert _code("backtest", {**base, "mode": "sweep"}) == "mode_not_allowed"
    assert _code("backtest", {**base, "mode": "run", "train": "90d"}) == "bad_request"
    assert _code("backtest", {**base, "mode": "walkforward"}) == "bad_request"  # train/test
    assert _code("backtest", {**base, "mode": "run", "from": "2026-03-01"}) == "bad_request"
    grid = {**base, "mode": "walkforward", "train": "30d", "test": "7d", "grid": ["a; rm -rf"]}
    assert _code("backtest", grid) == "bad_request"
    ok = validate("backtest", {**base, "mode": "walkforward", "train": "30d", "test": "7d",
                               "grid": ["stop.mult=1.5,2"]}, "demo")  # fmt: skip
    assert ok.params["grid"] == ["stop.mult=1.5,2"]


def test_chat_text_rules() -> None:
    assert _code("chat", {"idempotency_key": KEY, "text": ""}) == "bad_request"
    assert _code("chat", {"idempotency_key": KEY, "text": "x" * 4001}) == "bad_request"


def test_rate_limiter_window() -> None:
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])

    results = [limiter.allow("a", "emergency") for _ in range(7)]

    assert results[:6] == [None] * 6
    assert results[6] is not None
    assert limiter.allow("b", "emergency") is None  # per identitas
    now[0] += 61
    assert limiter.allow("a", "emergency") is None


def test_build_argv_has_no_shell_and_only_validated_values() -> None:
    body = {
        "idempotency_key": KEY, "strategy": "ema", "mode": "walkforward", "from": "2026-01-01",
        "to": "2026-03-01", "train": "30d", "test": "7d", "grid": ["stop.mult=1,2"],
    }  # fmt: skip
    params = validate("backtest", body, "demo").params

    argv = build_argv("demo", params)

    assert argv[:3] == [sys.executable, "-m", "taos"]
    assert argv[3:6] == ["backtest", "walkforward", "ema"]
    assert "--json" in argv
    assert argv[argv.index("--grid") + 1] == "stop.mult=1,2"


def test_parse_child_output() -> None:
    status, fields = _parse(0, b'{"kind": "walkforward", "out_of_sample": {"trades": 4}}', b"")
    failed, info = _parse(1, b"Error: strategy 'x' not found\n", b"")
    huge, _ = _parse(0, b"x" * (MAX_OUTPUT + 1), b"")

    assert status == "done"
    assert fields["summary"] == '{"trades": "4"}'
    assert failed == "failed"
    assert "not found" in str(info["error"])
    assert huge == "failed"
    assert summary({"metrics": {"net_return_pct": "1"}}) == {"net_return_pct": "1"}


def test_real_child_runs_with_cpu_limit_nice_and_minimal_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINANCE_API_SECRET", "must-not-leak")
    code = (
        "import os, resource;"
        "print(resource.getrlimit(resource.RLIMIT_CPU)[0], os.nice(0),"
        " 'BINANCE_API_SECRET' in os.environ, os.getpgid(0) == os.getpid())"
    )
    child = cast("subprocess.Popen[bytes]", spawn_child([sys.executable, "-c", code], child_env()))

    out, _err = child.communicate(timeout=30)

    # `os.nice(NICE)` menambah ke nice induk: relatif, dibatasi 19 (induk sendiri bisa sudah
    # di-nice, mis. worker xdist di bawah beban — angka absolut membuat test ini flaky).
    expected_nice = min(os.nice(0) + NICE, 19)
    assert out.decode().split() == [str(CPU_LIMIT_S), str(expected_nice), "False", "True"]


ARABIC = "\u0662\u0660\u0662\u0666"  # "2026" dalam angka Arab-Indik: `\\d` Unicode menerimanya


def test_digit_patterns_are_ascii_only() -> None:
    """Review L4: tanggal/bps/span dengan angka non-ASCII ditolak skema, bukan diteruskan ke CLI."""
    base = {"idempotency_key": KEY, "strategy": "ema", "from": "2026-01-01", "to": "2026-02-01"}

    assert _code("backtest", {**base, "mode": "run", "from": f"{ARABIC}-01-01"}) == "bad_request"
    assert _code("backtest", {**base, "mode": "run", "fee_bps": "\u0661\u0660"}) == "bad_request"
    wf = {**base, "mode": "walkforward", "train": "\u0663\u0660d", "test": "7d"}
    assert _code("backtest", wf) == "bad_request"


def test_u4_strategy_bodies() -> None:
    sha = "a" * 64
    base = {"idempotency_key": KEY, "strategy": "ema-trend"}

    assert _code("strategy-save", {**base, "content": "x" * 20_001,
                                   "base_sha256": sha}) == "too_large"  # fmt: skip
    assert _code("strategy-save", {**base, "content": "---\x00", "base_sha256": sha}) == (
        "bad_request"
    )
    assert _code("strategy-save", {**base, "content": "---", "base_sha256": "short"}) == (
        "bad_request"
    )
    assert _code("strategy-restore", {**base, "to": "active", "confirm": "demo"}) == "bad_request"
    assert _code("strategy-activate", {**base, "sha256": sha, "confirm": "x"}) == (
        "confirm_mismatch"
    )
    ok = validate("strategy-activate", {**base, "sha256": sha, "version_id": 3,
                                        "confirm": "demo"}, "demo")  # fmt: skip
    assert ok.params == {"strategy": "ema-trend", "sha256": sha, "version_id": 3}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="rlimit + DuckDB: perilaku Linux")
def test_real_child_can_use_duckdb_under_the_memory_limit() -> None:
    # Gladi Linux: dengan RLIMIT_AS 1,5 GiB proses anak `taos backtest` segfault (exit -11) di
    # query DuckDB pertama (DuckDB memesan ruang alamat virtual jauh di atas pemakaian nyata),
    # jadi SETIAP job backtest web gagal. Batas memori kini RLIMIT_DATA: heap tetap dibatasi.
    code = (
        "import resource, duckdb\n"
        "c = duckdb.connect(':memory:')\n"
        "c.execute('CREATE TABLE t AS SELECT range AS a FROM range(100000)')\n"
        "n = c.execute('SELECT count(*) FROM t WHERE a > ?', [5]).fetchone()[0]\n"
        "print(n, resource.getrlimit(resource.RLIMIT_DATA)[0])\n"
        "try:\n    bytearray(2 * 1024 ** 3)\nexcept MemoryError:\n    print('heap-capped')\n"
    )
    child = cast("subprocess.Popen[bytes]", spawn_child([sys.executable, "-c", code], child_env()))

    out, err = child.communicate(timeout=60)

    assert child.returncode == 0, err.decode()[-500:]
    assert out.decode().split() == ["99994", str(MEMORY_LIMIT), "heap-capped"]
