"""Aksi `secret-set` / `secret-unset` / `daemon-restart` dan bacaan `ui.config` (U4a, B61).

Nilai rahasia hanya ada di `SecretValue.reveal()` saat baris `.env` ditulis: tidak di hasil, detail,
audit, atau log (langsung didaftarkan ke filter redaksi). Restart hanya bila daemon diawasi systemd
dan berkas sekarang lolos pemeriksaan start yang sama dengan guard.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from taos.config.loader import ConfigError, config_hash, load_config
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import required_secrets
from taos.obs.redaction import register_secret
from taos.settings import envfile, guard
from taos.settings.fields import DELAY_MODES
from taos.settings.files import SettingsWriteError, file_hash, read_bytes
from taos.settings.secretfmt import VENUE_SECRETS
from taos.settings.store import Record, SettingsStore
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.settings import zulu
from taos.webactions.settings_schema import SecretValue
from taos.webactions.store import Outcome

_log = logging.getLogger("taos.webactions")
RESTART_EXIT_CODE = 75  # EX_TEMPFAIL: systemd Restart=on-failure + RestartForceExitStatus=75
RESTART_DELAY_S = 1.0
VENUE_KEY_CLI_ONLY = (
    "venue keys of a live/live_micro profile are set with the CLI/shell only (edit the profile"
    " .env as the taos user, chmod 600, then restart); removing a key from the web still works"
)


def _env_hash(paths: ProfilePaths) -> str | None:
    try:
        return file_hash(read_bytes(paths.env))
    except SettingsWriteError:
        return None


class SettingsOps:
    def __init__(  # noqa: PLR0913 - perakitan daemon, semua keyword-only
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        store: SettingsStore,
        *,
        lock: threading.Lock,
        request_restart: Callable[[], None] | None,
        environ: Mapping[str, str],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        delay_reason: Callable[[str], str | None] | None = None,
    ) -> None:
        self._paths = paths
        self._delay_reason = delay_reason
        self._store = store
        self._lock = lock
        self._request_restart = request_restart
        self._environ = environ
        self._clock = clock
        self._running_hash = config_hash(config)
        self._running_mode = config.mode
        self._started_at = clock()
        self._env_at_start = _env_hash(paths)
        self._restart_pending = False

    def executors(self) -> dict[str, Executor]:
        return {"secret-set": self.secret_set, "secret-unset": self.secret_unset,
                "daemon-restart": self.restart}  # fmt: skip

    def info(self, _params: dict[str, object]) -> dict[str, object]:
        """`ui.config`: hanya hash dan boolean, tidak pernah nilai rahasia."""
        return {
            "config_hash": self._running_hash, "started_at": zulu(self._started_at),
            "env_restart_required": _env_hash(self._paths) != self._env_at_start,
            "secrets": envfile.status(self._paths.env),
            "required": sorted(_required_now(self._paths)),
            **self._delay_info(),
        }  # fmt: skip

    def _delay_info(self) -> dict[str, object]:
        """Review M2: mode berjalan + alasan tunda dengan aturan yang SAMA dengan settings-apply."""
        try:
            file_mode = load_config(self._paths.config).mode
        except ConfigError:
            file_mode = "unknown"
        reason = self._delay_reason(file_mode) if self._delay_reason is not None else None
        return {"running_mode": self._running_mode, "delay_reason": reason}

    # --- rahasia -----------------------------------------------------------------------------

    def secret_set(self, params: dict[str, object], ctx: Context) -> Outcome:
        name, value = str(params["name"]), params["value"]
        if not isinstance(value, SecretValue):
            raise Refused("bad_secret_format", "value missing")
        if name in VENUE_SECRETS and self._live():
            raise Refused("venue_key_live_cli_only", VENUE_KEY_CLI_ONLY)
        revealed = value.reveal()
        for variant in {revealed, revealed.removeprefix("0x"), revealed.removeprefix("0x").lower()}:
            register_secret(variant)
        return self._edit(name, revealed, ctx)

    def _live(self) -> bool:
        """Review L3: mode berjalan ATAU mode berkas live/live_micro (berkas tak terbaca = live)."""
        if self._running_mode in DELAY_MODES:
            return True
        try:
            return load_config(self._paths.config).mode in DELAY_MODES
        except ConfigError:
            return True

    def secret_unset(self, params: dict[str, object], ctx: Context) -> Outcome:
        return self._edit(str(params["name"]), None, ctx)

    def _edit(self, name: str, value: str | None, ctx: Context) -> Outcome:
        with self._lock:
            try:
                before, backup_name = envfile.edit(self._paths.env, name, value)
            except (SettingsWriteError, OSError) as exc:
                message = f".env could not be written: {type(exc).__name__}"
                raise Refused("env_unwritable", message) from None
            if value is None and backup_name is None:
                return Outcome("done", "not_set", self._secret_result(name, False))
            new_hash = _env_hash(self._paths)
            if new_hash is not None:
                guard.mark(self._paths, ".env", backup_name, new_hash)
            kind = "secret_set" if value is not None else "secret_unset"
            detail = "replaced" if before and value is not None else None
            self._store.record(Record(kind, ctx.action_id, ctx.who.login, secret=name,
                                      backup=backup_name, detail=detail))  # fmt: skip
        _log.warning("secret %s %s from the web by %s", name,
                     "set" if value is not None else "unset", ctx.who.login)  # fmt: skip
        code = "secret_set" if value is not None else "secret_unset"
        return Outcome("done", code, self._secret_result(name, value is not None))

    def _secret_result(self, name: str, is_set: bool) -> dict[str, object]:
        return {"name": name, "set": is_set, "changed_at": zulu(self._clock()),
                "restart_required": True}  # fmt: skip

    # --- restart -----------------------------------------------------------------------------

    def restart(self, _params: dict[str, object], ctx: Context) -> Outcome:
        if not self._environ.get("INVOCATION_ID") or self._request_restart is None:
            raise Refused(
                "not_supervised", "the daemon is not running under systemd; restart it from a shell"
            )
        with self._lock:
            if self._restart_pending:
                raise Refused("restart_pending", "a restart is already in progress")
            problem = guard.startable(self._paths)
            if problem is not None:
                message = f"not restarting, the daemon would not start: {problem[1]}"
                raise Refused(problem[0], message)
            new_hash = _config_hash_now(self._paths)
            self._restart_pending = True
            hashes = (None, None, self._running_hash, new_hash)
            self._store.record(
                Record("daemon_restart", ctx.action_id, ctx.who.login, hashes=hashes)
            )
        timer = threading.Timer(RESTART_DELAY_S, self._request_restart)
        timer.daemon = True
        timer.start()
        _log.warning("daemon restart requested from the web by %s", ctx.who.login)
        return Outcome("done", "restarting", {"exit_code": RESTART_EXIT_CODE,
                       "restart_in_s": int(RESTART_DELAY_S), "config_hash": new_hash,
                       "supervised": True})  # fmt: skip


def _required_now(paths: ProfilePaths) -> frozenset[str]:
    """Rahasia yang dibutuhkan config di BERKAS (bukan yang sedang berjalan)."""
    try:
        return required_secrets(load_config(paths.config))
    except ConfigError:
        return frozenset()


def _config_hash_now(paths: ProfilePaths) -> str | None:
    try:
        return config_hash(load_config(paths.config))
    except ConfigError:
        return None
