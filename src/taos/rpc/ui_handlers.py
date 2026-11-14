"""Registry handler socket UI `rpc-ui.sock` (U3, B60): allowlist tetap untuk dashboard.

Dashboard berjalan sebagai user unix lain dan hanya bisa menyambung ke socket ini. Isinya:
bacaan U1 (`market`, `candles`), bacaan regime pasar (`regime`), cincin aktivitas Monitor
Live (`activity`), `ui.hello`, dan satu pintu aksi U3 (`ui.action`, plus
`ui.refusal` yang hanya mencatat penolakan), plus `ui.config` (U4a: hash config berjalan +
boolean rahasia, tanpa nilai). Tidak ada `kill`/`panic`/`resume`/`reconcile` mentah. Perubahan
config/kunci (U4a, B61) hanya lewat aksi operator `ui.action` yang divalidasi ulang daemon
(identitas dari config-nya sendiri, konfirmasi, idempotensi, delay pelonggaran). Edit dan
aktivasi strategi (U4b, B62) juga hanyalah nama aksi di `ui.action` (dry-run aktivasi).
U5 (B63): `ui.promotion` hanya MEMBACA checklist promosi; promosi mode sendiri hanya lewat
`ui.action` (dan menulis `mode` lewat penulis setelan U4a).
"""

from collections.abc import Callable, Mapping

import taos
from taos.rpc.handlers import DaemonControl

Handler = Callable[[dict[str, object]], object]
READ_METHODS = ("market", "candles", "activity", "regime")
UI_METHODS = frozenset({
    "market", "candles", "activity", "regime", "ui.hello", "ui.action", "ui.refusal", "ui.config",
    "ui.promotion",
})  # fmt: skip
# Dari layanan aksi: pintu aksi, catatan penolakan, (U4a) bacaan hash/boolean rahasia, dan
# (U5, B63) checklist promosi hanya-baca; promosi sendiri lewat `ui.action`.
ACTION_HANDLERS = frozenset({"ui.action", "ui.refusal", "ui.config", "ui.promotion"})


def ui_handlers(
    control: DaemonControl,
    actions: Mapping[str, Handler] | None = None,
    info: Callable[[], dict[str, object]] | None = None,
) -> dict[str, Handler]:
    """`actions`: `ui.action`/`ui.refusal` dari layanan aksi (None = daemon tanpa aksi web)."""
    registry: dict[str, Handler] = {name: getattr(control, name) for name in READ_METHODS}
    extra = dict(actions or {})
    unknown = set(extra) - ACTION_HANDLERS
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
