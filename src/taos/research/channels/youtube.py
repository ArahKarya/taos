"""Saluran YouTube (opsional): metadata dan subtitle lewat yt-dlp, tanpa unduh video.

yt-dlp dipasang TANPA ekstra default (ekstra itu menarik mutagen GPL); lihat extra `youtube` di
pyproject. Transkripsi audio (R21) sengaja tidak diadopsi. YouTube sering meminta verifikasi
"bukan bot": itu `blocked`, bukan bukti video perlu login.
"""

import re
from collections.abc import Callable, Mapping
from typing import cast
from urllib.parse import parse_qs, urlsplit

from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import Call
from taos.research.envelope import Item, iso_from_unix, truncate
from taos.research.errors import ResearchError
from taos.research.fetch import check_status
from taos.research.urls import host_matches, normalize_public_url

DOMAINS = ("youtube.com", "youtu.be")
SUBTITLE_LIMIT = 60_000
LANGS = ("en", "id")
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TAG = re.compile(r"<[^>]+>")
_TIMING = re.compile(r"-->")

Json = dict[str, object]
Extractor = Callable[[str, Mapping[str, object]], Json]


def _yt_dlp_extract(target: str, options: Mapping[str, object]) -> Json:
    try:
        import yt_dlp  # type: ignore[import-not-found]  # noqa: PLC0415 - dependensi opsional
    except ModuleNotFoundError:
        raise ResearchError(
            "setup_required", "YouTube needs yt-dlp: uv sync --extra youtube"
        ) from None
    # Hanya ekstraktor YouTube: URL tidak pernah jatuh ke ekstraktor generic yang mengikuti
    # redirect/embed tanpa filter IP (review #52). Berkas lokal tidak pernah dibaca.
    settings = {
        "quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
        "socket_timeout": 15, "allowed_extractors": ["youtube", "youtube:search"],
        "enable_file_urls": False, "playlist_items": "1-10", **options,
    }  # fmt: skip
    try:
        with yt_dlp.YoutubeDL(settings) as ydl:  # type: ignore[reportUnknownMemberType]
            return cast("Json", ydl.extract_info(target, download=False))  # type: ignore[reportUnknownMemberType]
    except Exception as exc:
        raise _map(str(exc)) from None


def _map(message: str) -> ResearchError:
    text = message.lower()
    if "not a bot" in text or "confirm you" in text:
        return ResearchError(
            "blocked", "YouTube asked for bot verification",
            hint="This is not proof that the video needs a login. Stop using YouTube for now.",
        )  # fmt: skip
    if "unavailable" in text or "private video" in text or "does not exist" in text:
        return ResearchError("not_found", "video unavailable")
    if "429" in text or "too many requests" in text:
        return ResearchError("rate_limited", "YouTube rate limit")
    return ResearchError("upstream_error", "yt-dlp failed")


def _video_url(raw: object) -> str:
    """Hanya URL kanonis `watch?v=<id>` yang diberikan ke yt-dlp, apa pun bentuk masukannya."""
    text = str(raw).strip()
    if _VIDEO_ID.match(text):
        return f"https://www.youtube.com/watch?v={text}"
    if host_matches(text, DOMAINS):
        parts = urlsplit(normalize_public_url(text))
        video = _id_from(parts.hostname or "", parts.path, parse_qs(parts.query))
        if video is not None:
            return f"https://www.youtube.com/watch?v={video}"
    raise ResearchError(
        "invalid_input", "target must be a YouTube video URL (watch, youtu.be, shorts, live, "
        "embed) or an 11-character id",
    )  # fmt: skip


def _id_from(host: str, path: str, query: dict[str, list[str]]) -> str | None:
    if host == "youtu.be" or host.endswith(".youtu.be"):
        candidate = path.strip("/").split("/", 1)[0]
    elif path.rstrip("/") == "/watch":
        candidate = (query.get("v") or [""])[0]
    else:
        segments = [s for s in path.split("/") if s]
        is_video_path = len(segments) >= 2 and segments[0] in {"shorts", "live", "embed"}
        candidate = segments[1] if is_video_path else ""
    return candidate if _VIDEO_ID.match(candidate) else None


