"""Menjalankan langkah sesi di atas sebuah driver (B65 §4).

Keluaran model hanya indeks: URL tujuan `follow` diambil dari snapshot TERAKHIR milik kita,
lalu divalidasi ulang oleh kebijakan (skema, allowlist, alamat) sebelum navigasi biasa. Tanda
`blocked` di snapshot hanya tampilan; keputusan selalu dari kebijakan.
"""

from typing import Protocol

from taos.research.browser.hosts import UrlPolicy
from taos.research.browser.snapshot import Snapshot, snapshot_item
from taos.research.browser.steps import Step
from taos.research.envelope import Item
from taos.research.errors import ResearchError


class Driver(Protocol):
    def navigate(self, url: str) -> None: ...

    def scroll(self, direction: str) -> None: ...

    def snapshot(self) -> Snapshot: ...


def preflight(steps: tuple[Step, ...], policy: UrlPolicy) -> None:
    """Periksa semua URL `open` sebelum browser dinyalakan (gagal murah)."""
    for step in steps:
        if step.action == "open" and step.url is not None:
            policy.check_document(step.url)
    if steps and steps[0].action != "open":
        raise ResearchError("invalid_input", "steps: the first step must be open")


def run_steps(
    steps: tuple[Step, ...], driver: Driver, policy: UrlPolicy, *, text_limit: int
) -> list[Item]:
    per_step = max(1, text_limit // max(1, len(steps)))
    items: list[Item] = []
    last: Snapshot | None = None
    for number, step in enumerate(steps, 1):
        _act(step, driver, policy, last)
        last = driver.snapshot()
        _check_landing(last, policy)
        items.append(snapshot_item(last, text_limit=per_step, step=number, action=step.action))
    return items


def _act(step: Step, driver: Driver, policy: UrlPolicy, last: Snapshot | None) -> None:
    if step.action == "open":
        driver.navigate(policy.check_document(step.url or ""))
        return
    if last is None:
        raise ResearchError("invalid_input", f"steps: {step.action} needs an open step first")
    if step.action == "scroll":
        driver.scroll(step.direction or "down")
        return
    driver.navigate(follow_target(last, step.n or 0, policy))


def follow_target(last: Snapshot, n: int, policy: UrlPolicy) -> str:
    if not 1 <= n <= len(last.links):
        raise ResearchError(
            "invalid_input",
            f"steps: link {n} is out of range; the last table has {len(last.links)} links",
        )
    return policy.check_document(last.links[n - 1].href)


def _check_landing(snapshot: Snapshot, policy: UrlPolicy) -> None:
    """Halaman akhir juga harus di allowlist (redirect sisi klien, halaman error browser)."""
    if not snapshot.url.startswith(("http://", "https://")):
        raise ResearchError("upstream_error", "the page did not load (blocked or failed)")
    policy.check_document(snapshot.url)
