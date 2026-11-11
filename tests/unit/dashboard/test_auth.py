"""Token, sesi, dan batas percobaan gagal dashboard (#135)."""

from taos.dashboard.auth import Authenticator

TOKENS = {"a": "token-aaaaaaaaaaaaaaaaaaaaaaaa", "b": "token-bbbbbbbbbbbbbbbbbbbbbbbb"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _auth(clock: Clock, **kwargs: int) -> Authenticator:
    return Authenticator(TOKENS, clock=clock, **kwargs)


def test_token_unlocks_matching_profiles_only() -> None:
    auth = _auth(Clock())

    assert auth.check_token(TOKENS["a"], "1.1.1.1").profiles == ("a",)
    assert auth.check_token(TOKENS["b"], "1.1.1.1").profiles == ("b",)


def test_shared_token_unlocks_all_profiles_with_it() -> None:
    shared = "same-token-xxxxxxxxxxxxxxxxxxx"
    auth = Authenticator({"a": shared, "b": shared})

    assert auth.check_token("same-token-xxxxxxxxxxxxxxxxxxx", "c").profiles == ("a", "b")


def test_wrong_or_blank_token_fails() -> None:
    auth = _auth(Clock())

    assert auth.check_token("nope", "c").profiles == ()
    assert auth.check_token("", "c").profiles == ()


def test_session_round_trip_and_expiry() -> None:
    clock = Clock()
    auth = _auth(clock, session_ttl_s=60)
    session = auth.new_session(("a",))

    assert auth.check_session(session) == ("a",)
    clock.now += 61
    assert auth.check_session(session) == ()
    assert auth.check_session("forged") == ()


def test_failures_block_client_until_window_passes() -> None:
    clock = Clock()
    auth = _auth(clock, max_failures=2, window_s=30)
    auth.check_token("bad", "c")
    auth.check_token("bad", "c")

    assert auth.blocked("c")
    assert not auth.blocked("other-client")
    clock.now += 31
    assert not auth.blocked("c")


def test_session_store_is_bounded() -> None:
    auth = _auth(Clock(), max_sessions=2)
    first = auth.new_session(("a",))
    auth.new_session(("a",))
    auth.new_session(("a",))

    assert auth.check_session(first) == ()


def test_failure_store_is_bounded_lru() -> None:
    auth = _auth(Clock(), max_failures=1, max_clients=2)
    for client in ("10.0.0.1", "10.0.0.2", "10.0.0.3"):
        auth.record_failure(client)

    assert not auth.blocked("10.0.0.1")  # tergusur paling lama
    assert auth.blocked("10.0.0.3")


def test_ipv6_clients_are_keyed_by_64_prefix() -> None:
    auth = _auth(Clock(), max_failures=2)
    auth.record_failure("2001:db8:1:2::1")
    auth.record_failure("2001:db8:1:2::abcd")

    assert auth.blocked("2001:db8:1:2:ffff::9")
    assert not auth.blocked("2001:db8:1:3::1")
    assert not auth.blocked("10.0.0.1")
