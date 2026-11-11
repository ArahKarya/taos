"""`taos dashboard`: pilih profil, tentukan alamat bind, muat token, lalu layani (B46).

Bind default 127.0.0.1. Config profil pertama boleh memilih loopback atau IP Tailscale; alamat
lain (LAN) hanya lewat `--bind` eksplisit, dan wildcard (0.0.0.0, ::) juga butuh
`--allow-wildcard`.
"""

import ipaddress
import sys
from dataclasses import dataclass

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths, taos_home
from taos.config.schema import DashboardConfig
from taos.dashboard.app import DashboardApp
from taos.dashboard.auth import DashboardError
from taos.dashboard.server import make_server

__all__ = ["DashboardError", "DashboardOptions", "DashboardPlan", "prepare", "serve"]


@dataclass(frozen=True)
class DashboardOptions:
    profiles: tuple[str, ...] = ()
    all_profiles: bool = False
    bind: str | None = None
    port: int | None = None
    refresh_s: int = 15
    allow_wildcard: bool = False


@dataclass(frozen=True)
class DashboardPlan:
    app: DashboardApp
    host: str
    port: int

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}/"

    @property
    def loopback(self) -> bool:
        return ipaddress.ip_address(self.host).is_loopback


def prepare(options: DashboardOptions) -> DashboardPlan:
    """Semua pemeriksaan sebelum socket dibuka; gagal = `DashboardError` berpesan jelas."""
    profiles = _select(options)
    settings = _settings(profiles[0])
    host = _host(settings, options)
    port = options.port if options.port is not None else settings.port
    app = DashboardApp.create(
        profiles, refresh_s=options.refresh_s, allowed_hosts=settings.allowed_hosts
    )
    return DashboardPlan(app=app, host=host, port=port)


def _select(options: DashboardOptions) -> tuple[str, ...]:
    if options.all_profiles:
        root = taos_home() / "profiles"
        found = sorted(p.name for p in root.glob("*") if (p / "config.yaml").is_file())
        if not found:
            raise DashboardError(f"no profiles found under {root}")
        return tuple(found)
    if not options.profiles:
        raise DashboardError("choose profiles with --profile <name> (repeatable) or --all")
    return tuple(dict.fromkeys(options.profiles))


def _settings(first: str) -> DashboardConfig:
    try:
        return load_config(profile_paths(first).config).dashboard
    except (ConfigError, ProfileError, OSError) as exc:
        # Pesan validasi pydantic untuk dashboard.bind ikut di sini (mis. 0.0.0.0 di config).
        raise DashboardError(f"profile {first!r}: {exc}") from None


def _host(settings: DashboardConfig, options: DashboardOptions) -> str:
    if options.bind is None:
        return settings.bind
    try:
        address = ipaddress.ip_address(options.bind)
    except ValueError:
        raise DashboardError(f"--bind must be an IP address, got {options.bind!r}") from None
    if address.is_unspecified and not options.allow_wildcard:
        raise DashboardError(
            f"--bind {options.bind} listens on every interface; add --allow-wildcard if you"
            " really mean it (prefer 127.0.0.1 with an SSH tunnel, or the Tailscale IP)"
        )
    return options.bind


def serve(plan: DashboardPlan) -> None:
    server = make_server(plan.app, plan.host, plan.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("dashboard stopped\n")
    finally:
        server.server_close()
