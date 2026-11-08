"""Tiruan REST Binance spot: bentuk JSON seperti API asli (angka sebagai string), tanpa jaringan."""

from collections.abc import Mapping
from decimal import Decimal

import ccxt

D = Decimal
SIGNED_URL = "https://api.binance.com/api/v3/order?signature=abcdef0123456789&apiKey=KEYKEY"


def exchange_info(symbol: str, order_types: tuple[str, ...]) -> dict[str, object]:
    return {
        "symbols": [
            {
                "symbol": symbol,
                "status": "TRADING",
                "orderTypes": list(order_types),
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001000", "minQty": "0.00001000"},
                    {"filterType": "NOTIONAL", "minNotional": "5.00000000"},
                ],
            }
        ]
    }


class FakeBinance:
    def __init__(
        self,
        *,
        price: str = "100.00",
        order_types: tuple[str, ...] = ("LIMIT", "MARKET", "STOP_LOSS_LIMIT", "LIMIT_MAKER"),
        usdt: str = "1000",
    ) -> None:
        self.price = D(price)
        self.order_types = order_types
        self.balances = {"USDT": D(usdt), "BTC": D(0)}
        self.orders: dict[str, dict[str, object]] = {}
        self.trades: list[dict[str, object]] = []
        self.posted: list[Mapping[str, object]] = []
        self.next_id = 1000
        self.fail_next: Exception | None = None
        self.withdrawals: bool | None = False
        self.skew_ms = 0
        self.trade_calls = 0
        self.resyncs = 0
        import time  # noqa: PLC0415

        self.now_ms = int(time.time() * 1000) - 60_000

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            error, self.fail_next = self.fail_next, None
            raise error

    # --- publik ----------------------------------------------------------------------------

    def public_get_exchangeinfo(self, params: Mapping[str, object]) -> object:
        self._maybe_fail()
        return exchange_info(str(params["symbol"]), self.order_types)

    def public_get_time(self, params: Mapping[str, object]) -> object:
        import time  # noqa: PLC0415

        self._maybe_fail()
        return {"serverTime": int(time.time() * 1000) + self.skew_ms}

    # --- akun ------------------------------------------------------------------------------

    def private_get_account(self, params: Mapping[str, object]) -> object:
        self._maybe_fail()
        return {"balances": [{"asset": a, "free": f"{v:f}", "locked": "0.00000000"}
                             for a, v in self.balances.items()]}  # fmt: skip

    def sapi_get_account_apirestrictions(self, params: Mapping[str, object]) -> object:
        if self.withdrawals is None:
            raise ccxt.NotSupported("binance sapi is not available on the testnet")
        self._maybe_fail()
        return {"enableWithdrawals": self.withdrawals, "enableSpotAndMarginTrading": True}

    # --- order -----------------------------------------------------------------------------

    def private_post_order(self, params: Mapping[str, object]) -> object:
        self._maybe_fail()
        self.posted.append(dict(params))
        cid = str(params["newClientOrderId"])
        # Seperti Binance asli: id ganda hanya ditolak bila order lama masih terbuka.
        if cid in self.orders and self.orders[cid]["status"] == "NEW":
            raise ccxt.InvalidOrder('binance {"code":-2010,"msg":"Duplicate order sent."}')
        qty = D(str(params["quantity"]))
        if params["side"] == "BUY" and qty * self.price > self.balances["USDT"]:
            raise ccxt.InsufficientFunds(
                f'binance {SIGNED_URL} {{"code":-2010,"msg":"Account has insufficient balance."}}'
            )
        self.next_id += 1
        order: dict[str, object] = {
            "symbol": params["symbol"], "orderId": self.next_id, "clientOrderId": cid,
            "side": params["side"], "type": params["type"], "origQty": f"{qty:f}",
            "executedQty": "0.00000000", "status": "NEW",
            "price": str(params.get("price", "0.00000000")),
            "stopPrice": str(params.get("stopPrice", "0.00000000")),
        }  # fmt: skip
        self.orders[cid] = order
        if params["type"] == "MARKET":
            self._fill(order, self.price)
        return {"orderId": order["orderId"], "clientOrderId": cid, "status": order["status"]}

    def _fill(self, order: dict[str, object], price: Decimal) -> None:
        qty = D(str(order["origQty"]))
        buy = order["side"] == "BUY"
        commission = qty * D("0.001") if buy else qty * price * D("0.001")
        self.balances["USDT"] += -qty * price if buy else qty * price - commission
        self.balances["BTC"] += qty - commission if buy else -qty
        order.update(status="FILLED", executedQty=f"{qty:f}")
        self.trades.append({
            "symbol": order["symbol"], "id": len(self.trades) + 1, "orderId": order["orderId"],
            "price": f"{price:f}", "qty": f"{qty:f}", "commission": f"{commission:f}",
            "commissionAsset": "BTC" if buy else "USDT",
            "time": self.now_ms + len(self.trades),
            "isBuyer": buy,
        })  # fmt: skip

    def trigger_stops(self, price: str) -> None:
        self.price = D(price)
        for order in self.orders.values():
            is_stop = order["status"] == "NEW" and str(order["type"]).startswith("STOP_LOSS")
            if is_stop and self.price <= D(str(order["stopPrice"])):
                self._fill(order, self.price)

    def private_delete_order(self, params: Mapping[str, object]) -> object:
        order = self.orders.get(str(params["origClientOrderId"]))
        if order is None or order["status"] != "NEW":
            raise ccxt.OrderNotFound('binance {"code":-2011,"msg":"Unknown order sent."}')
        order["status"] = "CANCELED"
        return {"orderId": order["orderId"], "status": "CANCELED"}

    def private_get_order(self, params: Mapping[str, object]) -> object:
        self._maybe_fail()
        if "origClientOrderId" in params:
            order = self.orders.get(str(params["origClientOrderId"]))
        else:
            order = next((o for o in self.orders.values()
                          if str(o["orderId"]) == str(params["orderId"])), None)  # fmt: skip
        if order is None or order["symbol"] != params["symbol"]:
            raise ccxt.OrderNotFound('binance {"code":-2013,"msg":"Order does not exist."}')
        return dict(order)

    def private_get_openorders(self, params: Mapping[str, object]) -> object:
        return [dict(o) for o in self.orders.values()
                if o["status"] == "NEW" and o["symbol"] == params["symbol"]]  # fmt: skip

    def private_get_mytrades(self, params: Mapping[str, object]) -> object:
        self._maybe_fail()
        if "fromId" in params:
            from_id = int(str(params["fromId"]))
            symbol = params["symbol"]
            rows = [
                t for t in self.trades if t["symbol"] == symbol and int(str(t["id"])) >= from_id
            ]
            return rows[: int(str(params.get("limit", "500")))]
        start = int(str(params.get("startTime", "0")))
        end = int(str(params.get("endTime", str(2**62))))
        limit = int(str(params.get("limit", "500")))
        self.trade_calls += 1
        rows = [
            t
            for t in self.trades
            if t["symbol"] == params["symbol"] and start <= int(str(t["time"])) <= end
        ]
        return rows[:limit]

    def load_time_difference(self) -> object:
        self.resyncs += 1
        return 0
