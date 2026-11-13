"""`GET /api/v1/profiles/{p}/autopilot` (A1 §5, B66): status, kuota hari ini, 50 keputusan terbaru.

Hanya baca: state.db `mode=ro` lewat `open_db`, bentuk dari `taos.autopilot.view` (sama dengan
`taos autopilot status --json`). Teks bebas (alasan, detail) disensor ulang (`safe_text`).
"""

from typing import cast

from taos.autopilot.view import autopilot_view
from taos.dashboard.api_journal import Result
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import safe_text

_TEXT = ("reason", "detail")


def autopilot(ctx: ProfileContext) -> Result:
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        data = autopilot_view(conn, ctx.name, ctx.config.autopilot, ctx.now)
    data["reason"] = safe_text(data["reason"])
    decisions = cast("list[dict[str, object]]", data["decisions"])
    data["decisions"] = [{**d, **{k: safe_text(d[k]) for k in _TEXT}} for d in decisions]
    return data, {}
