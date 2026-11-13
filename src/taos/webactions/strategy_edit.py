"""Editor strategi dari web (U4b, B62): simpan, buat dari template, aktivasi, arsip, pulihkan.

Dijalankan DAEMON lewat `ui.action` (dashboard `taos-dash` tidak bisa menulis profil). Aturan
utama: simpan tidak pernah mengubah strategi yang berjalan. Berkas `draft` ditulis; berkas
`active`/`watch` (atau status tak dikenal) hanya mendapat versi `staged` di `strategy_versions`;
berkas `archived` ditolak. Isi baru hanya sampai ke berkas strategi yang bisa berjalan lewat
`strategy-activate` = semantik `taos skill activate` (isi persis + sha256, dry-run dengan config
daemon, override hanya memperketat, pin sha256 di `skill_reviews`), berlaku setelah restart.
"""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.obs.redaction import redact_log
from taos.skills.activation import record_review, with_status
from taos.skills.drafts import DraftError
from taos.skills.loader import SKILL_FILE, StrategyError, parse_strategy
from taos.skills.schema import StrategySpec
from taos.skills.source_check import (
    check_source,
    current_status,
    edit_mode,
    loosens,
    raw_field,
    sha256_text,
)
from taos.skills.strategy_file import (
    FileRefused,
    LiveFile,
    make_folder,
    read_live,
    strategy_lock,
    write_atomic,
)
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome
from taos.webactions.strategy_versions import Author, VersionStore

StatusHook = Callable[[str, str], None]
TEMPLATES = "taos.skills.examples"
_FENCE = "---"


def template_text(name: str) -> str | None:
    """Isi template bawaan (`taos.skills.examples/<name>/SKILL.md`); None = tidak ada."""
    root = resources.files(TEMPLATES)
    entry = root.joinpath(name).joinpath("SKILL.md")
    if not name or name.startswith(".") or "/" in name or not entry.is_file():
        return None
    return entry.read_text("utf-8")


def set_fields(text: str, fields: dict[str, str]) -> str:
    """Ganti (atau tambahkan) baris `kunci: nilai` tingkat atas frontmatter; sisa teks utuh."""
    lines = text.split("\n")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == _FENCE)
    missing = dict(fields)
    for i in range(1, end):
        key = lines[i].split(":", 1)[0]
        if key in missing and not lines[i].startswith((" ", "\t")):
            lines[i] = f"{key}: {missing.pop(key)}"
    extra = [f"{k}: {v}" for k, v in missing.items()]
    return "\n".join([*lines[:end], *extra, *lines[end:]])


@dataclass(frozen=True)
class _Source:
    text: str
    version_id: int | None


