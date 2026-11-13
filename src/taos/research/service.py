"""Perakitan toolset riset dari profil: registri saluran berurutan dan layanan dispatch (R1).

Web didaftarkan terakhir karena menjadi penangkap semua URL.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets
from taos.research.channel import Channel
from taos.research.channels.browser import browser_channel
from taos.research.channels.calendar import calendar_channel
from taos.research.channels.github import github_channel
from taos.research.channels.rss import rss_channel
from taos.research.channels.web import web_channel
from taos.research.channels.youtube import youtube_channel
from taos.research.dispatch import CallBudget, ResearchService, ServiceDeps
from taos.research.fetch import Fetcher
from taos.research.guard import QueryGuard, SensitiveSource
from taos.research.state import HealthState

STATE_FILE = "research_state.json"


def build_channels(config: TaosConfig) -> tuple[Channel, ...]:
    research = config.research
    # Feed RSS, kalender makro (B53), dan browser (B65) hanya ada bila operator menyalakannya.
    feeds = (
        *((rss_channel(research.rss),) if research.rss.enabled else ()),
        *((calendar_channel(research.calendar),) if research.calendar.enabled else ()),
        *((browser_channel(research.browser),) if research.browser.enabled else ()),
    )
    return (
        github_channel(),
        youtube_channel(),
        *feeds,
        web_channel(search_enabled=research.web_search),
    )


def _nothing() -> tuple[str, ...]:
    return ()


def build_service(  # noqa: PLR0913 - perakitan, semua keyword-only
    paths: ProfilePaths,
    config: TaosConfig,
    secrets: Secrets,
    *,
    sensitive: SensitiveSource = _nothing,
    fetcher: Fetcher | None = None,
    channels: tuple[Channel, ...] | None = None,
    wall: Callable[[], datetime] | None = None,
) -> ResearchService:
    research = config.research
    secret_values = tuple(secrets.get(name) for name in sorted(secrets.available()))
    deps = ServiceDeps(
        fetcher=fetcher or Fetcher(),
        secrets=secrets,
        state=HealthState(paths.root / STATE_FILE),
        guard=QueryGuard(secrets=secret_values, sensitive=sensitive),
        budget=CallBudget(research.max_calls, research.window_minutes * 60),
    )
    if wall is not None:
        deps = replace(deps, wall=wall)
    return ResearchService(channels or build_channels(config), deps)
