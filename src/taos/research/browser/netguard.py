"""Keputusan penjaga jaringan untuk tiap request yang dijeda domain CDP `Fetch` (B65 §2).

Urutan: metode (hanya GET/HEAD) → dokumen frame utama (allowlist + alamat) → sub-sumber (skema
http/https/data/blob + alamat). Fungsi murni: driver hanya menerjemahkan hasilnya ke
`Fetch.continueRequest` atau `Fetch.failRequest(BlockedByClient)`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from taos.research.browser.hosts import UrlPolicy
from taos.research.errors import ResearchError

READ_METHODS = frozenset({"GET", "HEAD"})


@dataclass(frozen=True)
class Paused:
    request_id: str
    url: str
    method: str
    resource_type: str
    frame_id: str | None
    session_id: str | None


@dataclass(frozen=True)
class MainFrame:
    session_id: str
    frame_id: str


@dataclass(frozen=True)
class Verdict:
    allow: bool
    reason: str = ""
    main_document: bool = False


def is_main_document(paused: Paused, main: MainFrame | None) -> bool:
    if paused.resource_type != "Document":
        return False
    if main is None:
        return True  # frame utama belum diketahui: gagal tertutup
    return paused.session_id == main.session_id and paused.frame_id == main.frame_id


def decide(paused: Paused, policy: UrlPolicy, main: MainFrame | None) -> Verdict:
    main_document = is_main_document(paused, main)
    if paused.method.upper() not in READ_METHODS:
        return Verdict(False, f"method {paused.method} is not allowed (read-only)", main_document)
    try:
        if main_document:
            policy.check_document(paused.url)
        else:
            policy.check_subresource(paused.url)
    except ResearchError as failure:
        return Verdict(False, failure.message, main_document)
    return Verdict(True, "", main_document)


def paused_from_event(event: Mapping[str, object]) -> Paused | None:
    params = event.get("params")
    if not isinstance(params, dict):
        return None
    data = cast("dict[str, object]", params)
    request = data.get("request")
    request_id = data.get("requestId")
    if not isinstance(request, dict) or not isinstance(request_id, str):
        return None
    req = cast("dict[str, object]", request)
    url, method = req.get("url"), req.get("method")
    if not isinstance(url, str) or not isinstance(method, str):
        return None
    resource = data.get("resourceType")
    frame = data.get("frameId")
    session = event.get("sessionId")
    return Paused(
        request_id, url, method,
        resource if isinstance(resource, str) else "Other",
        frame if isinstance(frame, str) else None,
        session if isinstance(session, str) else None,
    )  # fmt: skip
