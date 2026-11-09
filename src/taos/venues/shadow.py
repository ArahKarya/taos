"""Venue mode shadow (PRD 9, F3-2): membaca akun live, tetapi tidak pernah mengirim order.

Saldo, aturan pasar, order terbuka, dan fill diteruskan ke venue live sehingga Risk Engine menilai
intent terhadap akun sungguhan. `place` hanya mencatat order di memori dan melaporkannya
`EXPIRED`; posisi live tidak pernah berubah, jadi shadow menguji keputusan, bukan fill.
"""

import logging
import threading
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from taos.domain.types import Balance, Fill, MarketRules, VenueAck, VenueOrder
from taos.venues.base import OrderRequest, Venue, VenueCapabilities

_log = logging.getLogger("taos.venues")
SHADOW_REASON = "shadow mode: order not sent"


class ShadowVenue:
    def __init__(self, live: Venue) -> None:
        self.name = live.name
        self._live = live
        self._orders: dict[str, VenueOrder] = {}
        self._lock = threading.Lock()

    @property
    def live(self) -> Venue:
        return self._live

    # --- baca: akun sungguhan ---------------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        return self._live.capabilities()

    def market_rules(self, symbol: str) -> MarketRules:
        return self._live.market_rules(symbol)

    def balances(self) -> Mapping[str, Balance]:
        return self._live.balances()

    def is_tradable(self, symbol: str) -> bool:
        return self._live.is_tradable(symbol)

    def open_orders(self) -> tuple[VenueOrder, ...]:
        return self._live.open_orders()

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        return self._live.fetch_fills(since)

    # --- tulis: tidak pernah ke venue -------------------------------------------------------

    def place(self, order: OrderRequest) -> VenueAck:
        shadow = VenueOrder(
            client_order_id=order.client_order_id,
            venue_order_id=f"shadow-{order.client_order_id}",
            symbol=order.symbol,
            side=order.side,
            type=order.type,
            qty=order.qty,
            filled_qty=Decimal(0),
            status="EXPIRED",
            limit_price=order.limit_price,
            trigger_price=order.trigger_price,
            reduce_only=order.reduce_only,
        )
        with self._lock:
            self._orders[order.client_order_id] = shadow
        _log.info("shadow %s %s %s %s: not sent", order.side, order.qty, order.symbol, order.type)
        return VenueAck(order.client_order_id, True, "EXPIRED", shadow.venue_order_id,
                        SHADOW_REASON)  # fmt: skip

    def cancel(self, client_order_id: str) -> VenueAck:
        with self._lock:
            known = client_order_id in self._orders
        if known:
            return VenueAck(client_order_id, False, "EXPIRED", None, SHADOW_REASON)
        # Order sungguhan (dibuat sebelum mode shadow) tidak disentuh dari shadow.
        return VenueAck(client_order_id, False, "VENUE_REJECTED", None, SHADOW_REASON)

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        with self._lock:
            shadow = self._orders.get(client_order_id)
        if shadow is not None:
            return shadow
        return self._live.get_order(client_order_id)
