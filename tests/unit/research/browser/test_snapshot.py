"""B65 \u00a73: snapshot dari skrip statis TAOS dan tabel tautan bernomor untuk model."""

import json
from collections.abc import Mapping, Sequence

from taos.research.browser.hosts import parse_allowlist
from taos.research.browser.snapshot import (
    MAX_LINK_TEXT,
    MAX_LINKS,
    SCROLL_SCRIPTS,
    SNAPSHOT_SCRIPT,
    Link,
    Snapshot,
    parse_snapshot,
    render_table,
    snapshot_item,
)

ALLOW = parse_allowlist(["www.binance.com"])


def _raw(links: Sequence[Mapping[str, object]], **extra: object) -> str:
    return json.dumps(
        {
            "title": "Announcements",
            "url": "https://www.binance.com/en/support/announcement",
            "text": "Binance will list XYZ\nTrading opens 10:00 UTC",
            "links": links,
            **extra,
        }
    )


def test_links_are_numbered_from_one_and_marked_when_host_is_blocked() -> None:
    snapshot = parse_snapshot(
        _raw(
            [
                {"text": "Pengumuman listing baru", "href": "https://www.binance.com/en/a/1"},
                {"text": "Twitter", "href": "https://twitter.com/binance"},
            ]
        ),
        ALLOW,
    )

    assert snapshot.links == (
        Link(1, "Pengumuman listing baru", "https://www.binance.com/en/a/1", blocked=False),
        Link(2, "Twitter", "https://twitter.com/binance", blocked=True),
    )


def test_table_rendering_matches_the_contract_shape() -> None:
    links = (
        Link(1, "Pengumuman listing baru", "https://www.binance.com/en/support/a", False),
        Link(2, "Halaman berikutnya", "https://www.binance.com/en/support/a?page=2", False),
        Link(3, "Twitter", "https://twitter.com/binance", True),
    )

    assert render_table(links) == (
        "[1] link  Pengumuman listing baru  → www.binance.com/en/support/a\n"
        "[2] link  Halaman berikutnya       → www.binance.com/en/support/a?page=2\n"
        "[3] link  Twitter                  → twitter.com/binance (blocked host)"
    )


def test_empty_table_says_so() -> None:
    assert render_table(()) == "(no links)"


def test_non_http_links_are_dropped_and_numbering_stays_dense() -> None:
    snapshot = parse_snapshot(
        _raw(
            [
                {"text": "js", "href": "javascript:alert(1)"},
                {"text": "mail", "href": "mailto:a@b.c"},
                {"text": "ok", "href": "https://www.binance.com/x"},
                {"text": "creds", "href": "https://u:p@www.binance.com/"},
                {"text": 5, "href": "https://www.binance.com/y"},
            ]
        ),
        ALLOW,
    )

    assert [(link.n, link.text) for link in snapshot.links] == [(1, "ok")]


def test_link_text_and_count_are_capped() -> None:
    many = [{"text": "x" * 500, "href": f"https://www.binance.com/{i}"} for i in range(200)]

    snapshot = parse_snapshot(_raw(many), ALLOW)

    assert len(snapshot.links) == MAX_LINKS == 80
    assert all(len(link.text) <= MAX_LINK_TEXT for link in snapshot.links)


def test_control_and_bidi_characters_are_removed_from_text_and_links() -> None:
    snapshot = parse_snapshot(
        _raw(
            [{"text": "go\u202eevil\x00", "href": "https://www.binance.com/x"}],
            text="hello\u200b \x07world",
        ),
        ALLOW,
    )

    assert snapshot.text == "hello world"
    assert snapshot.links[0].text == "goevil"


def test_unreadable_snapshot_is_an_empty_page_not_a_crash() -> None:
    for raw in ("not json", "[]", json.dumps({"links": "x"}), "null"):
        snapshot = parse_snapshot(raw, ALLOW)

        assert snapshot.links == ()


def test_item_is_untrusted_page_text_plus_table_and_truncated() -> None:
    snapshot = Snapshot(
        "T", "https://www.binance.com/", "a" * 5000,
        (Link(1, "next", "https://www.binance.com/2", False),),
    )  # fmt: skip

    item = snapshot_item(snapshot, text_limit=1000, step=2, action="scroll")

    assert item.title == "T"
    assert item.url == "https://www.binance.com/"
    assert item.text is not None
    assert "[truncated at 1000 characters]" in item.text
    assert item.text.endswith("[1] link  next  → www.binance.com/2")
    assert item.raw["coverage"] == "rendered-page"
    assert item.raw["step"] == 2
    assert item.raw["action"] == "scroll"
    assert item.raw["links"] == 1


def test_scripts_are_constant_strings_owned_by_taos() -> None:
    assert isinstance(SNAPSHOT_SCRIPT, str)
    assert "JSON.stringify" in SNAPSHOT_SCRIPT
    assert set(SCROLL_SCRIPTS) == {"down", "up"}
