"""Klien arsip: URL, checksum wajib, batas ukuran, retry, tanpa redirect. HTTP dipalsukan."""

from collections.abc import Mapping

import httpx
import pytest

from taos.datahub.errors import ArchiveError, ArchiveNotFoundError, ChecksumError
from taos.datahub.fetch import ArchiveClient
from tests.unit.datahub.helpers import checksum_file, csv_text, kline_row, make_zip, ms_of

JAN = ms_of(2024, 1)
NAME = "BTCUSDT-1m-2024-01"
BASE = "https://archive.test"
PATH = f"/data/spot/monthly/klines/BTCUSDT/1m/{NAME}"


def _client(
    routes: Mapping[str, httpx.Response | list[httpx.Response]], seen: list[str] | None = None
) -> ArchiveClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url.path)
        found = routes.get(request.url.path)
        if found is None:
            return httpx.Response(404)
        if isinstance(found, list):
            return found.pop(0)
        return found

    transport = httpx.MockTransport(handler)
    return ArchiveClient(
        base_url=BASE, client=httpx.Client(transport=transport), sleep=lambda _s: None
    )


def _good() -> tuple[bytes, bytes, bytes]:
    payload = csv_text([kline_row(JAN)])
    data = make_zip(f"{NAME}.csv", payload)
    return payload, data, checksum_file(data, f"{NAME}.zip")


def test_fetch_downloads_checksum_first_then_zip_and_returns_the_csv() -> None:
    payload, data, checksum = _good()
    seen: list[str] = []
    client = _client(
        {
            f"{PATH}.zip": httpx.Response(200, content=data),
            f"{PATH}.zip.CHECKSUM": httpx.Response(200, content=checksum),
        },
        seen,
    )
    assert client.fetch_csv("BTC/USDT", "1m", "2024-01", daily=False) == payload
    assert seen == [f"{PATH}.zip.CHECKSUM", f"{PATH}.zip"]


def test_daily_archives_use_the_daily_path() -> None:
    client = ArchiveClient(
        base_url=BASE,
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
    )
    url, name = client.url("BTC/USDT", "1h", "2024-01-05", daily=True)
    assert url == f"{BASE}/data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2024-01-05.zip"
    assert name == "BTCUSDT-1h-2024-01-05"


def test_a_tampered_zip_is_rejected_by_the_checksum() -> None:
    _payload, data, checksum = _good()
    tampered = make_zip(f"{NAME}.csv", csv_text([kline_row(JAN, close="100.5")]))
    client = _client(
        {
            f"{PATH}.zip": httpx.Response(200, content=tampered),
            f"{PATH}.zip.CHECKSUM": httpx.Response(200, content=checksum),
        }
    )
    with pytest.raises(ChecksumError):
        client.fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)
    assert data != tampered


def test_a_missing_checksum_file_means_no_archive_even_if_the_zip_exists() -> None:
    _payload, data, _checksum = _good()
    client = _client({f"{PATH}.zip": httpx.Response(200, content=data)})
    with pytest.raises(ArchiveNotFoundError):
        client.fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)


def test_404_is_reported_as_not_found() -> None:
    with pytest.raises(ArchiveNotFoundError):
        _client({}).fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)


def test_oversized_download_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("taos.datahub.fetch.MAX_ZIP_BYTES", 100)
    _payload, _data, checksum = _good()
    client = _client(
        {
            f"{PATH}.zip": httpx.Response(200, content=b"x" * 5000),
            f"{PATH}.zip.CHECKSUM": httpx.Response(200, content=checksum),
        }
    )
    with pytest.raises(ArchiveError, match="size cap"):
        client.fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)


def test_transient_errors_are_retried_then_succeed() -> None:
    payload, data, checksum = _good()
    routes: Mapping[str, httpx.Response | list[httpx.Response]] = {
        f"{PATH}.zip.CHECKSUM": [httpx.Response(503), httpx.Response(200, content=checksum)],
        f"{PATH}.zip": httpx.Response(200, content=data),
    }
    assert _client(routes).fetch_csv("BTC/USDT", "1m", "2024-01", daily=False) == payload


def test_persistent_server_errors_give_up_with_an_archive_error() -> None:
    routes: Mapping[str, httpx.Response | list[httpx.Response]] = {
        f"{PATH}.zip.CHECKSUM": [httpx.Response(503)] * 3
    }
    with pytest.raises(ArchiveError):
        _client(routes).fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)


def test_redirects_are_not_followed() -> None:
    routes = {
        f"{PATH}.zip.CHECKSUM": httpx.Response(302, headers={"location": "https://evil.test/x"})
    }
    with pytest.raises(ArchiveError):
        _client(routes).fetch_csv("BTC/USDT", "1m", "2024-01", daily=False)


@pytest.mark.parametrize(
    ("symbol", "period", "daily"),
    [
        ("btc/usdt", "2024-01", False),
        ("BTC/USDT", "2024-13", False),
        ("BTC/USDT", "2024-01-5", True),
        ("BTC/USDT", "../x", False),
    ],
)
def test_bad_names_never_become_urls(symbol: str, period: str, daily: bool) -> None:
    with pytest.raises(Exception, match=r"symbol|month|period"):
        _client({}).url(symbol, "1m", period, daily=daily)


def test_plain_http_base_url_is_refused() -> None:
    with pytest.raises(ValueError, match="https"):
        ArchiveClient(base_url="http://data.binance.vision")
