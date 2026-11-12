"""Redaksi linear pada masukan adversarial (review U2 H1) dan kunci bernama rahasia (M1-M3).

Berlaku untuk KEDUA lapis: filter penulis log (`obs.logging`) dan `safe_text` dashboard.
"""

import time
from collections.abc import Callable

import pytest

from taos.dashboard.apijson import redact_text, safe_clip, safe_text
from taos.obs.logging import redact
from taos.obs.redaction import redact_log

ADVERSARIAL = {
    "a.": "a." * 8000,
    "a-": "a-" * 8000,
    "underscores": "_" * 16000,
    "alnum": "a" * 16000 + "!",
    "urls": " ".join(f"https://h{i}.example.com/v1/p{i}/x?y={i}" for i in range(800)),
    "ips": " ".join(f"10.0.{i % 255}.{i % 7}:80" for i in range(2000)),
    "colons": "a:" * 8000,
    "slashes": "/a" * 8000,
    "equals": "secret=" * 2000,
    "quotes": '"password": "' * 1500,
    "mixed": "x-api-key_" * 1600,
    "hex": "0x" + "f" * 15998,
    "query": "?" + "&token=" * 2000,
}
FUNCS: dict[str, Callable[[str], object]] = {
    "obs.redact": redact,
    "obs.redact_log": redact_log,
    "redact_text": redact_text,
    "safe_text": safe_text,
    "safe_clip": lambda t: safe_clip(t, raw_limit=64_000, limit=4000),
}


@pytest.mark.parametrize("func", sorted(FUNCS))
@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_redaction_is_linear_on_adversarial_input(func: str, name: str) -> None:
    text = ADVERSARIAL[name]
    FUNCS[func](text)  # pemanasan cache regex
    started = time.perf_counter()
    FUNCS[func](text)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.1, f"{func} on {name}: {elapsed:.3f}s"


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
