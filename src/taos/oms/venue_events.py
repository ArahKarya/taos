"""Event venue di luar fill, diterapkan bersama fill menurut waktu oleh `Oms.sync`.

Perps (F6): funding dan likuidasi (`perp_events`). On-chain (B56): fee transaksi yang mendarat
gagal (`tx_fees`). Keduanya idempoten per id event, jadi boleh dilaporkan venue berulang kali.
"""

from datetime import datetime

from taos.oms.journal import OmsJournal
from taos.oms.perp_events import apply_perp_event, fetch_perp_events
from taos.oms.tx_fees import apply_tx_fee, fetch_tx_fees
from taos.venues.base import PerpEvent, TxFeeEvent

VenueEvent = PerpEvent | TxFeeEvent


def fetch_venue_events(journal: OmsJournal, venue: object, name: str) -> list[VenueEvent]:
    return [*fetch_perp_events(journal, venue, name), *fetch_tx_fees(journal, venue, name)]


def apply_venue_event(journal: OmsJournal, event: VenueEvent, *, now: datetime) -> bool:
    if isinstance(event, PerpEvent):
        return apply_perp_event(journal, event)
    return apply_tx_fee(journal, event, now=now)
