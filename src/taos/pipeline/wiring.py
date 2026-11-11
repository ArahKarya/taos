"""Perakitan papan di `taos run`: handler bawaan + `BoardRunner`.

Gagal menyiapkan papan tidak pernah menghentikan trading (sama seperti scheduler). Tanpa kunci
LLM hanya `market_scan` yang dilayani; tugas analis/sintesis menunggu di `ready`.
Pekerja papan tidak pernah memegang toolset trade/memori/delegasi (B49): Delegator yang dirakit
di sini hanya punya `market` dan (bila ada kunci) `research`, dan `AnalystBriefHandler` menolak
Delegator lain.
"""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from datetime import timedelta

from taos.agents.delegate import DelegationLimits
from taos.agents.wiring import build_delegator
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets, SecretsError, load_secrets
from taos.cost_tracking import CostRecordingModel
from taos.gateway.notices import Notice, wanted
from taos.llm.client import LlmClient
from taos.llm.types import ModelClient
from taos.llm_budget import budget_exhausted
from taos.oms.costs import LlmCostLedger
from taos.pipeline.analyst import AnalystBriefHandler
from taos.pipeline.board import CompleteHook
from taos.pipeline.breaker import BreakerPolicy
from taos.pipeline.handlers import Handler, Handlers
from taos.pipeline.notify import proposal_hook
from taos.pipeline.runner import BoardRunner
from taos.pipeline.scan import MarketScan
from taos.pipeline.synthesis import SynthesisHandler
from taos.runtime import TradingRuntime
from taos.tools.builtin.trading_context import TradingContext

_log = logging.getLogger("taos.pipeline")
COST_SESSION = "pipeline"
BOARD_SECRETS = frozenset({"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "BRAVE_API_KEY"})


def serve_board(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    write: Callable[[str], None],
    model: ModelClient | None,
    build: Callable[[], BoardRunner] | None = None,
) -> BoardRunner | None:
    """`build` menggantikan perakitan paper (shadow/live memakai `taos.board_scope`, B57)."""
    if not config.pipeline.enabled:
        return None
    try:
        runner = build() if build is not None else build_runner(paths, config, runtime, model=model)
    except Exception as exc:
        _log.exception("pipeline board could not start")
        write(f"Pipeline board off: {type(exc).__name__} (see logs); trading is unaffected")
        return None
    runner.start()
    stack.callback(runner.close)
    write("Pipeline board on: " + ", ".join(sorted(runner.kinds)))
    return runner


def build_runner(
    paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime, *, model: ModelClient | None
) -> BoardRunner:
    settings = config.pipeline
    handlers = Handlers.of(*board_handlers(paths, config, runtime, model))
    return BoardRunner(
        paths.state_db,
        handlers,
        lease=timedelta(seconds=settings.lease_s),
        workers=settings.workers,
        budget=lambda: budget_exhausted(runtime.oms, config),
        hook=proposal_notifier(config),
        max_run_age=timedelta(hours=settings.max_run_age_h),
        policy=breaker_policy(config),
    )


def breaker_policy(config: TaosConfig) -> BreakerPolicy:
    settings = config.pipeline
    return BreakerPolicy(
        failures=settings.breaker_failures,
        window=timedelta(seconds=settings.breaker_window_s),
        cooldown=timedelta(seconds=settings.breaker_cooldown_s),
    )


def board_handlers(
    paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime, model: ModelClient | None
) -> list[Handler]:
    venue = runtime.venue.name
    symbols = tuple(config.risk.allowlist.get(venue, ()))
    handlers: list[Handler] = [MarketScan(runtime.market, symbols)]
    secrets = board_secrets(paths)
    model = board_model(config, secrets, model)
    if model is None:
        return handlers
    trading = TradingContext(oms=runtime.oms, market=runtime.market, venue=venue, symbols=symbols)
    delegator = build_delegator(
        paths=paths, config=config, secrets=secrets, trading=trading, model=model,
        parent_session_id=COST_SESSION,
        limits=DelegationLimits(iteration_pool=config.pipeline.delegate_iteration_pool),
    )  # fmt: skip
    ledger = LlmCostLedger.for_oms(runtime.oms)
    costed = CostRecordingModel(model, ledger, COST_SESSION, task="pipeline")
    handlers.append(AnalystBriefHandler(delegator))
    handlers.append(SynthesisHandler(costed, budget=lambda: budget_exhausted(runtime.oms, config)))
    return handlers


def board_secrets(paths: ProfilePaths) -> Secrets | None:
    """Hanya kunci LLM + riset: pekerja papan tidak pernah memegang kunci venue/bot (B57)."""
    try:
        return load_secrets(paths.env).only(BOARD_SECRETS)
    except SecretsError:
        return None


def board_model(
    config: TaosConfig, secrets: Secrets | None, model: ModelClient | None
) -> ModelClient | None:
    """Model papan: yang disuntik (test), atau klien dari kunci LLM; None = tugas LLM mati."""
    if model is not None or secrets is None:
        return model
    try:
        return LlmClient.from_config(config, secrets)
    except (SecretsError, KeyError, ValueError) as exc:
        _log.info("board LLM tasks off: %s", type(exc).__name__)
        return None


def proposal_notifier(config: TaosConfig) -> CompleteHook:
    """Usulan sintesis ke operator level `trades`/`all`, diantrikan atomik dengan `complete`."""
    telegram = config.gateway.telegram
    level_ok = wanted(Notice("trades", ""), telegram.notify_level)
    return proposal_hook(telegram.allowed_user_ids if level_ok else ())
