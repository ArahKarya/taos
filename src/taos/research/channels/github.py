"""Saluran GitHub lewat REST API resmi: aktivitas proyek kripto (bintang, rilis, commit, issue).

Token opsional (`GITHUB_TOKEN`) menaikkan batas laju dari 60 menjadi 5.000 per jam. Host API
dipatok; target pengguna hanya masuk sebagai segmen path yang tervalidasi atau query ter-encode.
"""

import json
import re
from collections.abc import Mapping
from typing import cast

from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import Call
from taos.research.envelope import Item, iso_from_text, truncate
from taos.research.errors import ResearchError
from taos.research.fetch import check_status
from taos.research.urls import host_matches, with_query

API = "https://api.github.com"
TOKEN = "GITHUB_TOKEN"  # noqa: S105 - nama rahasia, bukan nilainya
README_LIMIT = 50_000
BODY_LIMIT = 10_000
MAX_COMMENTS = 20
# Segmen harus diawali huruf/angka: "." dan ".." tidak bisa lolos ke path API (review #52).
_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
_REPO = re.compile(rf"^({_SEGMENT})/({_SEGMENT})$")
_PATH = re.compile(rf"^/({_SEGMENT})/({_SEGMENT})(?:/(issues|pull)/(\d+))?/?")

Json = dict[str, object]


def _target(raw: object) -> tuple[str, str, int | None]:
    """'owner/repo', atau URL github.com repo / issue / PR -> (owner, repo, nomor)."""
    text = str(raw).strip()
    match = _REPO.match(text)
    if match:
        return match.group(1), match.group(2).removesuffix(".git"), None
    if host_matches(text, ["github.com"]):
        path = re.sub(r"^https?://[^/]+", "", text)
        found = _PATH.match(path)
        if found:
            number = int(found.group(4)) if found.group(4) else None
            return found.group(1), found.group(2).removesuffix(".git"), number
    raise ResearchError("invalid_input", "target must be 'owner/repo' or a github.com URL")


