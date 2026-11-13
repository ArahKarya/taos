"""Saluran `browser` (B65, docs/specs/R2-browser.md): baca halaman ber-JavaScript, hanya-baca.

Mati secara default. Satu panggilan tool = satu sesi berisi sampai 6 langkah (`open`, `scroll`,
`follow` nomor tautan) di satu Chromium headless yang ditutup sesudahnya. Semua URL `open`
diperiksa terhadap allowlist SEBELUM browser dinyalakan. Hasil per langkah adalah teks terlihat +
tabel tautan bernomor, ditandai untrusted oleh amplop (R4).
"""

from collections.abc import Mapping

from taos.config.browser_schema import BrowserChannelConfig
from taos.research.browser.hosts import AddressGuard, UrlPolicy, parse_allowlist
from taos.research.browser.runner import DriverFactory, Limits, chromium_factory
from taos.research.browser.session import preflight, run_steps
from taos.research.browser.steps import MAX_STEPS, STEPS_SCHEMA, parse_steps
from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import Call
from taos.research.envelope import Item
from taos.research.errors import ResearchError

_RESERVE_S = 0.5  # sisakan waktu agar sesi berakhir sebelum dispatcher menyerah

STEPS_HELP = (
    f"Up to {MAX_STEPS} steps run in one browser: {{action: open, url}} (allowlisted host), "
    "{action: scroll, direction: down|up}, {action: follow, n} (link number from the LAST "
    "table). The first step must be open."
)


def browser_channel(
    config: BrowserChannelConfig,
    *,
    driver_factory: DriverFactory | None = None,
    guard: AddressGuard | None = None,
) -> Channel:
    allowlist = parse_allowlist(config.hosts)
    factory = driver_factory or chromium_factory(config.chromium_path)

    def browse(args: Mapping[str, object], call: Call) -> list[Item]:
        steps = parse_steps(args.get("steps"))
        # Cache DNS penjaga hanya berlaku satu sesi.
        policy = UrlPolicy(allowlist, guard or AddressGuard())
        preflight(steps, policy)
        session_s = min(float(config.session_timeout_s), call.remaining() - _RESERVE_S)
        if session_s <= 0:
            raise ResearchError("timeout", "no time left for a browser session")
        limits = Limits(float(config.action_timeout_s), session_s)
        with factory(policy, limits) as driver:
            return run_steps(steps, driver, policy, text_limit=config.max_text_chars)

    action = Action(
        "browse",
        "Read a JavaScript page on an operator-allowlisted host as visible text plus a numbered "
        "link table; scroll or follow links by number. Read-only.",
        (Param("steps", STEPS_HELP, required=True, type="array", schema=STEPS_SCHEMA),),
        (("chromium", browse),),
        timeout_s=float(config.session_timeout_s),
    )
    return Channel(
        "browser",
        "Headless browser for JavaScript pages on research.browser.hosts (read-only)",
        "optional",
        (action,),
        cache_ttl_s=300,
        limits=(
            "read-only: open, scroll, and follow numbered links only; no typing, forms, login, "
            "cookies, uploads, or downloads; non-GET requests are blocked; pages only from "
            "research.browser.hosts; visible text of about 1.5 screens per step, no images."
        ),
        extra={"chromium_path": config.chromium_path, "hosts": len(config.hosts)},
    )
