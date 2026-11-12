"""Envelope JSON API v1 (U1): Decimal sebagai string, float ditolak, waktu UTC ber-`Z`."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from taos.dashboard.apijson import (
    MAX_TEXT,
    ApiError,
    dec,
    dumps,
    error_body,
    iso,
    ok_body,
    safe_text,
)
from taos.dashboard.paging import decode_cursor, encode_cursor, paginate, parse_limit

NOW = datetime(2026, 11, 11, 5, 0, tzinfo=UTC)


def test_decimal_is_plain_string_without_exponent() -> None:
    assert dec(Decimal("1E+3")) == "1000"
    assert dec(Decimal("0.00000012")) == "0.00000012"
    assert dec(Decimal("-0")) == "0"
    assert dec(None) is None


def test_dumps_refuses_floats_anywhere() -> None:
    with pytest.raises(TypeError, match="float"):
        dumps({"a": [1, {"b": 1.5}]})


def test_dumps_refuses_raw_decimal() -> None:
    # Decimal harus lewat `dec()` lebih dulu: bentuk string dipilih eksplisit, bukan default.
    with pytest.raises(TypeError):
        dumps({"x": Decimal("1")})


def test_iso_is_utc_with_z() -> None:
    wib = timezone(timedelta(hours=7))
    assert iso(datetime(2026, 11, 11, 12, 0, tzinfo=wib)) == "2026-11-11T05:00:00Z"
    assert iso("2026-11-11T05:00:00.5+00:00") == "2026-11-11T05:00:00.500000Z"
    assert iso(None) is None
    assert iso("not a date") is None


def test_envelopes() -> None:
    body = ok_body({"x": "1"}, now=NOW, extra={"limit": 5})
    assert body == {
        "ok": True,
        "data": {"x": "1"},
        "meta": {"api_version": "1", "server_time": "2026-11-11T05:00:00Z", "limit": 5},
    }
    err = ApiError(404, "not_found", "not found")
    assert error_body(err) == {"ok": False, "error": {"code": "not_found", "message": "not found"}}


def test_parse_limit_bounds() -> None:
    assert parse_limit(None) == 50
    assert parse_limit("200") == 200
    for bad in ("0", "201", "x", "-1", "1.5"):
        with pytest.raises(ApiError) as caught:
            parse_limit(bad)
        assert caught.value.status == 400


def test_cursor_roundtrip_and_tamper() -> None:
    cursor = encode_cursor("fills", ("2026-11-11T05:00:00+00:00", 7))
    assert decode_cursor("fills", cursor) == ["2026-11-11T05:00:00+00:00", 7]
    with pytest.raises(ApiError):
        decode_cursor("orders", cursor)  # cursor endpoint lain
    for bad in ("!!!", "e30", "a" * 600):
        with pytest.raises(ApiError):
            decode_cursor("fills", bad)


def test_page_next_cursor_only_when_more_rows() -> None:
    rows = [("a", 1), ("b", 2), ("c", 3)]
    full = paginate("k", rows, limit=2, key=lambda r: r)
    assert len(full.items) == 2
    assert full.next_cursor is not None
    assert decode_cursor("k", full.next_cursor) == ["b", 2]
    last = paginate("k", rows, limit=3, key=lambda r: r)
    assert last.next_cursor is None


def test_cursor_shape_is_enforced_as_bad_cursor() -> None:
    wrong_arity = encode_cursor("fills", ("2026-11-11T05:00:00+00:00",))
    wrong_type = encode_cursor("fills", (7, "x"))
    for cursor in (wrong_arity, wrong_type):
        with pytest.raises(ApiError) as caught:
            decode_cursor("fills", cursor, shape="si")
        assert (caught.value.status, caught.value.code) == (400, "bad_cursor")
    assert decode_cursor("fills", encode_cursor("fills", ("a", 1)), shape="si") == ["a", 1]


@pytest.mark.parametrize("raw", ["\u00b2", "\u0661", "1\n", " 5", "+5"])
def test_limit_accepts_only_ascii_digits(raw: str) -> None:
    with pytest.raises(ApiError):
        parse_limit(raw)


KEY = "vmPUZE6mv9SD5VNHk4HlWFsOrBGmDZ7Ei0o0QhQ5Sh2tcCHG3TxRmfU8yLj"


@pytest.mark.parametrize("offset", [10, 20, 31, 40])
def test_cut_through_a_secret_never_leaves_a_fragment(offset: int) -> None:
    """Potongan MAX_TEXT yang jatuh di tengah kunci tidak boleh menyisakan ekor < 32 karakter
    (terlalu pendek untuk dikenali pola) di keluaran (U2, B59)."""
    text = "x " * ((MAX_TEXT - offset) // 2) + KEY + " tail"
    out = safe_text(text)

    assert out is not None
    for size in range(6, len(KEY)):
        assert KEY[:size] not in out


def test_named_secret_assignments_are_redacted_but_counts_are_not() -> None:
    out = safe_text('input_tokens=500 BINANCE_API_SECRET=abc123 "api_key": "zz9" password: p w')

    assert out == 'input_tokens=500 BINANCE_API_SECRET=*** "api_key": "***" password: ***'


def test_urls_keep_their_path_but_lose_credentials() -> None:
    out = safe_text("feed https://u:pw@example.com/a/b.xml failed at /var/lib/taos/p/x.db")

    assert out == "feed https://***@example.com/a/b.xml failed at x.db"
