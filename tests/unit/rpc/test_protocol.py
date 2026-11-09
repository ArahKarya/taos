import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from taos.rpc.protocol import ProtocolError, decode_request, encode


def test_decimal_and_datetime_are_strings_never_floats() -> None:
    line = encode({"qty": Decimal("0.00008000"), "at": datetime(2026, 11, 9, tzinfo=UTC)})

    assert json.loads(line) == {"qty": "0.00008000", "at": "2026-11-09T00:00:00+00:00"}
    assert line.endswith(b"\n")


def test_unencodable_values_are_refused() -> None:
    with pytest.raises(TypeError):
        encode({"x": object()})


@pytest.mark.parametrize(
    ("line", "message"),
    [
        (b"\xff\xfe", "not valid JSON"),
        (b"[1, 2]", "JSON object"),
        (b'{"method": 1}', "method must be a string"),
        (b'{"method": "status", "params": [1]}', "params must be an object"),
    ],
)
def test_bad_requests(line: bytes, message: str) -> None:
    with pytest.raises(ProtocolError, match=message):
        decode_request(line)


def test_params_default_to_empty() -> None:
    assert decode_request(b'{"method": "status"}') == ("status", {})
