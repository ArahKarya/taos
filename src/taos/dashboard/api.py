"""Router API v1 (`/api/v1/...`, U1): GET hanya-baca, profil terisolasi per sesi.

Profil yang tidak dikenal dan profil yang tidak boleh dilihat sesi ini dijawab IDENTIK (404
`not_found`): keberadaan profil lain tidak bocor. Semua jawaban lewat envelope `apijson`.
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from taos import __version__
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths
from taos.dashboard import (
    api_activity,
    api_agent,
    api_audit,
    api_autopilot,
    api_candles,
    api_data,
    api_journal,
    api_logs,
    api_overview,
    api_research,
    api_review,
    api_series,
    api_settings,
    api_significance,
    api_state,
    api_strategy,
    api_trades,
    api_u3,
    api_u4,
    api_u5,
)
from taos.dashboard.api_journal import Json, Result
from taos.dashboard.apictx import ProfileContext, ProfileFiles, Query, open_files, open_profile
from taos.dashboard.apijson import API_VERSION, ApiError, dumps, error_body, iso, ok_body
from taos.dashboard.collect import describe_error
from taos.dashboard.identity import Actor
from taos.dashboard.logfile import LogTail

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

_log = logging.getLogger("taos.dashboard")
PREFIX = "/api/v1/"
OVERVIEW_TTL_S = 2.0
NOT_FOUND = ApiError(404, "not_found", "not found")

type Route = Callable[[ProfileContext, "DashboardApp"], Result]
type NestedRoute = Callable[[ProfileContext, str], Result]


def _overview(ctx: ProfileContext, app: "DashboardApp") -> Result:
    return app.overviews.get(ctx.name, lambda: api_overview.overview(ctx, app.daemon)), {}


PROFILE_ROUTES: Mapping[str, Route] = {
    "overview": _overview,
    "equity": lambda ctx, _app: api_series.equity(ctx),
    "positions": lambda ctx, app: api_overview.positions(ctx, app.daemon),
    "orders": lambda ctx, _app: api_journal.orders(ctx),
    "trades": lambda ctx, _app: api_trades.trades(ctx),
    "fills": lambda ctx, _app: api_journal.fills(ctx),
    "decisions": lambda ctx, _app: api_journal.decisions(ctx),
    "strategies": lambda ctx, _app: api_state.strategies(ctx),
    "signals": lambda ctx, _app: api_journal.signals(ctx),
    "jobs": lambda ctx, _app: api_state.jobs(ctx),
    "pipeline": lambda ctx, _app: api_state.pipeline(ctx),
    "llm-costs": lambda ctx, _app: api_series.llm_costs(ctx),
    "risk": lambda ctx, _app: api_series.risk(ctx),
    "candles": lambda ctx, app: api_candles.candles(ctx, app.daemon),
    "kill-switch": lambda ctx, _app: api_journal.kill_events(ctx),
    # U2 (B59)
    "audit": lambda ctx, _app: api_audit.audit(ctx),
    "strategy-errors": lambda ctx, _app: api_strategy.errors(ctx),
    "events": lambda ctx, _app: api_research.events(ctx),
    "research": lambda ctx, _app: api_research.research(ctx),
    # U3 (B60)
    "backtests": lambda ctx, _app: api_u3.backtests(ctx),
    # U5 (B63)
    "promotion": api_u5.promotion,
    # A1 (B66)
    "autopilot": lambda ctx, _app: api_autopilot.autopilot(ctx),
    # Monitor Live: cincin aktivitas daemon (socket UI) + jadwal berikutnya (state.db)
    "activity": lambda ctx, app: api_activity.activity(ctx, app.daemon),
    # Tinjauan operator (hanya baca): ledger trades + regime pasar dari daemon
    "trade-review": lambda ctx, _app: api_review.trade_review(ctx),
}
# Route yang hanya membaca berkas profil (bukan journal): tetap jalan saat trades.db belum
# dimigrasi, justru saat operator paling butuh log.
FILE_ROUTES: Mapping[str, Callable[[ProfileFiles], Result]] = {"logs": api_logs.logs}
# `profiles/{p}/<bagian...>/<arg>`: bagian tetap + satu argumen (nama/id) di akhir.
NESTED_ROUTES: Mapping[tuple[str, ...], NestedRoute] = {
    ("strategies",): api_strategy.detail,
    ("pipeline", "runs"): api_research.pipeline_run,
    ("backtests",): api_u3.backtest,
}
STATIC_NESTED: Mapping[tuple[str, ...], Callable[[ProfileContext], Result]] = {
    ("agent", "sessions"): api_agent.sessions,
    ("agent", "memory"): api_agent.memory,
    ("agent", "memory", "proposals"): api_u3.proposals,
    ("promotion", "history"): api_u5.history,
}


@dataclass
class OverviewCache:
    """Overview per profil di-cache singkat: stream + polling beberapa tab tidak menggandakan
    bacaan journal dan RPC daemon."""

    ttl_s: float = OVERVIEW_TTL_S
    clock: Callable[[], float] = time.monotonic
    _items: dict[str, tuple[float, Json]] = field(default_factory=dict[str, tuple[float, Json]])
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get(self, profile: str, build: Callable[[], Json]) -> Json:
        with self._lock:
            found = self._items.get(profile)
            if found is not None and self.clock() - found[0] < self.ttl_s:
                return found[1]
        value = build()
        with self._lock:
            self._items[profile] = (self.clock(), value)
        return value


@dataclass(frozen=True)
class ApiReply:
    status: int
    body: bytes  # sudah di-encode: kegagalan encode (mis. float) tetap jadi 500 JSON
    headers: tuple[tuple[str, str], ...] = ()


def session_data(  # noqa: PLR0913, PLR0917 - konteks permintaan
    app: "DashboardApp",
    profiles: Sequence[str],
    now: datetime,
    peer: str,
    port: int = 0,
    local: str | None = None,
) -> Json:
    actor = app.actor(peer, port, local=local)
    return {
        "profiles": list(profiles),
        "auth": app.auth_mode,
        "login_required": not app.tailnet,
        "peer": peer,
        "server_version": __version__,
        "api_version": API_VERSION,
        "server_time": iso(now),
        "tls": app.tls is not None,
        "tls_status": app.tls.health() if app.tls is not None else None,
        "stream": {
            "interval_s": app.stream.interval_s,
            "heartbeat_s": app.stream.heartbeat_s,
            "max_duration_s": app.stream.max_duration_s,
        },
        "poll_interval_s": app.refresh_s,
        # U3 (B60): identitas whois (mode tailnet) dan hak aksi tulis.
        "identity": actor.json(),
        "can_act": actor.can_act,
        "act_reason": actor.reason,
    }


def _profile_item(name: str) -> Json:
    try:
        config = load_config(profile_paths(name).config)
    except (ConfigError, ProfileError, OSError) as exc:
        return {
            "name": name,
            "mode": None,
            "base_currency": None,
            "venues": [],
            "available": False,
            "error": describe_error(exc),
        }
    return {
        "name": name,
        "mode": config.mode,
        "base_currency": config.base_currency,
        "venues": sorted(config.venues),
        "available": True,
        "error": None,
    }


def visible(app: "DashboardApp", profiles: Sequence[str]) -> list[str]:
    """Profil sesi ini, dalam urutan server, hanya yang dilayani server ini."""
    return [p for p in app.profiles if p in profiles]


def _resolve(route: tuple[str, ...]) -> Callable[[ProfileContext, "DashboardApp"], Result]:
    if len(route) == 1 and route[0] in PROFILE_ROUTES:
        return PROFILE_ROUTES[route[0]]
    if len(route) == 3 and route[0] == "strategies" and route[2] == "significance":  # Q1 (B64)
        name = route[1]
        return lambda ctx, app: api_significance.significance(ctx, app, name)
    static = STATIC_NESTED.get(route)
    if static is not None:
        return lambda ctx, _app: static(ctx)
    nested = NESTED_ROUTES.get(route[:-1]) if len(route) > 1 else None
    if nested is not None:
        arg = route[len(route) - 1]
        return lambda ctx, _app: nested(ctx, arg)
    raise NOT_FOUND


def profile_result(
    app: "DashboardApp", name: str, route: str | tuple[str, ...], query: Query, now: datetime
) -> Result:
    parts = (route,) if isinstance(route, str) else route
    files = FILE_ROUTES.get(parts[0]) if len(parts) == 1 else None
    if files is not None:
        return files(open_files(name, now=now, query=query))
    if parts == ("data", "coverage"):  # Data Hub: hanya baca parquet lokal, tanpa daemon/jaringan
        return api_data.coverage(open_files(name, now=now, query=query))
    if parts == ("regime",):  # hanya bertanya ke daemon: tidak butuh trades.db atau config
        return api_review.regime(open_files(name, now=now, query=query), app.daemon)
    if api_u4.is_u4_route(parts):  # U4b (B62): editor strategi
        with open_profile(name, now=now, query=query, timeout_s=app.collect.timeout_s) as ctx:
            return api_u4.route(ctx, parts)
    handler = _resolve(parts)
    with open_profile(name, now=now, query=query, timeout_s=app.collect.timeout_s) as ctx:
        return handler(ctx, app)


def _dispatch(  # noqa: PLR0913, PLR0917 - konteks permintaan
    app: "DashboardApp",
    parts: list[str],
    query: Query,
    allowed: list[str],
    peer: str,
    port: int,
    local: str | None = None,
) -> ApiReply:
    now = app.clock()
    if parts == ["session"]:
        data = session_data(app, allowed, now, peer, port, local)
        return ApiReply(200, dumps(ok_body(data, now=now)))
    if parts == ["profiles"]:
        items = [_profile_item(p) for p in allowed]
        extra = {"limit": len(items), "next_cursor": None}
        return ApiReply(200, dumps(ok_body(items, now=now, extra=extra)))
    if 3 <= len(parts) <= 6 and parts[0] == "profiles":
        if parts[1] not in allowed:
            raise NOT_FOUND  # sama persis dengan profil yang tidak ada
        route = tuple(parts[2:])
        if route[0] in ACTOR_ROUTES:
            actor = app.actor(peer, port, local=local)
            data, meta = actor_result(app, parts[1], route, query, now, actor)
        else:
            if route == ("promotion",):
                _limit_promotion_reads(app, peer)
            elif route == ("regime",):
                _limit_regime_reads(app, peer)
            elif len(route) == 3 and route[0] == "strategies" and route[2] == "significance":
                _limit_significance_reads(app, peer)
            data, meta = profile_result(app, parts[1], route, query, now)
        return ApiReply(200, dumps(ok_body(data, now=now, extra=meta)))
    raise NOT_FOUND


def _limit_promotion_reads(app: "DashboardApp", peer: str) -> None:
    """Review L2: tiap `GET promotion` bisa memicu evaluasi penuh di daemon -> dibatasi per peer."""
    retry = app.limiter.allow(f"promotion-read:{peer}", "promotion_read")
    if retry is not None:
        raise ApiError(429, "rate_limited", "too many promotion checklist reads",
                       (("Retry-After", str(retry)),))  # fmt: skip


def _limit_regime_reads(app: "DashboardApp", peer: str) -> None:
    """Tiap kunci cache baru = daemon mengambil candle dari bursa untuk semua simbol allowlist."""
    retry = app.limiter.allow(f"regime-read:{peer}", "regime_read")
    if retry is not None:
        raise ApiError(429, "rate_limited", "too many regime reads",
                       (("Retry-After", str(retry)),))  # fmt: skip


def _limit_significance_reads(app: "DashboardApp", peer: str) -> None:
    """Review M4: tiap kunci cache baru (atau hasil tak lengkap) = Monte Carlo penuh."""
    retry = app.limiter.allow(f"significance-read:{peer}", "significance_read")
    if retry is not None:
        raise ApiError(429, "rate_limited", "too many edge-vs-random reads",
                       (("Retry-After", str(retry)),))  # fmt: skip


# U3: route yang bergantung pada identitas peminta (kemampuan aksi, chat milik login sendiri).
ACTOR_ROUTES = frozenset({"actions", "chat", "settings", "secrets"})


def actor_result(  # noqa: PLR0913, PLR0917 - konteks permintaan
    app: "DashboardApp",
    name: str,
    route: tuple[str, ...],
    query: Query,
    now: datetime,
    actor: Actor,
) -> Result:
    if route == ("actions",):
        return api_u3.capabilities(app, name, actor)
    if route == ("settings",):  # U4a (B61): config (0640) + state.db + `ui.config` daemon
        return api_settings.settings(app, name, now)
    if route == ("secrets",):
        return api_settings.secrets_status(app, name)
    if route[:2] != ("chat", "turns") or len(route) > 3:
        raise NOT_FOUND
    turn = route[2] if len(route) == 3 else None
    with open_profile(name, now=now, query=query, timeout_s=app.collect.timeout_s) as ctx:
        if turn is None:
            return api_u3.chat_turns(ctx, actor)
        return api_u3.chat_turn(ctx, actor, turn)


def stream_log_tail(
    app: "DashboardApp", query: Mapping[str, Sequence[str]], profiles: Sequence[str]
) -> tuple[str, LogTail] | None:
    """`/stream?logs=<p>` (U2): divalidasi SEBELUM stream dibuka; profil tak terlihat = 404."""
    found = query.get("logs")
    if not found:
        return None
    name = found[0]
    if name not in visible(app, profiles):
        raise NOT_FOUND
    files = open_files(name, now=app.clock(), query=Query(query))
    return name, LogTail.start(files.paths.logs, api_logs.log_filter(files.query))


def stream_activity(
    app: "DashboardApp", query: Mapping[str, Sequence[str]], profiles: Sequence[str]
) -> str | None:
    """`/stream?activity=<p>` (Monitor Live): profil tak terlihat = 404 SEBELUM stream dibuka."""
    found = query.get("activity")
    if not found:
        return None
    if found[0] not in visible(app, profiles):
        raise NOT_FOUND
    return found[0]


def handle_get(  # noqa: PLR0913 - konteks permintaan, peer/port keyword-only
    app: "DashboardApp",
    path: str,
    query: Mapping[str, Sequence[str]],
    profiles: Sequence[str],
    *,
    peer: str,
    port: int = 0,
    local: str | None = None,
) -> ApiReply:
    parts = [p for p in path[len(PREFIX) :].split("/") if p]
    try:
        return _dispatch(app, parts, Query(query), visible(app, profiles), peer, port, local)
    except ApiError as exc:
        return ApiReply(exc.status, dumps(error_body(exc)), exc.headers)
    except Exception:
        _log.exception("dashboard api failed for %s", "/".join(parts[:3]))
        error = ApiError(500, "internal", "internal error; see the log")
        return ApiReply(500, dumps(error_body(error)))
