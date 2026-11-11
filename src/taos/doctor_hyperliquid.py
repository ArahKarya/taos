"""`taos doctor` untuk venue Hyperliquid (F6L-2): rahasia dan API wallet, lalu cek live.

Offline: kedua rahasia ada, terbaca, dan kunci API wallet bukan kunci akun utama (tanpa jaringan).
`--live`: konektivitas `info`, aset allowlist, ringkasan akun, dan registrasi agent (FR-VEN-06).
Yang dicetak hanya nama rahasia dan alamat API wallet (publik), tidak pernah nilai kunci.
"""

from collections.abc import Callable

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.doctor_types import CheckResult
from taos.venues.base import VenueError
from taos.venues.binance_setup import LiveCheck
from taos.venues.hyperliquid_setup import (
    ACCOUNT_ADDRESS,
    API_WALLET_KEY,
    PostInfo,
    is_hyperliquid,
    live_checks,
    wallet_check,
)

InfoFactory = Callable[[VenueConfig], PostInfo]
_NEEDED = frozenset({ACCOUNT_ADDRESS, API_WALLET_KEY})


def hyperliquid_venues(config: TaosConfig) -> dict[str, VenueConfig]:
    return {name: venue for name, venue in config.venues.items() if is_hyperliquid(venue)}


def check_hyperliquid_offline(paths: ProfilePaths, config: TaosConfig | None) -> list[CheckResult]:
    venues = hyperliquid_venues(config) if config is not None else {}
    if not venues:
        return []
    secrets = _secrets(paths)
    if secrets is None or not secrets.available() >= _NEEDED:
        # Rahasia yang hilang/`.env` rusak sudah dilaporkan pemeriksaan `secrets`.
        return []
    return [_result(name, wallet_check(secrets), paths) for name in venues]


def check_hyperliquid_live(
    paths: ProfilePaths, config: TaosConfig, info_factory: InfoFactory
) -> list[CheckResult]:
    venues = hyperliquid_venues(config)
    if not venues:
        return []
    try:
        secrets = load_secrets(paths.env)
    except SecretsError as exc:
        return [CheckResult("hyperliquid_live", "fail", str(exc))]
    results: list[CheckResult] = []
    for name, venue in venues.items():
        missing = sorted(_NEEDED - secrets.available())
        if missing:
            results.append(CheckResult(f"{name}:keys", "fail", f"missing {', '.join(missing)}",
                                       f"add them to {paths.env}"))  # fmt: skip
            continue
        label = f"{name}{' (testnet)' if venue.testnet else ''}"
        symbols = tuple(config.risk.allowlist.get(name, ()))
        try:
            post_info = info_factory(venue)
        except VenueError as exc:
            results.append(CheckResult(f"{label}:network", "fail", str(exc)))
            continue
        for check in live_checks(venue, secrets, post_info, symbols):
            results.append(CheckResult(f"{label}:{check.name}", check.status, check.detail))
    return results


def _secrets(paths: ProfilePaths) -> Secrets | None:
    try:
        return load_secrets(paths.env)
    except SecretsError:
        return None


def _result(name: str, check: LiveCheck, paths: ProfilePaths) -> CheckResult:
    fix = f"fix {API_WALLET_KEY} / {ACCOUNT_ADDRESS} in {paths.env}"
    return CheckResult(f"{name}:{check.name}", check.status, check.detail, fix)
