"""Info endpoint Hyperliquid tiruan dan kunci sekali pakai untuk test (tanpa jaringan).

Bentuk respons mengikuti `api.hyperliquid-testnet.xyz/info` yang dicek langsung (tanpa kunci):
`extraAgents` -> list {name, address, validUntil(ms)}; `userRole` -> {"role": "agent",
"data": {"user": <akun>}} atau {"role": "user"}; `meta` -> {"universe": [...]};
`clearinghouseState` -> ringkasan margin dengan angka string.
"""

import secrets as token_source
from datetime import UTC, datetime

from ccxt.base.exchange import Exchange  # pyright: ignore[reportMissingTypeStubs]

from taos.config.secrets import Secrets

NOW = datetime(2026, 11, 11, 12, tzinfo=UTC)
LATER_MS = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp() * 1000)
EARLIER_MS = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)

Json = dict[str, object]


def throwaway_key() -> str:
    """Kunci acak baru tiap test: tidak pernah kunci sungguhan, tidak pernah dicetak."""
    return "0x" + token_source.token_hex(32)


def address_of(key: str) -> str:
    derived: str = Exchange.eth_get_address_from_private_key(key)  # pyright: ignore[reportUnknownMemberType]
    return derived.lower()


def key_leaked(key: str, text: str) -> bool:
    """True bila kunci (dengan/tanpa 0x, huruf apa pun) muncul di teks. Hasilnya bool saja,
    sehingga pesan gagal pytest tidak pernah memuat kunci."""
    bare = key.removeprefix("0x").lower()
    return bare in text.lower()


def hl_secrets(account: str, key: str) -> Secrets:
    return Secrets({"HYPERLIQUID_ACCOUNT_ADDRESS": account, "HYPERLIQUID_API_WALLET_KEY": key})


class FakeInfo:
    """`post_info` tiruan: jawaban per `type`, mencatat permintaan, bisa dibuat gagal."""

    def __init__(self, account: str, agent: str, *, registered: bool = True) -> None:
        self.calls: list[Json] = []
        self.fail: set[str] = set()
        self.responses: dict[str, object] = {
            "extraAgents": (
                [{"name": "taos", "address": agent, "validUntil": LATER_MS}] if registered else []
            ),
            "userRole": (
                {"role": "agent", "data": {"user": account}} if registered else {"role": "user"}
            ),
            "meta": {
                "universe": [
                    {"szDecimals": 5, "name": "BTC", "maxLeverage": 40, "marginTableId": 54},
                    {"szDecimals": 4, "name": "ETH", "maxLeverage": 25, "marginTableId": 53},
                    {"szDecimals": 1, "name": "MATIC", "maxLeverage": 50, "isDelisted": True},
                ]
            },
            "clearinghouseState": {
                "marginSummary": {"accountValue": "1451.041001", "totalMarginUsed": "0.0"},
                "withdrawable": "1451.041001",
                "assetPositions": [],
                "time": 1794368373173,
            },
        }

    def __call__(self, body: Json) -> object:
        self.calls.append(body)
        kind = str(body["type"])
        if kind in self.fail:
            raise ConnectionError("network unreachable")
        return self.responses[kind]
