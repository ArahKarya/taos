"""Registry handler socket UI `rpc-ui.sock` (U3, B60): allowlist tetap untuk dashboard.

Dashboard berjalan sebagai user unix lain dan hanya bisa menyambung ke socket ini. Isinya:
bacaan U1 (`market`, `candles`), `ui.hello`, dan satu pintu aksi U3 (`ui.action`, plus
`ui.refusal` yang hanya mencatat penolakan). Tidak ada `kill`/`panic`/`resume`/`reconcile`
mentah, dan tidak ada metode yang mengubah config, batas risiko, allowlist, kunci, atau
mengaktifkan/mengedit strategi: daemon memvalidasi ulang semua aksi (identitas dari config-nya
sendiri, konfirmasi, idempotensi). U5: `ui.promotion` hanya MEMBACA checklist promosi; promosi
mode sendiri hanya lewat `ui.action`.
"""

from collections.abc import Callable, Mapping

import taos
from taos.rpc.handlers import DaemonControl

Handler = Callable[[dict[str, object]], object]
READ_METHODS = ("market", "candles")
UI_METHODS = frozenset({"market", "candles", "ui.hello", "ui.action", "ui.refusal", "ui.promotion"})
# U5 (B63): `ui.promotion` = checklist promosi (hanya-baca); promosi sendiri lewat `ui.action`.
_EXTRA = frozenset({"ui.action", "ui.refusal", "ui.promotion"})


def ui_handlers(
    control: DaemonControl,
    actions: Mapping[str, Handler] | None = None,
    info: Callable[[], dict[str, object]] | None = None,
) -> dict[str, Handler]:
    """`actions`: `ui.action`/`ui.refusal` dari layanan aksi (None = daemon tanpa aksi web)."""
    registry: dict[str, Handler] = {name: getattr(control, name) for name in READ_METHODS}
    extra = dict(actions or {})
    unknown = set(extra) - _EXTRA
    if unknown:
        raise ValueError(f"not a UI action method: {sorted(unknown)}")
    registry.update(extra)
    methods = sorted(registry)

    def hello(_params: dict[str, object]) -> dict[str, object]:
        extra = info() if info is not None else {}
        return {**extra, "version": taos.__version__, "methods": methods}

    registry["ui.hello"] = hello
    methods.append("ui.hello")
    methods.sort()
    if not set(registry) <= UI_METHODS:  # invarian allowlist, juga di bawah `python -O`
        raise ValueError("UI registry outside the allowlist")
    return registry
