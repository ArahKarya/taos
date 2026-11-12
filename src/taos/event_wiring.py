"""Perakitan sumber sinyal `event` (B52) untuk `taos run`.

Hanya dibangun bila ada strategi aktif dengan sinyal `event`. Tanpa kunci LLM atau `.env` profil,
penyedia tetap dibuat tanpa model: sumber nonaktif dan strategi tidak masuk (fail-closed), tetapi
trading lain dan keluar posisi tetap berjalan. Kanal riset `rss`/`calendar` diambil dari config
(mati secara default, B53); budget LLM harian (NFR-11) diperiksa sebelum setiap klasifikasi.
"""

import logging
from collections.abc import Callable
from contextlib import ExitStack

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.journal import db
from taos.llm.client import LlmClient
from taos.llm.types import ModelClient
from taos.llm_budget import budget_reason
from taos.oms.costs import LlmCostLedger
from taos.oms.oms import Oms
from taos.research.service import build_service
from taos.skills.event_feed import EventClassifier
from taos.skills.event_store import EventStore
from taos.skills.loader import Strategy
from taos.skills.schema import EventSignal

_log = logging.getLogger("taos.events")
AUX_TASK = "event"


def uses_events(strategies: tuple[Strategy, ...]) -> bool:
    return any(isinstance(s, EventSignal) for st in strategies for s in st.spec.signals)


def build_event_source(  # noqa: PLR0913 - titik perakitan, semua keyword-only
    paths: ProfilePaths,
    config: TaosConfig,
    stack: ExitStack,
    *,
    oms: Oms,
    strategies: tuple[Strategy, ...],
    model: ModelClient | None,
    write: Callable[[str], None],
) -> EventClassifier | None:
    if not uses_events(strategies):
        return None
    secrets = _secrets(paths)
    if model is None and secrets is not None:
        try:
            model = LlmClient.from_config(config, secrets)
        except SecretsError:
            model = None
    if model is None:
        write("Event signals are inactive: no LLM key; strategies with events will not enter.")
    conn = db.open_database(paths.state_db, "state")
    stack.callback(conn.close)
    research = build_service(paths, config, secrets or Secrets({}))
    aux = config.llm.aux.get(AUX_TASK) or config.llm.aux.get("summarize") or config.llm.model
    return EventClassifier(
        store=EventStore(conn),
        research=research,
        model=model,
        aux_model=aux,
        budget=lambda: budget_reason(oms, config),
        ledger=LlmCostLedger.for_oms(oms),
    )


def _secrets(paths: ProfilePaths) -> Secrets | None:
    try:
        return load_secrets(paths.env)
    except SecretsError as exc:
        _log.warning("event source without profile secrets: %s", exc)
        return None
