"""Perakitan klien Hyperliquid (CCXT), verifikasi API wallet, dan pemeriksaan live (F6L-2).

Keputusan operator: testnet dulu (B37), tanda tangan oleh API wallet/agent yang disetujui akun
utama (B38). Agent wallet bisa trading tetapi tidak bisa withdraw, jadi startup memastikan kunci
di `.env` memang agent akun itu (FR-VEN-06) dan BUKAN kunci akun utama. Private key utama tidak
pernah diminta.

Kunci hanya lewat `taos.config.secrets` dan tidak pernah masuk pesan error: setiap kegagalan
mengurai kunci dilaporkan dengan nama variabelnya saja, tanpa exception asal (`from None`).
Modul ini tidak bergantung pada adapter `venues/hyperliquid.py`; semua yang ia tanyakan lewat
endpoint publik `info` yang bisa disuntikkan (`PostInfo`), sehingga test tidak butuh jaringan.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from typing import cast

import ccxt  # pyright: ignore[reportMissingTypeStubs]
import httpx
from ccxt.base.exchange import Exchange  # pyright: ignore[reportMissingTypeStubs]

from taos.config.schema import VenueConfig
from taos.config.secrets import MissingSecretError, Secrets
from taos.config.validate import HYPERLIQUID
from taos.marketdata.hyperliquid_public import coin_of
from taos.venues.base import VenueError
from taos.venues.binance_setup import LiveCheck

ACCOUNT_ADDRESS = "HYPERLIQUID_ACCOUNT_ADDRESS"
API_WALLET_KEY = "HYPERLIQUID_API_WALLET_KEY"
HL_TESTNET_URL = "https://api.hyperliquid-testnet.xyz"
HL_MAINNET_URL = "https://api.hyperliquid.xyz"
INFO_TIMEOUT_S = 10.0
_TOO_MANY = HTTPStatus.TOO_MANY_REQUESTS
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_KEY = re.compile(r"(?:0x)?[0-9a-fA-F]{64}")
_SECP256K1_ORDER = int("FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141", 16)
_APPROVE_HINT = (
    "approve it as an API wallet of the account (app.hyperliquid-testnet.xyz -> API), or set"
    " withdraw_permission_acknowledged: true if you have checked it yourself"
)

Json = dict[str, object]
PostInfo = Callable[[Json], object]


@dataclass(frozen=True)
class AgentStatus:
    """Hasil verifikasi API wallet. `verified=False` = tidak terbukti (bukan pasti berbahaya)."""

    verified: bool
    detail: str


def is_hyperliquid(config: VenueConfig) -> bool:
    return config.type == "ccxt" and config.exchange == HYPERLIQUID


def info_url(config: VenueConfig) -> str:
    """Base URL venue; mainnet ditolak di F6L (B37) sebelum ada permintaan apa pun."""
    if not config.testnet:
        raise VenueError(
            "Hyperliquid mainnet belum didukung (F6L, B37); set testnet: true", transient=False
        )
    return HL_TESTNET_URL


class _NoSideActions(ccxt.hyperliquid):  # pyright: ignore[reportUntypedBaseClass]
    """`ccxt.hyperliquid` tanpa aksi bertanda tangan tersembunyi.

    CCXT memanggil `initialize_client()` di tiap method privat. Di sana ia mencoba
    `approveBuilderFee` ke alamat builder CCXT (pihak ketiga); untuk agent wallet aksi itu gagal
    lalu diulang di setiap panggilan, dan bila berhasil builder ditempel ke setiap order. TAOS
    hanya mengirim aksi yang lewat RiskEngine -> OMS (aturan #2), jadi persetujuan dimatikan:
    `approvedBuilderFee` tetap False sehingga order tidak pernah membawa field builder.
    """

    def handle_builder_fee_approval(self) -> bool:
        return True


def build_client(config: VenueConfig, secrets: Secrets) -> ccxt.hyperliquid:
    url = info_url(config)
    client = _NoSideActions(
        {
            "walletAddress": account_address(secrets),
            "privateKey": _api_wallet_key(secrets),
            "enableRateLimit": True,
            "verbose": False,
            "options": {
                "defaultType": "swap",
                # CCXT bisa mengirim aksi bertanda tangan sendiri (setReferrer, builder fee);
                # TAOS tidak mengirim aksi yang tidak melewati RiskEngine -> OMS.
                "refSet": True,
                "builderFee": False,
            },
        }
    )
    client.set_sandbox_mode(True)
    urls = cast("dict[str, dict[str, str]]", client.urls)  # pyright: ignore[reportUnknownMemberType]
    if urls["api"]["public"] != url:
        raise VenueError("CCXT testnet URL does not match HL_TESTNET_URL", transient=False)
    return client


def account_address(secrets: Secrets) -> str:
    value = _secret(secrets, ACCOUNT_ADDRESS).strip()
    if not _ADDRESS.fullmatch(value):
        raise VenueError(
            f"{ACCOUNT_ADDRESS} must be a 0x-prefixed 20-byte hex address", transient=False
        )
    return value.lower()


def api_wallet_address(secrets: Secrets) -> str:
    """Alamat API wallet, diturunkan dari kuncinya (secp256k1 + keccak lewat CCXT)."""
    key = _api_wallet_key(secrets)
    try:
        derived: str = Exchange.eth_get_address_from_private_key(key)  # pyright: ignore[reportUnknownMemberType]
    except Exception:
        derived = ""
    if not _ADDRESS.fullmatch(derived):
        raise VenueError(f"{API_WALLET_KEY} could not be turned into an address", transient=False)
    return derived.lower()


def _api_wallet_key(secrets: Secrets) -> str:
    key = _secret(secrets, API_WALLET_KEY).strip()
    scalar = int(key.removeprefix("0x"), 16) if _KEY.fullmatch(key) else 0
    if not 0 < scalar < _SECP256K1_ORDER:
        raise VenueError(
            f"{API_WALLET_KEY} must be a 32-byte hex private key (64 hex digits, optional 0x)",
            transient=False,
        )
    return key if key.startswith("0x") else "0x" + key


def _secret(secrets: Secrets, name: str) -> str:
    try:
        return secrets.get(name)
    except MissingSecretError:
        raise VenueError(f"{name} is not set in the profile .env", transient=False) from None


def http_post_info(base_url: str, *, client: httpx.Client | None = None) -> PostInfo:
    """`POST {base_url}/info` dengan angka dibaca sebagai `Decimal` (aturan #3)."""
    http = client or httpx.Client(timeout=INFO_TIMEOUT_S, trust_env=False)
    url = base_url.rstrip("/") + "/info"

    def post(body: Json) -> object:
        try:
            response = http.post(
                url,
                content=json.dumps(body, separators=(",", ":")),
                headers={"Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise VenueError(f"Hyperliquid info unreachable ({type(exc).__name__})",
                             transient=True) from None  # fmt: skip
        status = response.status_code
        if status != HTTPStatus.OK:
            transient = status >= HTTPStatus.INTERNAL_SERVER_ERROR or status == _TOO_MANY
            raise VenueError(f"Hyperliquid info answered HTTP {status}", transient=transient)
        try:
            return cast("object", json.loads(response.text, parse_float=Decimal))
        except ValueError:
            raise VenueError("Hyperliquid info returned invalid JSON", transient=True) from None

    return post


def info_poster(config: VenueConfig) -> PostInfo:
    """Pabrik `PostInfo` default untuk venue ini (dipakai doctor dan runtime)."""
    return http_post_info(info_url(config))


# --- verifikasi API wallet (FR-VEN-06, B38) -----------------------------------------------


def verify_agent_wallet(
    account: str, agent: str, post_info: PostInfo, *, now: datetime
) -> AgentStatus:
    """Kunci akun utama = pasti bisa withdraw -> selalu ditolak (raise), seperti Binance."""
    account, agent = account.lower(), agent.lower()
    if agent == account:
        raise VenueError(
            f"{API_WALLET_KEY} is the main account's key, which can withdraw funds; create an"
            " API wallet for the account and put that wallet's key in .env instead",
            transient=False,
        )
    try:
        listed = _listed_agent(post_info, account, agent, now)
        if listed is not None:
            return listed
        return _role_agent(post_info, account, agent)
    except Exception as exc:
        return AgentStatus(
            False, f"could not verify API wallet {agent} ({type(exc).__name__}); {_APPROVE_HINT}"
        )


def _listed_agent(
    post_info: PostInfo, account: str, agent: str, now: datetime
) -> AgentStatus | None:
    rows = post_info({"type": "extraAgents", "user": account})
    if not isinstance(rows, list):
        raise TypeError("extraAgents is not a list")
    for row in cast("list[object]", rows):
        entry = cast("Json", row) if isinstance(row, dict) else {}
        if str(entry.get("address", "")).lower() != agent:
            continue
        until = datetime.fromtimestamp(int(str(entry.get("validUntil"))) / 1000, UTC)
        if until <= now:
            return AgentStatus(False, f"API wallet {agent} expired on {until:%Y-%m-%d}; "
                                      f"{_APPROVE_HINT}")  # fmt: skip
        return AgentStatus(
            True, f"API wallet {agent} is an approved agent (valid until {until:%Y-%m-%d})"
        )
    return None


def _role_agent(post_info: PostInfo, account: str, agent: str) -> AgentStatus:
    # Agent tanpa nama tidak selalu ada di extraAgents; userRole menyebut akun pemiliknya.
    role = post_info({"type": "userRole", "user": agent})
    body = cast("Json", role) if isinstance(role, dict) else {}
    data = body.get("data")
    owner = str(cast("Json", data).get("user", "")).lower() if isinstance(data, dict) else ""
    if body.get("role") == "agent" and owner == account:
        return AgentStatus(True, f"API wallet {agent} is an approved agent of the account")
    return AgentStatus(
        False,
        f"API wallet {agent} is not an approved API wallet of the account"
        f" (role: {body.get('role', 'unknown')}); {_APPROVE_HINT}",
    )


def ensure_agent_wallet(
    config: VenueConfig, secrets: Secrets, post_info: PostInfo, *, now: datetime | None = None
) -> str:
    """Tolak start bila API wallet tak terbukti agent akun; tanpa bukti butuh konfirmasi."""
    status = verify_agent_wallet(
        account_address(secrets), api_wallet_address(secrets), post_info,
        now=now or datetime.now(UTC),
    )  # fmt: skip
    if status.verified:
        return status.detail
    if config.withdraw_permission_acknowledged:
        return f"{status.detail} -- operator acknowledged in config"
    raise VenueError(status.detail, transient=False)


def wallet_check(secrets: Secrets) -> LiveCheck:
    """Pemeriksaan offline: rahasia ada, terbaca, dan kunci bukan milik akun utama."""
    try:
        account, agent = account_address(secrets), api_wallet_address(secrets)
    except VenueError as exc:
        return LiveCheck("api_wallet", "fail", str(exc))
    if account == agent:
        return LiveCheck("api_wallet", "fail", f"{API_WALLET_KEY} is the main account's key; "
                                               "use an API wallet key")  # fmt: skip
    return LiveCheck(
        "api_wallet", "ok",
        f"{ACCOUNT_ADDRESS} and {API_WALLET_KEY} present; API wallet {agent} differs from the"
        " account (agent registration is checked with --live)",
    )  # fmt: skip


# --- pemeriksaan live (`taos doctor --live`) ----------------------------------------------


def live_checks(
    config: VenueConfig,
    secrets: Secrets,
    post_info: PostInfo,
    symbols: tuple[str, ...],
    *,
    now: datetime | None = None,
) -> list[LiveCheck]:
    """Konektivitas, aset allowlist di `meta`, ringkasan akun, dan registrasi agent."""
    try:
        url = info_url(config)
    except VenueError as exc:
        return [LiveCheck("network", "fail", str(exc))]
    try:
        universe = _universe(post_info({"type": "meta"}))
    except Exception as exc:
        return [LiveCheck("venue_connectivity", "fail",
                          f"cannot read {url}/info meta ({type(exc).__name__})")]  # fmt: skip
    checks = [LiveCheck("venue_connectivity", "ok", f"{url}/info reachable (testnet)")]
    checks.extend(_asset(universe, symbol) for symbol in symbols)
    checks.append(_account(secrets, post_info))
    checks.append(_agent(config, secrets, post_info, now))
    return checks


def _universe(meta: object) -> dict[str, Json]:
    rows = cast("Json", meta)["universe"] if isinstance(meta, dict) else None
    if not isinstance(rows, list):
        raise TypeError("meta.universe is not a list")
    assets = [cast("Json", r) for r in cast("list[object]", rows) if isinstance(r, dict)]
    return {str(asset.get("name")): asset for asset in assets}


def _asset(universe: dict[str, Json], symbol: str) -> LiveCheck:
    name = f"asset:{symbol}"
    try:
        coin = coin_of(symbol)
    except ValueError as exc:
        return LiveCheck(name, "fail", str(exc))
    asset = universe.get(coin)
    if asset is None:
        return LiveCheck(name, "fail", f"{coin} is not listed on Hyperliquid perps")
    if asset.get("isDelisted") is True:
        return LiveCheck(name, "fail", f"{coin} is delisted on Hyperliquid")
    return LiveCheck(name, "ok", f"{coin}: szDecimals {asset.get('szDecimals')}, "
                                 f"max leverage {asset.get('maxLeverage')}")  # fmt: skip


def _account(secrets: Secrets, post_info: PostInfo) -> LiveCheck:
    try:
        state = post_info({"type": "clearinghouseState", "user": account_address(secrets)})
        body = cast("Json", state) if isinstance(state, dict) else {}
        summary = cast("Json", body["marginSummary"])
        value = _decimal(summary["accountValue"])
        free = _decimal(body["withdrawable"])
    except Exception as exc:
        return LiveCheck("account", "fail", f"account summary unreadable ({type(exc).__name__})")
    detail = f"account value {_plain(value)} USDC, withdrawable {_plain(free)} USDC"
    if value <= 0:
        return LiveCheck("account", "warn", f"{detail}; fund the testnet account with USDC")
    return LiveCheck("account", "ok", detail)


def _agent(
    config: VenueConfig, secrets: Secrets, post_info: PostInfo, now: datetime | None
) -> LiveCheck:
    try:
        return LiveCheck("agent_wallet", "ok", ensure_agent_wallet(config, secrets, post_info,
                                                                   now=now))  # fmt: skip
    except VenueError as exc:
        return LiveCheck("agent_wallet", "fail", str(exc))


def _decimal(value: object) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("not a decimal") from None
    if not parsed.is_finite():
        raise ValueError("not finite")
    return parsed


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"
