"""Saluran `calendar` (B53, FR-TOOL-06): kalender makro publik dalam ICS atau JSON.

Pertahanan sama dengan `rss`: mati secara default, host persis di `research.calendar.allowed_hosts`,
HTTPS saja (juga di redirect), batas ukuran dan jumlah event, teks dibersihkan, item untrusted.
Hanya event yang belum lewat lebih dari sehari yang dikembalikan, terurut waktu mulai.

ICS: baris dilipat disambung (RFC 5545), escape `\\,` `\\;` `\\n` dibuka, DTSTART UTC (`...Z`) atau
tanggal saja; waktu lokal ber-TZID tidak ditebak (waktu dibiarkan kosong). JSON: daftar objek
(atau `{"events": [...]}`) dengan kunci title/name/event, date/start/time, country, impact,
forecast, previous; baris lain dilewati.
"""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import cast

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

ACCEPT = "text/calendar, application/json;q=0.9"
MAX_LINES = 50_000
MAX_ROWS = 5_000
PAST_GRACE = timedelta(days=1)
_EXTRA_KEYS = ("country", "impact", "forecast", "previous", "actual")
_Event = tuple[datetime | None, Item]
Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def calendar_channel(config: FeedChannelConfig, *, clock: Clock = _utcnow) -> Channel:
    settings = FeedSettings("calendar", config, ACCEPT)

    def read(args: Mapping[str, object], call: Call) -> list[Item]:
        response = fetch_feed(args, call, settings)
        events = parse_calendar(response.body)
        return upcoming(events, clock(), item_limit(args, config))

    action = Action(
        "read",
        "Read upcoming events from a public macro calendar (ICS or JSON) on an allowlisted host.",
        (
            Param("url", "https URL of the calendar on an allowlisted host", required=True),
            Param(
                "limit",
                "Max events",
                type="integer",
                default=config.max_items,
                maximum=config.max_items,
            ),
        ),
        (("calendar", read),),
        timeout_s=float(config.timeout_s),
    )
    return Channel(
        "calendar",
        "Public macro-economic calendar (CPI, FOMC, jobs data)",
        "optional",
        (action,),
        cache_ttl_s=900,
        limits=(
            "Reads only calendars on research.calendar.allowed_hosts over https; event title, "
            f"start time and short details, at most {config.max_items} upcoming events."
        ),
    )


def parse_calendar(body: bytes) -> list[_Event]:
    text = body.decode("utf-8", errors="replace").lstrip("﻿ \t\r\n")
    if text.startswith("BEGIN:VCALENDAR"):
        return _ics_events(text)
    if text.startswith(("[", "{")):
        return _json_events(text)
    raise ResearchError("upstream_error", "not an ICS or JSON calendar")


def upcoming(events: list[_Event], now: datetime, limit: int) -> list[Item]:
    floor = now - PAST_GRACE
    kept = [(start, item) for start, item in events if start is None or start >= floor]
    far = datetime.max.replace(tzinfo=UTC)
    kept.sort(key=lambda pair: pair[0] or far)
    return [item for _start, item in kept[:limit]]


def _ics_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in {" ", "\t"} and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
        if len(lines) > MAX_LINES:
            raise ResearchError("upstream_error", f"calendar has more than {MAX_LINES} lines")
    return lines


def _ics_events(text: str) -> list[_Event]:
    events: list[_Event] = []
    current: dict[str, tuple[str, str]] | None = None
    for line in _ics_lines(text):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT" and current is not None:
            events.append(_ics_event(current))
            current = None
            if len(events) >= MAX_ROWS:
                break
        elif current is not None and ":" in line:
            head, value = line.split(":", 1)
            name, _sep, params = head.partition(";")
            current.setdefault(name.upper(), (params, value))
    return events


def _ics_event(props: dict[str, tuple[str, str]]) -> _Event:
    def value(name: str) -> str:
        return _unescape(props.get(name, ("", ""))[1])

    start = _ics_time(props.get("DTSTART", ("", ""))[1].strip())
    title = clean_text(value("SUMMARY"), TITLE_LIMIT)
    when = start.isoformat() if start is not None else None
    item = Item(
        title, safe_link(value("URL")), None, when, clean_text(value("DESCRIPTION")),
        {"coverage": "calendar-event", "id": clean_text(value("UID"), TITLE_LIMIT)},
    )  # fmt: skip
    return start, item


def _ics_time(raw: str) -> datetime | None:
    try:
        if len(raw) == 16 and raw.endswith("Z"):
            return datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        if len(raw) == 8 and raw.isdigit():
            return datetime.strptime(raw, "%Y%m%d").replace(tzinfo=UTC)
    except ValueError:
        return None
    return None  # waktu lokal ber-TZID: tidak ditebak


def _unescape(value: str) -> str:
    return (
        value.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
        .replace("\\;", ";").replace("\\\\", "\\")
    )  # fmt: skip


def _json_events(text: str) -> list[_Event]:
    try:
        data: object = json.loads(text)
    except ValueError:
        raise ResearchError("upstream_error", "calendar JSON is not readable") from None
    if isinstance(data, dict):
        data = cast("dict[str, object]", data).get("events")
    if not isinstance(data, list):
        raise ResearchError("upstream_error", "calendar JSON must be a list of events")
    rows = cast("list[object]", data)[:MAX_ROWS]
    return [e for e in (_json_event(r) for r in rows) if e is not None]


def _json_event(row: object) -> _Event | None:
    if not isinstance(row, dict):
        return None
    fields = cast("dict[str, object]", row)
    title = _first_text(fields, ("title", "name", "event"))
    if title is None:
        return None
    when = iso_from_text(_first_text(fields, ("date", "start", "time")))
    start = datetime.fromisoformat(when) if when is not None else None
    details = [f"{k}: {v}" for k in _EXTRA_KEYS if (v := _text(fields.get(k)))]
    text = " · ".join(details) or None
    item = Item(
        clean_text(title, TITLE_LIMIT), safe_link(_text(fields.get("url")) or ""), None, when,
        clean_text(text) if text else None, {"coverage": "calendar-event"},
    )  # fmt: skip
    return start, item


def _first_text(fields: dict[str, object], keys: tuple[str, ...]) -> str | None:
    return next((t for k in keys if (t := _text(fields.get(k)))), None)


def _text(value: object) -> str | None:
    return value.strip()[:TITLE_LIMIT] or None if isinstance(value, str) else None
