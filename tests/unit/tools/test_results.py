import json

import pytest

from taos.tools.results import MAX_ERROR_BYTES, error_result, success_result


@pytest.mark.parametrize("payload", ['"\\' * 5000, "\n\t" * 5000, "é😀 " * 3000])
def test_truncation_stays_valid_json_within_budget(payload: str) -> None:
    content = success_result(payload, untrusted=True, max_bytes=512)

    decoded = json.loads(content)
    assert len(content.encode()) <= 512
    assert decoded["truncated"] is True
    assert decoded["untrusted"] is True


@pytest.mark.parametrize("message", ['"' * 10_000, "😀" * 5000, "\\n" * 5000])
def test_error_stays_valid_json_within_2kb(message: str) -> None:
    content = error_result(message)

    assert len(content.encode()) <= MAX_ERROR_BYTES
    assert json.loads(content)["ok"] is False


def test_small_results_are_untouched() -> None:
    assert json.loads(success_result({"a": 1}, untrusted=False, max_bytes=512)) == {
        "ok": True,
        "data": {"a": 1},
        "untrusted": False,
    }
