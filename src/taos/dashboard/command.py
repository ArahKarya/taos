"""`taos dashboard`: pilih profil, tentukan alamat bind, muat token, lalu layani (B46).

Bind default 127.0.0.1. Config profil pertama boleh memilih loopback atau IP Tailscale; alamat
lain (LAN, 0.0.0.0) hanya lewat `--bind` eksplisit di baris perintah.
"""

import ipaddress
import sys
from dataclasses import dataclass

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths, taos_home
from taos.dashboard.auth import DashboardError
from taos.dashboard.server import DashboardApp, make_server

__all__ = ["DashboardError", "DashboardOptions", "DashboardPlan", "prepare", "serve"]


@dataclass(frozen=True)
class DashboardOptions:
    profiles: tuple[str, ...] = ()
    all_profiles: bool = False
    bind: str | None = None
    port: int | None = None
    refresh_s: int = 15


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
    host, port = _address(profiles[0], options)
    app = DashboardApp.create(profiles, refresh_s=options.refresh_s)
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


def _address(first: str, options: DashboardOptions) -> tuple[str, int]:
    try:
        config = load_config(profile_paths(first).config)
    except (ConfigError, ProfileError, OSError) as exc:
        # Pesan validasi pydantic untuk dashboard.bind ikut di sini (mis. 0.0.0.0 di config).
        raise DashboardError(f"profile {first!r}: {exc}") from None
    port = options.port if options.port is not None else config.dashboard.port
    if options.bind is None:
        return config.dashboard.bind, port
    try:
        ipaddress.ip_address(options.bind)
    except ValueError:
        raise DashboardError(f"--bind must be an IP address, got {options.bind!r}") from None
    return options.bind, port


def serve(plan: DashboardPlan) -> None:
    server = make_server(plan.app, plan.host, plan.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("dashboard stopped\n")
    finally:
        server.server_close()
