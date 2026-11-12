"""Saluran `rss` (B53, FR-TOOL-06): baca feed RSS 2.0 / Atom publik dari host yang di-allowlist.

Mati secara default; operator menambah host secara eksplisit di `research.rss.allowed_hosts`.
XML diparse dengan `safe_xml` (tanpa DTD/entitas), ukuran dan jumlah item dibatasi config, HTML
dibuang, dan setiap item ditandai untrusted. Hanya baca (R18).
"""

from collections.abc import Mapping
from email.utils import parsedate_to_datetime

from taos.config.schema import FeedChannelConfig
from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import Call
from taos.research.envelope import Item, iso_from_text
from taos.research.errors import ResearchError
from taos.research.feeds import (
    TITLE_LIMIT,
    FeedSettings,
    clean_text,
    fetch_feed,
    item_limit,
    safe_link,
)
from taos.research.safe_xml import Node, parse_xml

ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8"


def rss_channel(config: FeedChannelConfig) -> Channel:
    settings = FeedSettings("rss", config, ACCEPT)

    def read(args: Mapping[str, object], call: Call) -> list[Item]:
        response = fetch_feed(args, call, settings)
        return feed_items(parse_xml(response.body), item_limit(args, config))

    action = Action(
        "read",
        "Read the latest items of a curated RSS/Atom feed (operator-allowlisted hosts only).",
        (
            Param("url", "https URL of the feed on an allowlisted host", required=True),
            Param(
                "limit",
                "Max items",
                type="integer",
                default=config.max_items,
                maximum=config.max_items,
            ),
        ),
        (("feed", read),),
        timeout_s=float(config.timeout_s),
    )
    return Channel(
        "rss",
        "Curated public RSS/Atom feeds (news, exchange announcements)",
        "optional",
        (action,),
        cache_ttl_s=300,
        limits=(
            "Reads only feeds on research.rss.allowed_hosts over https; titles and summaries only, "
            f"at most {config.max_items} items and {config.max_bytes} bytes per feed."
        ),
    )


def feed_items(root: Node, limit: int) -> list[Item]:
    if root.tag == "rss":
        channel = root.find("channel")
        entries = channel.all("item") if channel is not None else ()
        return [_rss_item(e) for e in entries[:limit]]
    if root.tag == "feed":
        return [_atom_item(e) for e in root.all("entry")[:limit]]
    if root.tag == "rdf":  # RSS 1.0: item bersaudara dengan channel
        return [_rss_item(e) for e in root.all("item")[:limit]]
    raise ResearchError("upstream_error", f"not an RSS or Atom feed (root <{root.tag}>)")


def _rss_item(node: Node) -> Item:
    return Item(
        clean_text(node.child_text("title"), TITLE_LIMIT),
        safe_link(node.child_text("link")),
        clean_text(node.child_text("creator", "author"), TITLE_LIMIT),
        _rfc822(node.child_text("pubdate", "date")),
        clean_text(node.child_text("description", "encoded")),
        {"coverage": "feed-item", "id": clean_text(node.child_text("guid"), TITLE_LIMIT)},
    )


def _atom_item(node: Node) -> Item:
    author = node.find("author")
    return Item(
        clean_text(node.child_text("title"), TITLE_LIMIT),
        safe_link(_atom_link(node)),
        clean_text(author.child_text("name"), TITLE_LIMIT) if author is not None else None,
        iso_from_text(node.child_text("published", "updated")),
        clean_text(node.child_text("summary", "content")),
        {"coverage": "feed-item", "id": clean_text(node.child_text("id"), TITLE_LIMIT)},
    )


def _atom_link(node: Node) -> str:
    links = node.all("link")
    chosen = next((link for link in links if link.attrs.get("rel", "alternate") == "alternate"),
                  None)  # fmt: skip
    return chosen.attrs.get("href", "") if chosen is not None else ""


def _rfc822(value: str) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return iso_from_text(value)  # sebagian feed memakai ISO-8601 di pubDate
    return iso_from_text(parsed.isoformat())
