"""Tiruan klien CCXT Hyperliquid: bentuk payload mengikuti API `info`/`exchange` asli.

Bentuk respons dicocokkan dengan endpoint publik testnet (`meta`, `orderStatus`,
`clearinghouseState`, `userFillsByTime`, `userFunding`, `frontendOpenOrders`): angka finansial
berupa string, waktu/oid/tid berupa int. Tanpa jaringan dan tanpa tanda tangan sungguhan.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import cast

import ccxt

D = Decimal
ACCOUNT = "0x1111111111111111111111111111111111111111"
AGENT = "0x2222222222222222222222222222222222222222"
SECRET = "0x" + "5e" * 32  # private key palsu: tidak boleh muncul di error mana pun
NOW_MS = 1_794_368_000_000

Json = dict[str, object]

UNIVERSE: list[Json] = [
    {"szDecimals": 2, "name": "SOL", "maxLeverage": 10, "marginTableId": 10},
    {"szDecimals": 5, "name": "BTC", "maxLeverage": 40, "marginTableId": 54},
    {"szDecimals": 4, "name": "ETH", "maxLeverage": 25, "marginTableId": 53},
    {"szDecimals": 0, "name": "DOGE", "maxLeverage": 10, "marginTableId": 10},
    {"szDecimals": 1, "name": "OLD", "maxLeverage": 3, "marginTableId": 3, "isDelisted": True},
]


def assert_no_float(value: object) -> None:
    if isinstance(value, float):
        raise AssertionError(f"float in signed payload: {value!r}")
    if isinstance(value, dict):
        for item in cast("dict[str, object]", value).values():
            assert_no_float(item)
    if isinstance(value, list):
        for item in cast("list[object]", value):
            assert_no_float(item)


class FakeHyperliquid:
    def __init__(self) -> None:
        self.privateKey = SECRET
        self.walletAddress = AGENT
        self.mids: dict[str, str] = {"BTC": "75602.5", "ETH": "1979.95", "DOGE": "0.0683275"}
        self.universe = UNIVERSE
        self.orders: dict[str, Json] = {}  # cloid -> {"order": {...}, "status": ...}
        self.fills: list[Json] = []
        self.funding: list[Json] = []
        self.positions: list[Json] = []
        self.withdrawable = "1000.5"
        self.margin_used = "0.0"
        self.actions: list[Json] = []
        self.requests: list[Mapping[str, object]] = []
        self.info_calls: list[Mapping[str, object]] = []
        self.fail: dict[str, Exception] = {}  # tipe action/info -> error sekali pakai
        self.reply: Json | None = None  # status order paksaan (sekali pakai)
        self.lose_reply = False  # order diproses, lalu balasan hilang (timeout)
        # >0: balasan hilang DAN order baru terlihat di orderStatus setelah sekian query
        # (action bertanda tangan yang masih di perjalanan saat timeout).
        self.land_after = 0
        self.pending: dict[str, tuple[int, Json]] = {}
        self.page = {"userFillsByTime": 2000, "userFunding": 500}
        self.nonce = NOW_MS
        self.next_oid = 9000
        self.next_tid = 70000
        self.now_ms = NOW_MS

    # --- primitif CCXT ---------------------------------------------------------------------

    def incrementing_nonce(self) -> int:
        self.nonce += 1
        return self.nonce

    def sign_l1_action(
        self,
        action: object,
        nonce: object,
        vaultAdress: str | None = None,  # noqa: N803
    ) -> object:
        assert_no_float(action)
        assert vaultAdress is None
        return {"r": "0x" + "01" * 32, "s": "0x" + "02" * 32, "v": 27, "nonce": nonce}

    def _maybe_fail(self, kind: str) -> None:
        error = self.fail.pop(kind, None)
        if error is not None:
            raise error

    # --- info ------------------------------------------------------------------------------

    def public_post_info(self, params: Mapping[str, object]) -> object:
        self.info_calls.append(params)
        kind = str(params["type"])
        self._maybe_fail(kind)
        if kind in {"userFillsByTime", "userFunding", "clearinghouseState", "orderStatus",
                    "frontendOpenOrders"}:  # fmt: skip
            assert params["user"] == ACCOUNT  # selalu akun utama, bukan alamat API wallet
        handler = getattr(self, f"_info_{kind}")
        return handler(params)

    def _info_meta(self, params: Mapping[str, object]) -> object:
        return {"universe": self.universe}

    def _info_allMids(self, params: Mapping[str, object]) -> object:  # noqa: N802
        return dict(self.mids)

    def _info_orderStatus(self, params: Mapping[str, object]) -> object:  # noqa: N802
        cloid = str(params["oid"])
        if cloid in self.pending:
            left, entry = self.pending.pop(cloid)
            if left <= 1:
                self.orders[cloid] = entry
            else:
                self.pending[cloid] = (left - 1, entry)
        entry = self.orders.get(cloid)
        if entry is None:
            raise ccxt.OrderNotFound('hyperliquid {"status":"unknownOid"}')
        return {"status": "order", "order": entry}

    def _info_frontendOpenOrders(self, params: Mapping[str, object]) -> object:  # noqa: N802
        return [e["order"] for e in self.orders.values() if e["status"] == "open"]

    def _info_clearinghouseState(self, params: Mapping[str, object]) -> object:  # noqa: N802
        summary = {"accountValue": "1010.5", "totalNtlPos": "0.0", "totalRawUsd": "1010.5",
                   "totalMarginUsed": self.margin_used}  # fmt: skip
        return {
            "marginSummary": summary,
            "crossMarginSummary": summary,
            "crossMaintenanceMarginUsed": "0.0",
            "withdrawable": self.withdrawable,
            "assetPositions": [{"type": "oneWay", "position": p} for p in self.positions],
            "time": self.now_ms,
        }

    def _info_userFillsByTime(self, params: Mapping[str, object]) -> object:  # noqa: N802
        return self._window(self.fills, params, self.page["userFillsByTime"])

    def _info_userFunding(self, params: Mapping[str, object]) -> object:  # noqa: N802
        return self._window(self.funding, params, self.page["userFunding"])

    def _window(self, rows: list[Json], params: Mapping[str, object], page: int) -> object:
        start = cast("int", params["startTime"])
        end = cast("int", params.get("endTime", 10**15))
        inside = [r for r in rows if start <= cast("int", r["time"]) <= end]
        return sorted(inside, key=lambda r: cast("int", r["time"]))[:page]

    # --- exchange --------------------------------------------------------------------------

    def private_post_exchange(self, params: Mapping[str, object]) -> object:
        self.requests.append(params)
        assert "signature" in params
        assert "nonce" in params
        action = cast("Json", params["action"])
        self.actions.append(action)
        kind = str(action["type"])
        self._maybe_fail(kind)
        handler = getattr(self, f"_do_{kind}")
        result = handler(action)
        if self.land_after and kind == "order":
            cloid = str(cast("Json", cast("list[object]", action["orders"])[0]).get("c"))
            self.pending[cloid] = (self.land_after, self.orders.pop(cloid))
            self.land_after = 0
            raise ccxt.RequestTimeout(
                "hyperliquid POST https://api.hyperliquid-testnet.xyz/exchange"
            )
        if self.lose_reply and kind == "order":
            self.lose_reply = False
            raise ccxt.RequestTimeout(
                "hyperliquid POST https://api.hyperliquid-testnet.xyz/exchange"
            )
        return result

    def _do_updateLeverage(self, action: Json) -> object:  # noqa: N802
        return {"status": "ok", "response": {"type": "default"}}

    def _do_scheduleCancel(self, action: Json) -> object:  # noqa: N802
        return {"status": "ok", "response": {"type": "default"}}

    def _do_cancelByCloid(self, action: Json) -> object:  # noqa: N802
        [cancel] = cast("list[Json]", action["cancels"])
        entry = self.orders.get(str(cancel["cloid"]))
        if entry is None or entry["status"] != "open":
            raise ccxt.OrderNotFound(
                'hyperliquid {"status":"ok","response":{"type":"cancel","data":{"statuses":'
                '[{"error":"Order was never placed, already canceled, or filled. asset=1"}]}}}'
            )
        entry["status"] = "canceled"
        return {"status": "ok", "response": {"type": "cancel", "data": {"statuses": ["success"]}}}

    def _do_order(self, action: Json) -> object:
        [wire] = cast("list[Json]", action["orders"])
        if self.reply is not None:
            status, self.reply = self.reply, None
        else:
            status = self._book(wire)
        return {"status": "ok", "response": {"type": "order", "data": {"statuses": [status]}}}

    def _book(self, wire: Json) -> Json:
        coin = str(self.universe[cast("int", wire["a"])]["name"])
        oid = self.next_oid
        self.next_oid += 1
        kind = cast("Json", wire["t"])
        trigger = cast("Json | None", kind.get("trigger"))
        tif = str(cast("Json", kind.get("limit", {})).get("tif", "Gtc"))
        order: Json = {
            "coin": coin, "side": "B" if wire["b"] else "A", "limitPx": wire["p"],
            "sz": wire["s"], "oid": oid, "timestamp": self.now_ms,
            "triggerCondition": "N/A", "isTrigger": trigger is not None,
            "triggerPx": trigger["triggerPx"] if trigger else "0.0", "children": [],
            "isPositionTpsl": False, "reduceOnly": wire["r"],
            "orderType": _order_type(trigger), "origSz": wire["s"], "tif": tif if not trigger
            else None, "cloid": wire.get("c"),
        }  # fmt: skip
        if tif == "Ioc" and trigger is None:
            return self._fill_now(order, wire)
        self.orders[str(wire.get("c"))] = {"order": order, "status": "open",
                                           "statusTimestamp": self.now_ms}  # fmt: skip
        return {"resting": {"oid": oid, "cloid": wire.get("c")}}

    def _fill_now(self, order: Json, wire: Json) -> Json:
        coin = str(order["coin"])
        price = self.mids[coin]
        size = str(wire["s"])
        cloid = cast("str | None", wire.get("c"))
        self.add_fill(coin=coin, px=price, sz=size, side=str(order["side"]),
                      oid=cast("int", order["oid"]), cloid=cloid)  # fmt: skip
        order["sz"] = "0.0"
        self.orders[str(wire.get("c"))] = {"order": order, "status": "filled",
                                           "statusTimestamp": self.now_ms}  # fmt: skip
        return {"filled": {"totalSz": size, "avgPx": price, "oid": order["oid"]}}

    def add_fill(  # noqa: PLR0913 - mencerminkan kolom fill Hyperliquid
        self,
        *,
        coin: str,
        px: str,
        sz: str,
        side: str,
        oid: int,
        cloid: str | None,
        fee: str = "0.034",
        time: int | None = None,
        start: str = "0.0",
        liquidation: Json | None = None,
        tx_hash: str | None = None,
    ) -> Json:
        self.next_tid += 1
        row: Json = {
            "coin": coin, "px": px, "sz": sz, "side": side, "time": time or self.now_ms,
            "startPosition": start, "dir": "Open Long" if side == "B" else "Open Short",
            "closedPnl": "0.0", "hash": tx_hash or f"0x{self.next_tid:064x}", "oid": oid,
            "crossed": True, "fee": fee, "tid": self.next_tid, "cloid": cloid,
            "feeToken": "USDC", "twapId": None,
        }  # fmt: skip
        if liquidation is not None:
            row["liquidation"] = liquidation
        self.fills.append(row)
        return row


def _order_type(trigger: Json | None) -> str:
    if trigger is None:
        return "Limit"
    prefix = "Stop" if trigger["tpsl"] == "sl" else "Take Profit"
    return f"{prefix} {'Market' if trigger['isMarket'] else 'Limit'}"
