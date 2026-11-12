"""Redaksi linear pada masukan adversarial (review U2 H1) dan kunci bernama rahasia (M1-M3).

Berlaku untuk KEDUA lapis: filter penulis log (`obs.logging`) dan `safe_text` dashboard.
"""

import time
from collections.abc import Callable

import pytest

from taos.dashboard.apijson import redact_text, safe_clip, safe_text
from taos.obs.logging import redact
from taos.obs.redaction import redact_log

# Pembangun masukan adversarial: `n` = jumlah pengulangan; angka kedua = ukuran yang diuji, ~
# 16 KB per masukan (sama dengan versi lama).
BUILDERS: dict[str, tuple[Callable[[int], str], int]] = {
    "a.": (lambda n: "a." * n, 8000),
    "a-": (lambda n: "a-" * n, 8000),
    "underscores": (lambda n: "_" * n, 16000),
    "alnum": (lambda n: "a" * n + "!", 16000),
    "urls": (
        lambda n: " ".join(f"https://h{i}.example.com/v1/p{i}/x?y={i}" for i in range(n)),
        800,
    ),
    "ips": (lambda n: " ".join(f"10.0.{i % 255}.{i % 7}:80" for i in range(n)), 2000),
    "colons": (lambda n: "a:" * n, 8000),
    "slashes": (lambda n: "/a" * n, 8000),
    "equals": (lambda n: "secret=" * n, 2000),
    "quotes": (lambda n: '"password": "' * n, 1500),
    "mixed": (lambda n: "x-api-key_" * n, 1600),
    "hex": (lambda n: "0x" + "f" * (n - 2), 16000),
    "query": (lambda n: "?" + "&token=" * n, 2000),
}
FUNCS: dict[str, Callable[[str], object]] = {
    "obs.redact": redact,
    "obs.redact_log": redact_log,
    "redact_text": redact_text,
    "safe_text": safe_text,
    "safe_clip": lambda t: safe_clip(t, raw_limit=64_000, limit=4000),
}


# Waktu CPU proses (bukan wall time): xdist menjalankan banyak worker sekaligus, dan antrean CPU
# menggelembungkan wall time tanpa ada kerja ekstra. Waktu CPU hanya menghitung kerja regex itu
# sendiri, jadi batasnya tetap ketat. Pola kuadratik lama butuh DETIK pada ukuran ini.
CPU_CEILING_S = 0.5  # ~25x kasus terburuk di laptop (~20 ms): cukup untuk Raspberry Pi sibuk
# Linear: 4x masukan ~ 4x kerja; kuadratik ~ 16x. Batas 8x memisahkan keduanya dengan jelas;
# kelonggaran absolut menyerap derau pengukuran ketika ukuran kecil hanya butuh sub-milidetik.
GROWTH_LIMIT = 8.0
GROWTH_SLACK_S = 0.005
REPEATS = 3


def _cpu_seconds(func: Callable[[str], object], text: str) -> float:
    func(text)  # pemanasan cache regex
    best = float("inf")
    for _ in range(REPEATS):  # minimum: buang lonjakan karena preempsi / GC
        started = time.process_time()
        func(text)
        best = min(best, time.process_time() - started)
    return best


@pytest.mark.parametrize("func", sorted(FUNCS))
@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_redaction_is_linear_on_adversarial_input(func: str, name: str) -> None:
    build, big = BUILDERS[name]
    small_s = _cpu_seconds(FUNCS[func], build(big // 4))
    big_s = _cpu_seconds(FUNCS[func], build(big))

    assert big_s < CPU_CEILING_S, f"{func} on {name}: {big_s:.3f}s CPU"
    assert big_s <= GROWTH_LIMIT * small_s + GROWTH_SLACK_S, (
        f"{func} on {name}: super-linear growth, {small_s:.4f}s -> {big_s:.4f}s CPU for 4x input"
    )


def test_very_long_text_is_redacted_in_bounded_chunks() -> None:
    key = "vmPUZE6mv9SD5VNHk4HlWFsOrBGmDZ7Ei0o0QhQ5Sh2tcCHG3TxRmfU8yLj"
    for offset in range(0, 200, 7):  # rahasia di sekitar batas potongan internal
        text = "x " * (4096 - offset // 2) + f"BINANCE_API_SECRET=hunter2pass {key} " + "y " * 9000
        out = redact_log(text)
        assert "hunter2pass" not in out
        assert key not in out
        assert key[:20] not in out


# --- M1-M3: kunci bernama rahasia --------------------------------------------------------

PROBES = {
    "secret_key=abc123": "abc123",
    "secretKey=abc123": "abc123",
    "AWS_ACCESS_KEY_ID=AKIAabc123": "AKIAabc123",
    "access_key: abc123": "abc123",
    "signing_key=abc123": "abc123",
    "encryption_key=abc123": "abc123",
    "session_key=abc123": "abc123",
    "passphrase=abc123": "abc123",
    "credentials=abc123": "abc123",
    "x-api-key: abc123": "abc123",
    "X-API-KEY: abc123": "abc123",
    "header ApiKey abc123xyz": "abc123xyz",
    "https://mainnet.helius-rpc.com/?api-key=0f2c9a52-6d0e-4a51-9a3b-1c2d3e4f5a6b": "0f2c9a52",
    "https://x.example.com/?sig=abc123&a=1": "abc123",
    "https://b.s3.amazonaws.com/o?X-Amz-Signature=abc123def": "abc123def",
    "{'signature': 'abc 123 def'}": "123 def",
    "token%3Dabc123": "abc123",
    "token&#61;abc123": "abc123",
    '{\\"api_key\\": \\"abc123\\"}': "abc123",
    '"password": "two words here"': "words here",
    "password: two words here": "words here",
    "mnemonic=abandon ability able about above absent": "above absent",
    "seed_phrase: abandon ability able": "ability able",
    "private_key = 5Kd3NBUA dUnhyz": "dUnhyz",
    "Authorization: Bearer abc123def": "abc123def",
    "Authorization: Basic dXNlcjpwYXNz": "dXNlcjpwYXNz",
    "Authorization: Token abc123def": "abc123def",
    "https://rpc.example.com/v1/abcd1234efgh5678/rpc": "abcd1234efgh5678",
    "https://hooks.example.com/webhooks/9f8e7d6c5b4a3f2e/run": "9f8e7d6c5b4a3f2e",
    "https://api.example.com/key/abc123def456/x": "abc123def456",
    "https://api.telegram.org/bot123456789%3AAAHxyz123/sendMessage": "AAHxyz123",
}


@pytest.mark.parametrize("func", ["obs.redact_log", "safe_text"])
@pytest.mark.parametrize("probe", sorted(PROBES))
def test_secret_named_values_are_masked(func: str, probe: str) -> None:
    out = str(FUNCS[func](f"before {probe} after"))

    assert PROBES[probe] not in out, out
    assert "***" in out


def test_authorization_keeps_the_scheme() -> None:
    assert redact_log("Authorization: Bearer abc123def") == "Authorization: Bearer ***"


KEEP = (
    "input_tokens=500 output_tokens=20",
    "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
    "https://example.com/news/etf-inflows",
    "order 3f1c9a52-6d0e-4a51-9a3b-1c2d3e4f5a6b filled qty=0.01",
    "design=blue",
    "/var/lib/taos/v1/logs",
)


@pytest.mark.parametrize("text", KEEP)
def test_ordinary_text_stays_readable(text: str) -> None:
    assert redact_log(text) == text
