"""Perakitan klien Binance (CCXT) dari profil dan pemeriksaan keamanan kunci (FR-VEN-06, F3-1).

Jaringan ke `api.binance.com` diatur operator (keputusan B19); di sini hanya base URL yang bisa
diganti. Kunci hanya lewat `taos.config.secrets`; CCXT berjalan tanpa verbose agar tidak mencetak
permintaan bertanda tangan.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

import ccxt  # pyright: ignore[reportMissingTypeStubs]

from taos.config.schema import VenueConfig
from taos.config.secrets import Secrets
from taos.venues.base import VenueError
from taos.venues.binance import BinanceVenue, RawBinance

API_KEY = "BINANCE_API_KEY"
API_SECRET = "BINANCE_API_SECRET"  # noqa: S105 - nama rahasia, bukan nilainya
_MAIN_HOST = "https://api.binance.com"
MAX_CLOCK_SKEW_MS = 500  # Binance menolak timestamp > 1000 ms di depan server
CheckStatus = Literal["ok", "warn", "fail"]


@dataclass(frozen=True)
class LiveCheck:
    name: str
    status: CheckStatus
    detail: str


def build_client(config: VenueConfig, secrets: Secrets) -> RawBinance:
    client = ccxt.binance(
        {
            "apiKey": secrets.get(API_KEY),
            "secret": secrets.get(API_SECRET),
            "enableRateLimit": True,
            "verbose": False,
            "options": {
                "defaultType": "spot",
                "adjustForTimeDifference": True,
                "recvWindow": 5000,
            },
        }
    )
    if config.testnet:
        client.set_sandbox_mode(True)
    if config.base_url:
        # Semua endpoint (api, sapi, v1) ke host pengganti, bukan hanya public/private (review #60).
        urls = cast("dict[str, object]", client.urls)  # pyright: ignore[reportUnknownMemberType]
        api = cast("dict[str, object]", urls["api"])
        root = config.base_url.rstrip("/")
        for key, value in list(api.items()):
            if isinstance(value, str) and value.startswith(_MAIN_HOST):
                api[key] = root + value[len(_MAIN_HOST) :]
    return cast("RawBinance", client)


def ensure_withdrawals_disabled(venue: BinanceVenue, config: VenueConfig) -> str:
    """FR-VEN-06: tolak start bila kunci bisa withdraw; tanpa bukti butuh konfirmasi operator."""
    enabled = venue.withdrawals_enabled()
    if enabled is True:
        raise VenueError(
            "this API key can withdraw funds; create a key without withdrawal permission",
            transient=False,
        )
    if enabled is False:
        return "API key has no withdrawal permission"
    if config.testnet:
        return "withdrawal permission cannot be checked on testnet (play money)"
    if config.withdraw_permission_acknowledged:
        return "withdrawal permission not verifiable; operator acknowledged in config"
    raise VenueError(
        "cannot verify that the API key has no withdrawal permission; check it at the exchange,"
        " then set withdraw_permission_acknowledged: true",
        transient=False,
    )


def live_checks(
    venue: BinanceVenue, client: RawBinance, config: VenueConfig, symbols: tuple[str, ...]
) -> list[LiveCheck]:
    """Pemeriksaan online untuk `taos doctor --live`: jaringan, jam, kunci, izin, stop."""
    checks = [_clock(client)]
    if checks[0].status == "fail":
        return checks
    try:
        venue.sync_clock()
    except VenueError as exc:
        checks.append(LiveCheck("venue_clock_sync", "fail", str(exc)))
    checks.append(_account(venue, symbols))
    try:
        checks.append(
            LiveCheck("withdraw_permission", "ok", ensure_withdrawals_disabled(venue, config))
        )
    except VenueError as exc:
        checks.append(LiveCheck("withdraw_permission", "fail", str(exc)))
    for symbol in symbols:
        checks.append(_stops(venue, symbol))
    return checks


def _clock(client: RawBinance) -> LiveCheck:
    try:
        body = cast("dict[str, object]", client.public_get_time({}))
    except Exception as exc:
        return LiveCheck(
            "venue_connectivity", "fail",
            f"cannot reach Binance ({type(exc).__name__}); check the Pi's network path (B19)",
        )  # fmt: skip
    server = int(str(body.get("serverTime", "0")))
    skew = abs(server - int(datetime.now(UTC).timestamp() * 1000))
    if skew <= MAX_CLOCK_SKEW_MS:
        return LiveCheck("venue_clock", "ok", f"reachable; clock skew {skew} ms")
    # Sinkron otomatis menutup selisih kecil; selisih besar berarti NTP Pi bermasalah.
    status: CheckStatus = "warn" if skew <= MAX_CLOCK_SKEW_MS * 10 else "fail"
    return LiveCheck("venue_clock", status, f"clock skew {skew} ms; check NTP on this machine")


def _account(venue: BinanceVenue, symbols: tuple[str, ...]) -> LiveCheck:
    try:
        balances = venue.balances()
    except VenueError as exc:
        return LiveCheck("venue_keys", "fail", str(exc))
    relevant = sorted({part for s in symbols for part in s.split("/")})
    shown = ", ".join(f"{a} {balances[a].total.normalize():f}" for a in relevant if a in balances)
    return LiveCheck(
        "venue_keys", "ok",
        f"keys accepted; {shown or 'no allowlisted assets held'} ({len(balances)} assets total)",
    )  # fmt: skip


def _stops(venue: BinanceVenue, symbol: str) -> LiveCheck:
    try:
        types = venue.stop_types(symbol)
    except (VenueError, KeyError) as exc:
        return LiveCheck(f"stop:{symbol}", "fail", f"market rules unavailable: {exc}")
    if not types:
        return LiveCheck(f"stop:{symbol}", "warn", "no native stop type; stop guardian protects it")
    return LiveCheck(f"stop:{symbol}", "ok", "native stop: " + ", ".join(sorted(types)))
