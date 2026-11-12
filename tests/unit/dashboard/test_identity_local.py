"""Review U3 L2: peer lokal (loopback / alamat socket sendiri) tidak pernah `can_act`."""

import pytest

from taos.dashboard.identity import IdentityPolicy, PrivsepCache, is_local_peer, resolve_actor
from taos.tailnet.whois import TailnetIdentity, WhoisCache

LOGIN = "alice@example.com"
UNSPECIFIED = ".".join("0" * 4)  # peer, bukan alamat bind


def _policy() -> IdentityPolicy:
    def lookup(_peer: str, _port: int) -> TailnetIdentity:
        return TailnetIdentity(LOGIN, None, "pi", None, ())

    return IdentityPolicy(
        operators=(LOGIN,), whois=WhoisCache(lookup),
        privsep=PrivsepCache(("demo",), check=lambda _n: None),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("peer", "local", "expected"),
    [("127.0.0.1", None, True), ("127.9.9.9", "100.64.0.1", True), ("::1", None, True),
     ("::ffff:127.0.0.1", None, True), ("100.64.0.1", "100.64.0.1", True),
     ("::ffff:100.64.0.1", "100.64.0.1", True), ("not-an-ip", None, True),
     (UNSPECIFIED, None, True), ("100.64.0.2", "100.64.0.1", False),
     ("100.64.0.2", None, False)],
)  # fmt: skip
def test_is_local_peer(peer: str, local: str | None, expected: bool) -> None:
    assert is_local_peer(peer, local) is expected


@pytest.mark.parametrize(
    ("peer", "local"), [("127.0.0.1", "127.0.0.1"), ("100.64.0.1", "100.64.0.1")]
)
def test_local_peer_never_acts_even_as_operator(peer: str, local: str) -> None:
    actor = resolve_actor(_policy(), tailnet=True, peer=peer, port=1, local=local, write=True)

    assert (actor.can_act, actor.reason, actor.identity) == (False, "local_peer", None)


def test_remote_operator_still_acts() -> None:
    actor = resolve_actor(_policy(), tailnet=True, peer="100.64.0.2", port=1, local="100.64.0.1")

    assert (actor.can_act, actor.reason) == (True, None)