class StrategyEdits:
    def __init__(
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        versions: VersionStore,
        *,
        on_change: StatusHook | None = None,
    ) -> None:
        self._paths = paths
        self._config = config
        self._versions = versions
        self._on_change = on_change
        self._lock = strategy_lock(paths.skills)  # satu tulisan strategi sekaligus (M4)

    def executors(self) -> dict[str, Executor]:
        return {
            "strategy-save": self._locked(self.save),
            "strategy-create": self._locked(self.create),
            "strategy-activate": self._locked(self.activate),
            "strategy-archive": self._locked(self.archive),
            "strategy-restore": self._locked(self.restore),
        }

    def _locked(self, run: Executor) -> Executor:
        def wrapped(params: dict[str, object], ctx: Context) -> Outcome:
            with self._lock:
                try:
                    return run(params, ctx)
                except FileRefused as exc:
                    raise Refused(exc.code, exc.message) from None

        return wrapped

    # --- simpan ----------------------------------------------------------------------------

    def save(self, params: dict[str, object], ctx: Context) -> Outcome:
        name, content = str(params["strategy"]), str(params["content"])
        live = read_live(self._paths.skills, name)
        if live.sha256 != params["base_sha256"]:
            raise Refused("base_changed", "the file changed since you loaded it; reload and merge")
        status = current_status(live.text, name)
        mode, reason = edit_mode(status)
        if mode == "refused":
            message = "archived strategies are read-only; restore to draft"
            raise Refused(reason or "refused", message)
        spec = self._parsed(content, name)
        _same_identity(spec, live, status)
        author = Author(ctx.identity.login, ctx.action_id)
        if mode == "staged":
            vid = self._versions.add(name, content, "staged", author, base_sha256=live.sha256)
            return Outcome("done", "staged", _saved(name, mode="staged", content=content, vid=vid,
                                                    live_sha=live.sha256, status=status,
                                                    invalidated=False))  # fmt: skip
        was_reviewed = self._review(name) == live.sha256
        self._versions.ensure_baseline(name, live.text, author)
        write_atomic(live.folder, content.encode("utf-8"), live.sha256)
        vid = self._versions.add(name, content, "saved", author, base_sha256=live.sha256)
        new_sha = sha256_text(content)
        invalidated = was_reviewed and new_sha != live.sha256
        return Outcome("done", "saved", _saved(name, mode="file", content=content, vid=vid,
                                                live_sha=new_sha, status=status,
                                                invalidated=invalidated))  # fmt: skip

    def _parsed(self, content: str, name: str) -> StrategySpec:
        checked = check_source(content, name, None, dry=False)
        if not checked.valid or checked.strategy is None:
            first = checked.errors[0]
            code = "too_large" if first.code == "too_large" else "invalid_strategy"
            raise Refused(code, f"{first.message}"[:300])
        if redact_log(content) != content:
            raise Refused("contains_secret", "the text looks like it contains a key or token")
        return checked.strategy.spec

    def _review(self, name: str) -> str | None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn:
            row = conn.execute("SELECT sha256 FROM skill_reviews WHERE name = ?", (name,))
            found = row.fetchone()
        return None if found is None else str(found[0])

    # --- buat ------------------------------------------------------------------------------

    def create(self, params: dict[str, object], ctx: Context) -> Outcome:
        name, template = str(params["strategy"]), str(params["template"])
        source = template_text(template)
        if source is None:
            raise Refused("unknown_template", f"template {template} is not shipped")
        text = set_fields(source, {"name": name, "status": "draft", "created_by": "operator",
                                   "pinned": "false"})  # fmt: skip
        self._parsed(text, name)
        folder = make_folder(self._paths.skills, name)
        write_atomic(folder, text.encode("utf-8"), None)
        vid = self._versions.add(name, text, "created", Author(ctx.identity.login, ctx.action_id))
        result: dict[str, object] = {"strategy": name, "template": template,
                                     "sha256": sha256_text(text), "version_id": vid,
                                     "status": "draft"}  # fmt: skip
        return Outcome("done", "created", result)

    # --- aktivasi --------------------------------------------------------------------------

    def activate(self, params: dict[str, object], ctx: Context) -> Outcome:
        name, sha = str(params["strategy"]), str(params["sha256"])
        live = read_live(self._paths.skills, name)
        before = current_status(live.text, name)
        if before == "archived":
            raise Refused("archived", "restore the strategy from the archive first")
        source = self._reviewed_source(name, sha, live, params.get("version_id"))
        if source.version_id is None and before == "active":
            raise Refused("already_active", f"{name} is already active in exactly this version")
        checked = check_source(source.text, name, self._config)
        if checked.strategy is None or (checked.errors and not loosens(checked.errors)):
            message = "; ".join(p.message for p in checked.errors) or "invalid SKILL.md"
            raise Refused("validation_failed", f"cannot activate: {message}"[:300])
        if checked.errors:
            message = "; ".join(p.message for p in checked.errors)
            raise Refused("overrides_loosen", message[:300])
        try:
            text = with_status(source.text, "active")
        except DraftError as exc:
            raise Refused("validation_failed", str(exc)) from None
        author = Author(ctx.identity.login, ctx.action_id)
        self._versions.ensure_baseline(name, live.text, author)
        write_atomic(live.folder, text.encode("utf-8"), live.sha256)
        digest = sha256_text(text)
        # Review A1 M6: aktivasi autopilot BUKAN tinjauan operator. Pin hanya untuk manusia, jadi
        # strategi buatan agen yang diaktifkan autopilot tetap butuh `taos skill activate`.
        if ctx.source != "autopilot":
            record_review(self._paths.state_db, name, digest)  # pin = taos skill activate
        vid = self._versions.add(name, text, "activated", author, base_sha256=live.sha256)
        notes = list(checked.notes)
        if checked.strategy.spec.created_by == "agent" and self._config.mode != "paper":
            notes.append("agent-made strategies run on paper only (FR-SKL-03)")
        result: dict[str, object] = {
            "strategy": name, "sha256": digest, "version_id": vid, "status_before": before,
            "status_after": "active", "restart_required": True, "notes": notes,
        }  # fmt: skip
        return Outcome("done", "activated", result)

    def _reviewed_source(self, name: str, sha: str, live: LiveFile, version_id: object) -> _Source:
        """Teks yang ditinjau operator: berkas (tanpa `version_id`) atau satu versi riwayat."""
        if version_id is None:
            if sha != live.sha256:
                raise Refused("sha_mismatch", "the file changed since you reviewed it")
            return _Source(live.text, None)
        version = self._versions.get(name, int(str(version_id)))
        if version is None:
            raise Refused("unknown_version", f"version {version_id} of {name} does not exist")
        if version.sha256 != sha or sha256_text(version.content) != sha:
            raise Refused("sha_mismatch", "this version is not the text you reviewed")
        return _Source(version.content, version.id)

    # --- arsip / pulihkan ------------------------------------------------------------------

    def archive(self, params: dict[str, object], ctx: Context) -> Outcome:
        name = str(params["strategy"])
        live = read_live(self._paths.skills, name)
        before = current_status(live.text, name)
        if before == "archived":
            raise Refused("already_archived", f"{name} is already archived")
        outcome = self._set_status(live, name, before, "archived", ctx)
        if self._on_change is not None:
            self._on_change(name, "archived")  # berhenti di tick berikutnya; stop posisi tetap
        return outcome

    def restore(self, params: dict[str, object], ctx: Context) -> Outcome:
        name, target = str(params["strategy"]), str(params["to"])
        live = read_live(self._paths.skills, name)
        before = current_status(live.text, name)
        if before != "archived":
            raise Refused("not_archived", f"{name} is not archived")
        return self._set_status(live, name, before, target, ctx)

    def _set_status(
        self, live: LiveFile, name: str, before: str | None, status: str, ctx: Context
    ) -> Outcome:
        """Hanya baris status (kode tepercaya): tinjauan yang cocok tetap berlaku."""
        try:
            text = with_status(live.text, status)
        except (DraftError, StopIteration) as exc:
            raise Refused("invalid_strategy", f"cannot change the status: {exc}") from None
        author = Author(ctx.identity.login, ctx.action_id)
        was_reviewed = self._review(name) == live.sha256
        self._versions.ensure_baseline(name, live.text, author)
        write_atomic(live.folder, text.encode("utf-8"), live.sha256)
        digest = sha256_text(text)
        if was_reviewed:
            record_review(self._paths.state_db, name, digest)
        kind = "archived" if status == "archived" else "restored"
        vid = self._versions.add(name, text, kind, author, base_sha256=live.sha256)
        result: dict[str, object] = {"strategy": name, "status_before": before,
                                     "status_after": status, "sha256": digest,
                                     "version_id": vid}  # fmt: skip
        return Outcome("done", kind, result)


def _same_identity(spec: StrategySpec, live: LiveFile, status: str | None) -> None:
    """Simpan tidak mengubah status atau pembuat: itu hanya lewat aksi khusus (B62)."""
    if spec.status != status:
        raise Refused("status_changed", f"keep status: {status}; change it with its own action")
    creator = _creator(live.text, live.folder)
    if spec.created_by != creator:
        raise Refused("created_by_changed", f"keep created_by: {creator}")


def _creator(text: str, folder: Path) -> str:
    try:
        return parse_strategy(text, folder / SKILL_FILE).spec.created_by
    except StrategyError:  # berkas rusak: baris mentah; bawaan skema = operator
        return raw_field(text, "created_by") or "operator"


def _saved(  # noqa: PLR0913 - bentuk hasil
    name: str,
    *,
    mode: str,
    content: str,
    vid: int,
    live_sha: str,
    status: str | None,
    invalidated: bool,
) -> dict[str, object]:
    return {"strategy": name, "mode": mode, "sha256": sha256_text(content), "version_id": vid,
            "status": status, "live_sha256": live_sha,
            "review_invalidated": invalidated}  # fmt: skip
