"""U3 (B60): identitas whois di `/api/v1/session` dan aturan `can_act`."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest

from taos.dashboard.identity import PrivsepCache
from taos.tailnet.whois import WhoisCache, socket_lookup
from tests.fake_localapi import FakeLocalApi, fake_localapi, not_local, whois_body
from tests.integration.dashboard.seed import make_profile, seed_journal
from tests.integration.dashboard.test_server import serving

LOGIN = "alice@example.com"


@contextmanager
def tailnet_server(
    api: FakeLocalApi | None,
    *,
    operators: tuple[str, ...] = (LOGIN,),
    nodes: tuple[str, ...] = (),
    privsep: str | None = None,
) -> Iterator[str]:
    whois = WhoisCache(socket_lookup(api.path, owner_uid=os.getuid())) if api is not None else None
    check = PrivsepCache(("demo",), check=lambda _n: privsep)
    with serving(
        ("demo",), auth_mode="tailnet", trust_loopback=True, operators=operators,
        operator_nodes=nodes, whois=whois, privsep=check,
        local_peer=not_local,
    ) as base:  # fmt: skip
        yield base


@pytest.fixture(autouse=True)
def _profile() -> None:
    seed_journal(make_profile("demo", token=None))


def _session(base: str) -> dict[str, object]:
    return httpx.get(f"{base}/api/v1/session").json()["data"]


def test_operator_identity_can_act() -> None:
    with fake_localapi() as api:
        api.set("127.0.0.1", whois_body(LOGIN))
        with tailnet_server(api) as base:
            data = _session(base)

    assert data["can_act"] is True
    assert data["act_reason"] is None
    assert data["identity"] == {
        "login": LOGIN, "display_name": "Alice", "node": "alice-phone",
        "node_id": "nX1yZ2CNTRL", "tags": [], "source": "tailscale_whois",
    }  # fmt: skip
    assert api.requests[0]["addr"].startswith("127.0.0.1:")  # port peer ikut dikirim


@pytest.mark.parametrize(
    ("body", "options", "reason"),
    [
        (whois_body("mallory@example.com"), {}, "not_operator"),
        (whois_body(LOGIN, tags=("tag:ci",)), {}, "tagged_node"),
        (whois_body(LOGIN), {"operators": ()}, "no_operators_configured"),
        (whois_body(LOGIN), {"nodes": ("nOTHERNODE1",)}, "node_not_allowed"),
        (whois_body(LOGIN), {"privsep": "same user"}, "not_privilege_separated"),
    ],
)
def test_refusals(body: dict[str, object], options: dict[str, object], reason: str) -> None:
    with fake_localapi() as api:
        api.set("127.0.0.1", body)
        with tailnet_server(api, **options) as base:  # pyright: ignore[reportArgumentType]
            data = _session(base)

    assert data["can_act"] is False
    assert data["act_reason"] == reason


def test_whois_failure_means_no_identity_but_reads_work() -> None:
    with fake_localapi() as api, tailnet_server(api) as base:  # 404: peer tak dikenal
        data = _session(base)
        positions = httpx.get(f"{base}/api/v1/profiles/demo/positions")

    assert data["identity"] is None
    assert data["can_act"] is False
    assert data["act_reason"] == "identity_unavailable"
    assert positions.status_code == 200


def test_token_mode_never_acts() -> None:
    make_profile("tok")
    with serving(("tok",)) as base:
        data = httpx.get(
            f"{base}/api/v1/session",
            headers={"Authorization": "Bearer dash-token-0123456789-abcdefghij"},
        ).json()["data"]

    assert data["can_act"] is False
    assert data["act_reason"] == "token_mode"
    assert data["identity"] is None


def test_loopback_never_acts_even_with_trust_loopback() -> None:
    """Review U3 L2: tanpa seam test, klien 127.0.0.1 (proses di Pi) = `local_peer`."""
    with fake_localapi() as api:
        api.set("127.0.0.1", whois_body(LOGIN))
        check = PrivsepCache(("demo",), check=lambda _n: None)
        whois = WhoisCache(socket_lookup(api.path, owner_uid=os.getuid()))
        with serving(
            ("demo",), auth_mode="tailnet", trust_loopback=True, operators=(LOGIN,),
            whois=whois, privsep=check,
        ) as base:  # fmt: skip
            data = _session(base)
            refused = httpx.post(f"{base}/api/v1/profiles/demo/actions/kill", json={},
                                 headers={"Origin": base, "X-TAOS-Action": "1"})  # fmt: skip

    assert (data["can_act"], data["act_reason"], data["identity"]) == (False, "local_peer", None)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "local_peer"
    assert api.requests == []  # peer lokal tidak pernah ditanyakan ke whois
