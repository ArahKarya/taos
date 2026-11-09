"""`client_order_id` deterministik (FR-OMS-02): sama untuk intent + peran + nomor yang sama.

Bentuk: `taos-<profil 6>-<intent 12>-<peran><n>`, maksimal 36 karakter (batas Binance).
"""

import hashlib
import re

from taos.domain.types import OrderRole

MAX_LENGTH = 36
_ROLE_CODES: dict[OrderRole, str] = {
    "entry": "e",
    "protective_stop": "s",
    "take_profit": "t",
    "close": "c",
}
_INTENT_ID = re.compile(r"[0-9a-f]{12,}")


def profile_prefix(profile: str) -> str:
    """Awalan `client_order_id` milik profil ini (`taos-<hash 6>-`)."""
    return f"taos-{hashlib.sha256(profile.encode('utf-8')).hexdigest()[:6]}-"


def client_order_id(profile: str, intent_id: str, role: OrderRole, attempt: int = 1) -> str:
    if not _INTENT_ID.fullmatch(intent_id):
        raise ValueError("intent_id must be lowercase hex (>= 12 chars)")
    if not 1 <= attempt <= 99:
        raise ValueError("attempt must be between 1 and 99")
    value = f"{profile_prefix(profile)}{intent_id[:12]}-{_ROLE_CODES[role]}{attempt}"
    assert len(value) <= MAX_LENGTH  # noqa: S101 - dijamin oleh format di atas
    return value