def _video_item(info: Json, text: str | None) -> Item:
    return Item(
        cast("str | None", info.get("title")),
        cast("str | None", info.get("webpage_url")),
        cast("str | None", info.get("channel") or info.get("uploader")),
        iso_from_unix(info.get("timestamp")),
        text,
        {
            "duration_s": info.get("duration"),
            "views": info.get("view_count"),
            "likes": info.get("like_count"),
            "channel_followers": info.get("channel_follower_count"),
        },
    )


class YouTube:
    def __init__(self, extractor: Extractor = _yt_dlp_extract) -> None:
        self._extract = extractor

    def read(self, args: Mapping[str, object], call: Call) -> list[Item]:
        del call
        info = self._extract(_video_url(args["target"]), {})
        return [_video_item(info, truncate(cast("str | None", info.get("description")), 5000))]

    def search(self, args: Mapping[str, object], call: Call) -> list[Item]:
        del call
        limit = int(str(args["limit"]))
        info = self._extract(f"ytsearch{limit}:{args['query']}", {"extract_flat": True})
        entries = info.get("entries")
        rows = cast("list[object]", entries) if isinstance(entries, list) else []
        return [_video_item(cast("Json", r), None) for r in rows if isinstance(r, dict)]

    def subtitles(self, args: Mapping[str, object], call: Call) -> list[Item]:
        info = self._extract(_video_url(args["target"]), {})
        track = _pick_track(info, str(args.get("lang") or ""))
        if track is None:
            raise ResearchError("not_found", "no subtitles in a supported language")
        response = call.fetcher.get(track, timeout_s=call.remaining(), max_bytes=4 * 1024 * 1024)
        check_status(response)
        text = vtt_to_text(response.text())
        if not text:
            raise ResearchError("upstream_error", "subtitle track was empty")
        return [_video_item(info, truncate(text, SUBTITLE_LIMIT))]


def _pick_track(info: Json, preferred: str) -> str | None:
    order = (preferred, *LANGS) if preferred else LANGS
    for source in ("subtitles", "automatic_captions"):
        tracks = info.get(source)
        if not isinstance(tracks, dict):
            continue
        tracks = cast("dict[str, object]", tracks)
        for lang in order:
            for fmt in cast("list[object]", tracks.get(lang) or []):
                entry = cast("Json", fmt) if isinstance(fmt, dict) else {}
                if entry.get("ext") == "vtt" and isinstance(entry.get("url"), str):
                    return cast("str", entry["url"])
    return None


def vtt_to_text(vtt: str) -> str:
    """WebVTT ke teks polos: buang header, waktu, tag, dan baris berulang caption otomatis."""
    lines: list[str] = []
    for raw in vtt.splitlines():
        line = _TAG.sub("", raw).strip()
        if not line or line == "WEBVTT" or _TIMING.search(line) or line.isdigit():
            continue
        if line.startswith(("Kind:", "Language:", "NOTE", "STYLE")):
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    return "\n".join(lines)


def youtube_channel(youtube: YouTube | None = None) -> Channel:
    yt = youtube or YouTube()
    target = Param("target", "YouTube URL or 11-character video id", required=True)
    return Channel(
        "youtube",
        "YouTube video metadata and subtitles (interviews, AMAs, conference talks)",
        "optional",
        (
            Action(
                "search",
                "Search videos (titles and channels only).",
                (
                    Param("query", "Search words", required=True),
                    Param("limit", "Max results", type="integer", default=5, maximum=10),
                ),
                (("yt-dlp", yt.search),),
                timeout_s=45,
                probe={"query": "bitcoin halving"},
            ),
            Action(
                "read",
                "Video metadata and description.",
                (target,),
                (("yt-dlp", yt.read),),
                timeout_s=45,
            ),
            Action(
                "subtitles",
                "Video subtitles as plain text (manual or automatic).",
                (target, Param("lang", "Preferred language code, e.g. en")),
                (("yt-dlp", yt.subtitles),),
                timeout_s=60,
            ),
        ),
        domains=DOMAINS,
        requires_module="yt_dlp",
        cache_ttl_s=3600,
        limits=(
            "Metadata and existing subtitles only: no audio transcription, no comments. Views "
            "and likes can be bought; YouTube may block automated access at any time."
        ),
    )
