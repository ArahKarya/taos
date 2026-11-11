"""Quote acuan Jupiter milik signer (review #133 H2), tanpa jaringan (MockTransport)."""

import json

import httpx
import pytest

from taos.signer.quotes import JupiterReferenceQuotes, ReferenceQuoteError
from tests.unit.signer import txbuild as tb

URL = "https://quote.test/swap/v1/quote"
GOOD = {
    "inputMint": str(tb.WSOL),
    "outputMint": str(tb.USDC),
    "inAmount": "100000000",
    "outAmount": "15000000",
}


def _quotes(handler: httpx.MockTransport) -> JupiterReferenceQuotes:
    return JupiterReferenceQuotes(URL, timeout_s=1, transport=handler)


def _reply(status: int = 200, body: object = GOOD) -> httpx.MockTransport:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, content=json.dumps(body).encode())

    transport = httpx.MockTransport(handle)
    transport.seen = seen  # type: ignore[attr-defined]
    return transport


def test_reads_out_amount_for_the_same_swap() -> None:
    transport = _reply()
    out = _quotes(transport).reference_out(str(tb.WSOL), str(tb.USDC), 100_000_000)

    assert out == 15_000_000
    params = transport.seen[0].url.params  # type: ignore[attr-defined]
    assert params["amount"] == "100000000"
    assert params["swapMode"] == "ExactIn"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (429, GOOD),
        (500, GOOD),
        (200, ["x"]),
        (200, {**GOOD, "outAmount": 1.5}),
        (200, {**GOOD, "outAmount": "-1"}),
        (200, {**GOOD, "outputMint": str(tb.OTHER)}),
        (200, {**GOOD, "inAmount": "1"}),
    ],
)
def test_bad_quote_fails_closed(status: int, body: object) -> None:
    with pytest.raises(ReferenceQuoteError, match="reference quote unavailable"):
        _quotes(_reply(status, body)).reference_out(str(tb.WSOL), str(tb.USDC), 100_000_000)


def test_network_error_fails_closed() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(ReferenceQuoteError, match="ConnectTimeout"):
        _quotes(httpx.MockTransport(boom)).reference_out(str(tb.WSOL), str(tb.USDC), 1)


def test_unreadable_body_fails_closed() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"<html>"))

    with pytest.raises(ReferenceQuoteError, match="unreadable"):
        _quotes(transport).reference_out(str(tb.WSOL), str(tb.USDC), 1)
