"""`taos doctor` untuk kanal riset browser (B65 §1): tanpa jaringan, tanpa menyalakan browser.

Melaporkan kanal mati/hidup, Chromium ditemukan atau tidak, dan allowlist host yang kosong.
"""

from collections.abc import Callable

from taos.config.schema import TaosConfig
from taos.doctor_types import CheckResult
from taos.research.browser.launch import find_chromium

Finder = Callable[[str | None], str | None]
NAME = "research_browser"


def check_browser(config: TaosConfig | None, *, finder: Finder = find_chromium) -> CheckResult:
    if config is None:
        return CheckResult(NAME, "warn", "skipped: config is invalid or missing")
    browser = config.research.browser
    if not browser.enabled:
        return CheckResult(NAME, "ok", "disabled (research.browser.enabled: false)")
    binary = finder(browser.chromium_path)
    if binary is None:
        where = browser.chromium_path or "chromium, chromium-browser, google-chrome on PATH"
        return CheckResult(
            NAME, "warn", f"enabled but chromium not found ({where})",
            "apt install chromium (Pi: /usr/bin/chromium) or set research.browser.chromium_path",
        )  # fmt: skip
    if not browser.hosts:
        return CheckResult(
            NAME, "warn", f"enabled, chromium at {binary}, but the host allowlist is empty",
            "add document hosts to research.browser.hosts",
        )  # fmt: skip
    count = len(browser.hosts)
    return CheckResult(NAME, "ok", f"enabled; chromium at {binary}; {count} host(s) allowlisted")