def _get(
    call: Call, path: str, params: dict[str, str] | None = None, *, raw: bool = False
) -> object:
    headers = {
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if call.secrets.has(TOKEN):
        headers["Authorization"] = f"Bearer {call.secrets.get(TOKEN)}"
    url = with_query(API + path, params) if params else API + path
    response = call.fetcher.get(url, timeout_s=call.remaining(), max_bytes=4 * 1024 * 1024,
                                headers=headers)  # fmt: skip
    check_status(response)
    if raw:
        return response.text()
    try:
        return json.loads(response.body)
    except ValueError:
        raise ResearchError("upstream_error", "GitHub sent an unreadable reply") from None


def _obj(value: object) -> Json:
    return cast("Json", value) if isinstance(value, dict) else {}


def _login(value: object) -> str | None:
    login = _obj(value).get("login")
    return login if isinstance(login, str) else None


def _repo_item(repo: Json, text: str | None) -> Item:
    license_info = _obj(repo.get("license")).get("spdx_id")
    return Item(
        cast("str | None", repo.get("full_name")),
        cast("str | None", repo.get("html_url")),
        _login(repo.get("owner")),
        iso_from_text(repo.get("pushed_at")),
        text,
        {
            "stars": repo.get("stargazers_count"),
            "forks": repo.get("forks_count"),
            "open_issues": repo.get("open_issues_count"),
            "language": repo.get("language"),
            "license": license_info,
            "archived": repo.get("archived"),
            "created_at": iso_from_text(repo.get("created_at")),
        },
    )


def _search(args: Mapping[str, object], call: Call) -> list[Item]:
    limit = str(args["limit"])
    # Hanya repo publik, walau token punya akses privat (review #52).
    query = f"{args['query']} is:public"
    data = _obj(_get(call, "/search/repositories", {"q": query, "per_page": limit}))
    items = data.get("items")
    repos = cast("list[object]", items) if isinstance(items, list) else []
    return [_repo_item(_obj(r), cast("str | None", _obj(r).get("description"))) for r in repos]


def _read(args: Mapping[str, object], call: Call) -> list[Item]:
    owner, repo, number = _target(args["target"])
    info = _public_repo(call, owner, repo)
    if number is not None:
        return [_thread(call, owner, repo, number)]
    try:
        readme = str(_get(call, f"/repos/{owner}/{repo}/readme", raw=True))
    except ResearchError as failure:
        if failure.code != "not_found":
            raise
        readme = ""
    description = cast("str | None", info.get("description")) or ""
    text = f"{description}\n\n{readme}".strip()
    return [_repo_item(info, truncate(text, README_LIMIT))]


def _public_repo(call: Call, owner: str, repo: str) -> Json:
    info = _obj(_get(call, f"/repos/{owner}/{repo}"))
    if info.get("private") is not False:
        # Token berakses privat tidak boleh membuat riset membaca repo privat.
        raise ResearchError("not_found", "only public repositories are available to research")
    return info


def _thread(call: Call, owner: str, repo: str, number: int) -> Item:
    issue = _obj(_get(call, f"/repos/{owner}/{repo}/issues/{number}"))
    comments = _get(call, f"/repos/{owner}/{repo}/issues/{number}/comments",
                    {"per_page": str(MAX_COMMENTS)})  # fmt: skip
    lines = [str(issue.get("body") or "")]
    for comment in cast("list[object]", comments) if isinstance(comments, list) else []:
        body = str(_obj(comment).get("body") or "")
        lines.append(f"@{_login(_obj(comment).get('user')) or 'unknown'}: {body}")
    labels = [_obj(label).get("name") for label in cast("list[object]", issue.get("labels") or [])]
    return Item(
        cast("str | None", issue.get("title")),
        cast("str | None", issue.get("html_url")),
        _login(issue.get("user")),
        iso_from_text(issue.get("created_at")),
        truncate("\n\n".join(lines).strip(), BODY_LIMIT),
        {
            "state": issue.get("state"),
            "labels": labels,
            "comments": issue.get("comments"),
            "is_pull_request": "pull_request" in issue,
            "comments_included": min(int(cast("int", issue.get("comments") or 0)), MAX_COMMENTS),
        },
    )


def _releases(args: Mapping[str, object], call: Call) -> list[Item]:
    owner, repo, _ = _target(args["target"])
    _public_repo(call, owner, repo)
    rows = _get(call, f"/repos/{owner}/{repo}/releases", {"per_page": str(args["limit"])})
    return [
        Item(
            cast("str | None", _obj(r).get("name") or _obj(r).get("tag_name")),
            cast("str | None", _obj(r).get("html_url")),
            _login(_obj(r).get("author")),
            iso_from_text(_obj(r).get("published_at")),
            truncate(cast("str | None", _obj(r).get("body")), BODY_LIMIT),
            {"tag": _obj(r).get("tag_name"), "prerelease": _obj(r).get("prerelease")},
        )
        for r in (cast("list[object]", rows) if isinstance(rows, list) else [])
    ]


def _commits(args: Mapping[str, object], call: Call) -> list[Item]:
    owner, repo, _ = _target(args["target"])
    _public_repo(call, owner, repo)
    rows = _get(call, f"/repos/{owner}/{repo}/commits", {"per_page": str(args["limit"])})
    items: list[Item] = []
    for row in cast("list[object]", rows) if isinstance(rows, list) else []:
        commit = _obj(_obj(row).get("commit"))
        message = str(commit.get("message") or "")
        author = _obj(commit.get("author"))
        items.append(
            Item(
                message.split("\n", 1)[0] or None,
                cast("str | None", _obj(row).get("html_url")),
                cast("str | None", author.get("name")),
                iso_from_text(author.get("date")),
                truncate(message, BODY_LIMIT),
                {"sha": _obj(row).get("sha")},
            )
        )
    return items


_TARGET = Param("target", "'owner/repo' or a github.com repo, issue, or PR URL", required=True)
_LIMIT = Param("limit", "Max results", type="integer", default=5, maximum=30)


def github_channel() -> Channel:
    return Channel(
        "github",
        "GitHub projects: repo activity, README, issues/PRs, releases, commits",
        "builtin",
        (
            Action(
                "search",
                "Search repositories.",
                (Param("query", "Search words", required=True), _LIMIT),
                (("rest", _search),),
                probe={"query": "bitcoin core"},
            ),
            Action(
                "read",
                "Read a repo (with README) or an issue/PR (with first comments).",
                (_TARGET,),
                (("rest", _read),),
                probe={"target": "bitcoin/bitcoin"},
            ),
            Action(
                "releases",
                "Latest releases of a repo.",
                (_TARGET, _LIMIT),
                (("rest", _releases),),
                probe={"target": "bitcoin/bitcoin"},
            ),
            Action(
                "commits",
                "Latest commits of a repo.",
                (_TARGET, _LIMIT),
                (("rest", _commits),),
                probe={"target": "bitcoin/bitcoin"},
            ),
        ),
        domains=("github.com",),
        optional_secrets=frozenset({TOKEN}),
        cache_ttl_s=3600,
        limits=(
            "Public GitHub data via the official API (60 requests/hour without a token). Stars "
            "and activity can be farmed; treat them as weak signals. Issues show the first "
            f"{MAX_COMMENTS} comments only."
        ),
    )
