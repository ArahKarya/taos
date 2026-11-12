"""Review U4/U5 L2: `ui.promotion` / `GET promotion` tidak bisa dipakai untuk membebani daemon.

Daemon: cache per kunci (paper/script/baselines) dengan batas ukuran, dan paling banyak satu
evaluasi penuh per kunci per jendela. Dashboard: pembatas laju per peer pada `GET promotion`.
"""

from typing import Any

import pytest

from taos.promotion.actions import READ_CACHE_MAX
from taos.webactions.schema import RATE_LIMITS
from tests.integration.dashboard.u5_env import PAPER, rig

PROMOTION_READS = RATE_LIMITS["promotion_read"][0]


def test_alternating_keys_reuse_the_cache_and_the_cache_is_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rig() as r:
        actions = r.web.promotion
        assert actions is not None
        calls: list[object] = []
        real = actions._evaluate  # pyright: ignore[reportPrivateUsage]

        def counting(request: Any) -> Any:
            calls.append(request)
            return real(request)

        monkeypatch.setattr(actions, "_evaluate", counting)
        for _round in range(3):  # a, b, a, b, ... dalam satu jendela: 2 evaluasi saja
            actions.read({"paper_profile": PAPER})
            actions.read({"paper_profile": "other-paper"})
        assert len(calls) == 2
        for n in range(40):
            actions.read({"paper_profile": f"p{n}"})
        assert len(actions._cache) <= READ_CACHE_MAX  # pyright: ignore[reportPrivateUsage]


def test_get_promotion_is_rate_limited_per_peer() -> None:
    with rig() as r:
        codes = [r.get("promotion").status_code for _ in range(PROMOTION_READS + 1)]
    assert codes[:PROMOTION_READS] == [200] * PROMOTION_READS
    assert codes[-1] == 429
