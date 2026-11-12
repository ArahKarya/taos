"""`taos dashboard`: pilih profil, tentukan alamat bind, muat token, lalu layani (B46).

Bind default 127.0.0.1. Config profil pertama boleh memilih loopback atau IP Tailscale; alamat
lain (LAN) hanya lewat `--bind` eksplisit, dan wildcard (0.0.0.0, ::) juga butuh
`--allow-wildcard`.
"""

import ipaddress
import sys
from dataclasses import dataclass

from taos.config.loader import ConfigError, load_config
from taos.config.net import trusted_plain_host
from taos.config.profile import ProfileError, profile_paths, taos_home
from taos.config.schema import DashboardConfig
from taos.dashboard import netif
from taos.dashboard.app import DashboardApp
from taos.dashboard.auth import DashboardError
from taos.dashboard.server import make_server
from taos.dashboard.tls import TlsError, TlsFiles, TlsProvider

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
    warnings: tuple[str, ...] = ()

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        scheme = "https" if self.app.tls is not None else "http"
        return f"{scheme}://{host}:{self.port}/"

    def banner(self) -> tuple[str, ...]:
        """Baris start untuk operator: mode akses dinyatakan terus terang (B58)."""
        lines = [f"Read-only dashboard for {', '.join(self.app.profiles)} at {self.url}"]
        if self.app.tailnet:
            peers = ", ".join(self.app.allowed_peers)
            scope = (
                f"only these peers (+ loopback): {peers}" if peers else "any device on the tailnet"
            )
            lines.append(
                "This dashboard has NO login: it is protected only by Tailscale membership"
                f" ({scope}). Never widen IPAddressAllow in the systemd unit in this mode."
            )
        else:
            lines.append(
                "Open it once with ?token=<dashboard.token> or log in on /app;"
                " scripts send 'Authorization: Bearer'."
            )
        lines.append(self._effective())
        return (*lines, *(f"WARNING: {w}" for w in self.warnings))

    def _effective(self) -> str:
        app = self.app
        host = f"[{self.host}]" if ":" in self.host else self.host
        return (
            f"effective: auth={app.auth_mode} bind={host}:{self.port}"
            f" tls={'on' if app.tls is not None else 'off'}"
            f" allowed_hosts={','.join(app.allowed_hosts) or '-'}"
            f" allowed_peers={','.join(app.allowed_peers) or '-'}"
            f" trust_loopback={'true' if app.trust_loopback else 'false'}"
        )

    @property
    def loopback(self) -> bool:
        return ipaddress.ip_address(self.host).is_loopback


def prepare(options: DashboardOptions) -> DashboardPlan:
    """Semua pemeriksaan sebelum socket dibuka; gagal = `DashboardError` berpesan jelas."""
    profiles = _select(options)
    settings = _consistent(profiles)
    host = _host(settings, options)
    port = options.port if options.port is not None else settings.port
    tls, warnings = _tls(settings)
    if settings.auth == "tailnet":
        warnings = (*warnings, *_interface(host))
    app = DashboardApp.create(
        profiles, refresh_s=options.refresh_s, allowed_hosts=settings.allowed_hosts, tls=tls,
        auth_mode=settings.auth, allowed_peers=settings.allowed_peers,
        trust_loopback=settings.trust_loopback, operators=settings.operators,
        operator_nodes=settings.operator_nodes, tailscale_socket=settings.tailscale_socket,
    )  # fmt: skip
    return DashboardPlan(app=app, host=host, port=port, warnings=warnings)


def _interface(host: str) -> tuple[str, ...]:
    try:
        warning = netif.check_tailscale_bind(host)
    except netif.InterfaceError as exc:
        raise DashboardError(f"tailnet mode: {exc}") from None
    return (warning,) if warning else ()


def _tls(settings: DashboardConfig) -> tuple[TlsProvider | None, tuple[str, ...]]:
    if settings.tls_cert is None or settings.tls_key is None:
        return None, ()
    provider = TlsProvider(TlsFiles(settings.tls_cert, settings.tls_key),
                           allowed_hosts=settings.allowed_hosts)  # fmt: skip
    try:
        found = provider.start()
    except TlsError as exc:
        raise DashboardError(str(exc)) from None
    return provider, found.warnings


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


# Kunci yang mengatur keamanan seluruh proses: harus sama di semua profil yang dilayani, agar profil
# pertama tidak diam-diam menurunkan perlindungan profil lain (mis. tailnet membuka profil live).
SHARED_KEYS = (
    "auth", "bind", "port", "allowed_peers", "allowed_hosts", "trust_loopback", "tls_cert",
    "tls_key", "operators", "operator_nodes", "tailscale_socket",
)  # fmt: skip


def _consistent(profiles: tuple[str, ...]) -> DashboardConfig:
    settings = {name: _settings(name) for name in profiles}
    first = profiles[0]
    problems: list[str] = []
    for key in SHARED_KEYS:
        expected = getattr(settings[first], key)
        for name in profiles[1:]:
            found = getattr(settings[name], key)
            if found != expected:
                problems.append(f"dashboard.{key}: {first!r}={expected!r} vs {name!r}={found!r}")
    if problems:
        raise DashboardError(
            "served profiles must share the same dashboard settings; " + "; ".join(problems)
        )
    return settings[first]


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
    if settings.auth == "tailnet" and not trusted_plain_host(options.bind):
        # Tanpa token, bind lain (LAN/wildcard) = siapa pun di jaringan itu adalah operator.
        raise DashboardError(
            f"--bind {options.bind} is not allowed in tailnet mode: bind loopback or a Tailscale"
            " address (100.64.0.0/10)"
        )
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
