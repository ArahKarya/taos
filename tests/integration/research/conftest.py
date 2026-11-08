"""Layanan riset di atas HTTP tiruan (httpx.MockTransport): test tidak pernah ke jaringan."""

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from taos.config.profile import init_profile, profile_paths
from taos.config.schema import TaosConfig
from taos.config.secrets import Secrets
from taos.research.channels.github import github_channel
from taos.research.channels.web import web_channel
from taos.research.channels.youtube import YouTube, youtube_channel
from taos.research.dispatch import ResearchService
from taos.research.fetch import Fetcher
from taos.research.service import build_service
from tests.research_transport import transport

Handler = Callable[[httpx.Request], httpx.Response]


def make_service(
    handler: Handler,
    *,
    secrets: dict[str, str] | None = None,
    youtube: YouTube | None = None,
    web_search: bool = False,
    sensitive: tuple[str, ...] = (),
) -> ResearchService:
    paths = profile_paths("demo")
    if not paths.config.exists():
        paths = init_profile("demo").paths
    client = httpx.Client(transport=transport(handler), follow_redirects=False)
    fetcher = Fetcher(client=client, resolver=lambda _h: ["93.184.216.34"])
    channels = (
        github_channel(),
        youtube_channel(youtube or YouTube()),
        web_channel(search_enabled=web_search),
    )
    config = TaosConfig.model_validate({"research": {"web_search": web_search}})
    return build_service(
        paths, config, Secrets(secrets or {}), sensitive=lambda: sensitive, fetcher=fetcher,
        channels=channels,
    )  # fmt: skip


@pytest.fixture
def tmp_home(tmp_path: Path) -> Path:
    return tmp_path
