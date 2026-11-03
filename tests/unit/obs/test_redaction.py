from collections.abc import Iterator

import pytest

from taos.obs import logging as obs_logging
from taos.obs.logging import REDACTED, redact, register_secret

API_KEY_LIKE = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"  # 32 alfanumerik
HEX_64 = "ab" * 32


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    obs_logging.clear_registered_secrets()
    yield
    obs_logging.clear_registered_secrets()


def test_registered_secret_is_redacted() -> None:
    register_secret("hunter2-xyz")

    assert redact("password=hunter2-xyz;") == f"password={REDACTED};"


def test_longer_secret_wins_over_its_prefix() -> None:
    register_secret("abc-123")
    register_secret("abc-123-full")

    assert redact("k=abc-123-full") == f"k={REDACTED}"


def test_empty_secret_is_ignored() -> None:
    register_secret("")

    assert redact("nothing here") == "nothing here"


def test_registry_reports_contents_without_values() -> None:
    register_secret("value-one")

    assert obs_logging.registered_secret_count() == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"key {API_KEY_LIKE} end", f"key {REDACTED} end"),
        (f"pk={HEX_64}", f"pk={REDACTED}"),
        ("Authorization: Bearer abc.def-ghi_jkl", f"Authorization: Bearer {REDACTED}"),
        ("auth bearer xyz123", f"auth bearer {REDACTED}"),
        ("https://user:pa55@example.com/path", f"https://{REDACTED}@example.com/path"),
        ("redis://:only-pass@host:6379/0", f"redis://{REDACTED}@host:6379/0"),
    ],
)
def test_common_secret_patterns_are_redacted(text: str, expected: str) -> None:
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "order BTC/USDT qty=0.001 price=65000.12",
        "session 3f2b8c1e-9d4a-4b7e-8a2f-1c5d6e7f8a9b",  # UUID tidak dianggap rahasia
        "short abc123 token",
        "https://example.com/path?x=1",
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert redact(text) == text
