"""B65 §4: langkah sesi divalidasi ketat; `follow` hanya menerima indeks dari snapshot terakhir."""

import pytest

from taos.research.browser.hosts import AddressGuard, UrlPolicy, parse_allowlist
from taos.research.browser.session import run_steps
from taos.research.browser.snapshot import Link, Snapshot
from taos.research.browser.steps import MAX_STEPS, STEPS_SCHEMA, Step, parse_steps
from taos.research.errors import ResearchError

POLICY = UrlPolicy(
    parse_allowlist(["www.binance.com"]),
    AddressGuard(lambda _h: ["93.184.216.34"]),
)


class FakeDriver:
    def __init__(self, pages: dict[str, Snapshot]) -> None:
        self.pages = pages
        self.current = ""
        self.log: list[tuple[str, str]] = []

    def navigate(self, url: str) -> None:
        self.log.append(("navigate", url))
        self.current = url

    def scroll(self, direction: str) -> None:
        self.log.append(("scroll", direction))

    def snapshot(self) -> Snapshot:
        self.log.append(("snapshot", self.current))
        return self.pages[self.current]


HOME = "https://www.binance.com/en/support/announcement"
NEXT = "https://www.binance.com/en/support/announcement?page=2"
PAGES = {
    HOME: Snapshot(
        "Announcements", HOME, "list",
        (Link(1, "Next page", NEXT, False), Link(2, "Twitter", "https://twitter.com/b", True)),
    ),
    NEXT: Snapshot("Page 2", NEXT, "more", ()),
}  # fmt: skip


# --- parser langkah -------------------------------------------------------------------------


def test_steps_parse_into_typed_steps() -> None:
    steps = parse_steps(
        [{"action": "open", "url": HOME}, {"action": "scroll", "direction": "down"},
         {"action": "follow", "n": "1"}]
    )  # fmt: skip

    assert steps == (Step("open", url=HOME), Step("scroll", direction="down"),
                     Step("follow", n=1))  # fmt: skip


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "open https://x",
        [{"action": "type", "text": "hi"}],
        [{"action": "open"}],
        [{"action": "open", "url": HOME, "selector": "#x"}],
        [{"action": "scroll", "direction": "left"}],
        [{"action": "follow", "n": 0}],
        [{"action": "follow", "n": True}],
        [{"action": "follow", "n": 1.5}],
        [{"action": "follow", "n": "1; alert(1)"}],
        [{"action": "follow", "url": HOME}],
        [{"action": "eval", "script": "document.cookie"}],
        [{"action": "open", "url": HOME}] * (MAX_STEPS + 1),
        ["open"],
    ],
)
def test_bad_steps_are_invalid_input(raw: object) -> None:
    with pytest.raises(ResearchError) as caught:
        parse_steps(raw)

    assert caught.value.code == "invalid_input"


def test_schema_only_knows_the_three_read_only_actions() -> None:
    items = STEPS_SCHEMA["items"]
    assert isinstance(items, dict)
    action = items["properties"]["action"]  # type: ignore[index]
    assert action["enum"] == ["open", "scroll", "follow"]  # type: ignore[index]
    assert STEPS_SCHEMA["maxItems"] == MAX_STEPS == 6


# --- menjalankan sesi -----------------------------------------------------------------------


def test_open_scroll_follow_yield_one_item_per_step() -> None:
    driver = FakeDriver(PAGES)
    steps = parse_steps(
        [{"action": "open", "url": HOME}, {"action": "scroll", "direction": "down"},
         {"action": "follow", "n": 1}]
    )  # fmt: skip

    items = run_steps(steps, driver, POLICY, text_limit=10_000)

    assert [i.raw["action"] for i in items] == ["open", "scroll", "follow"]
    assert driver.log == [("navigate", HOME), ("snapshot", HOME), ("scroll", "down"),
                          ("snapshot", HOME), ("navigate", NEXT), ("snapshot", NEXT)]  # fmt: skip
    assert items[2].url == NEXT


def test_follow_out_of_range_is_invalid_input_and_navigates_nowhere() -> None:
    driver = FakeDriver(PAGES)
    steps = parse_steps([{"action": "open", "url": HOME}, {"action": "follow", "n": 3}])

    with pytest.raises(ResearchError, match="out of range") as caught:
        run_steps(steps, driver, POLICY, text_limit=1000)

    assert caught.value.code == "invalid_input"
    assert [entry for entry in driver.log if entry[0] == "navigate"] == [("navigate", HOME)]


def test_follow_to_blocked_host_is_refused_before_navigation() -> None:
    driver = FakeDriver(PAGES)
    steps = parse_steps([{"action": "open", "url": HOME}, {"action": "follow", "n": 2}])

    with pytest.raises(ResearchError, match="blocked host"):
        run_steps(steps, driver, POLICY, text_limit=1000)

    assert ("navigate", "https://twitter.com/b") not in driver.log


def test_follow_revalidates_even_if_the_snapshot_flag_says_allowed() -> None:
    # Tanda `blocked` di snapshot hanya untuk tampilan; keputusan tetap dari kebijakan.
    sneaky = {HOME: Snapshot("x", HOME, "", (Link(1, "x", "https://evil.test/", False),))}
    driver = FakeDriver(sneaky)
    steps = parse_steps([{"action": "open", "url": HOME}, {"action": "follow", "n": 1}])

    with pytest.raises(ResearchError, match="blocked host"):
        run_steps(steps, driver, POLICY, text_limit=1000)
    assert ("navigate", "https://evil.test/") not in driver.log


def test_follow_or_scroll_before_any_open_is_invalid() -> None:
    for first in ({"action": "follow", "n": 1}, {"action": "scroll", "direction": "up"}):
        with pytest.raises(ResearchError, match="open"):
            run_steps(parse_steps([first]), FakeDriver(PAGES), POLICY, text_limit=1000)


def test_open_outside_allowlist_is_blocked_host_before_navigation() -> None:
    driver = FakeDriver(PAGES)

    with pytest.raises(ResearchError, match="blocked host"):
        run_steps(parse_steps([{"action": "open", "url": "https://twitter.com/b"}]), driver,
                  POLICY, text_limit=1000)  # fmt: skip
    assert driver.log == []


def test_page_that_ends_up_off_allowlist_is_blocked() -> None:
    # Mis. redirect sisi klien yang lolos: URL akhir snapshot juga diperiksa.
    moved = {HOME: Snapshot("x", "https://evil.test/landing", "", ())}

    with pytest.raises(ResearchError, match="blocked host"):
        run_steps(parse_steps([{"action": "open", "url": HOME}]), FakeDriver(moved), POLICY,
                  text_limit=1000)  # fmt: skip


def test_text_limit_is_shared_across_steps() -> None:
    big = {HOME: Snapshot("x", HOME, "a" * 9000, ())}
    steps = parse_steps(
        [{"action": "open", "url": HOME}, {"action": "scroll", "direction": "down"}]
    )

    items = run_steps(steps, FakeDriver(big), POLICY, text_limit=4000)

    assert all(i.text is not None and "[truncated at 2000 characters]" in i.text for i in items)
