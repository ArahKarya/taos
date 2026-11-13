"""Driver CDP konkret untuk satu tab headless (B65 §2-§4).

Penjaga jaringan dipasang sebelum halaman menyentuh jaringan: setiap target (tab, iframe lintas
proses, worker, service worker, popup) di-attach otomatis dalam keadaan dijeda, domain `Fetch`
dinyalakan dengan pola semua request, baru target dilanjutkan. Tiap `Fetch.requestPaused`
diputuskan oleh `netguard.decide` (fungsi murni). Unduhan ditolak di level browser.
"""

import time
from collections.abc import Callable
from typing import cast

from taos.research.browser.cdp import CdpClient, Message
from taos.research.browser.hosts import UrlPolicy
from taos.research.browser.netguard import MainFrame, decide, paused_from_event
from taos.research.browser.snapshot import SCROLL_SCRIPTS, SNAPSHOT_SCRIPT, Snapshot, parse_snapshot
from taos.research.errors import ResearchError

ALL_REQUESTS = {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]}
AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
IDLE_S = 0.5  # jaringan dianggap tenang setelah jeda ini tanpa request baru
SETTLE_MAX_S = 1.5  # kontrak: jeda singkat <= 1,5 s setelah `load`
_ATTACH_WAIT_S = 2.0


class CdpDriver:
    def __init__(
        self,
        client: CdpClient,
        policy: UrlPolicy,
        *,
        action_timeout_s: float,
        session_end: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._policy = policy
        self._action_s = action_timeout_s
        self._end = session_end
        self._clock = clock
        self._sessions: dict[str, str] = {}  # targetId -> sessionId
        self._main: MainFrame | None = None
        self._last_request = 0.0
        self.blocked: list[str] = []  # alasan dokumen utama yang diblokir sejak navigasi terakhir
        self.decisions: list[tuple[str, str, bool]] = []  # (metode, url, diizinkan) untuk audit

    # --- persiapan -----------------------------------------------------------------------

    def setup(self) -> None:
        client = self._client
        client.on("Fetch.requestPaused", self._on_paused)
        client.on("Target.attachedToTarget", self._on_attached)
        client.call("Target.setAutoAttach", AUTO_ATTACH, timeout_s=self._budget())
        client.call("Browser.setDownloadBehavior", {"behavior": "deny"}, timeout_s=self._budget())
        created = client.call("Target.createTarget", {"url": "about:blank"},
                              timeout_s=self._budget())  # fmt: skip
        target = str(created.get("targetId", ""))
        session = self._page_session(target)
        client.call("Fetch.enable", ALL_REQUESTS, session=session, timeout_s=self._budget())
        client.call("Page.enable", session=session, timeout_s=self._budget())
        tree = client.call("Page.getFrameTree", session=session, timeout_s=self._budget())
        frame = cast("dict[str, object]", tree.get("frameTree", {})).get("frame", {})
        frame_id = cast("dict[str, object]", frame).get("id") if isinstance(frame, dict) else None
        if not isinstance(frame_id, str):
            raise ResearchError("upstream_error", "browser did not report the main frame")
        self._main = MainFrame(session, frame_id)

    def _page_session(self, target: str) -> str:
        end = self._clock() + min(_ATTACH_WAIT_S, self._budget())
        while target not in self._sessions and self._clock() < end:
            self._client.pump(0.05)
        if target not in self._sessions:  # browser tanpa auto-attach tingkat browser
            attached = self._client.call("Target.attachToTarget", {"targetId": target,
                                         "flatten": True}, timeout_s=self._budget())  # fmt: skip
            self._sessions[target] = str(attached.get("sessionId", ""))
        return self._sessions[target]

    def _on_attached(self, event: Message) -> None:
        params = cast("dict[str, object]", event.get("params") or {})
        session = params.get("sessionId")
        info = cast("dict[str, object]", params.get("targetInfo") or {})
        if not isinstance(session, str):
            return
        self._sessions[str(info.get("targetId", ""))] = session
        # Urutan perintah per sesi dijaga browser: Fetch aktif sebelum target dilanjutkan.
        self._client.notify("Fetch.enable", ALL_REQUESTS, session=session)
        if info.get("type") in {"page", "iframe"}:
            self._client.notify("Target.setAutoAttach", AUTO_ATTACH, session=session)
        if params.get("waitingForDebugger"):
            self._client.notify("Runtime.runIfWaitingForDebugger", session=session)

    def _on_paused(self, event: Message) -> None:
        paused = paused_from_event(event)
        session = event.get("sessionId")
        session_id = session if isinstance(session, str) else None
        if paused is None:
            request_id = cast("dict[str, object]", event.get("params") or {}).get("requestId")
            if isinstance(request_id, str):
                self._fail(request_id, session_id)
            return
        self._last_request = self._clock()
        verdict = decide(paused, self._policy, self._main)
        self.decisions.append((paused.method, paused.url[:200], verdict.allow))
        if verdict.allow:
            self._client.notify("Fetch.continueRequest", {"requestId": paused.request_id},
                                session=session_id)  # fmt: skip
            return
        if verdict.main_document:
            self.blocked.append(verdict.reason)
        self._fail(paused.request_id, session_id)

    def _fail(self, request_id: str, session: str | None) -> None:
        self._client.notify("Fetch.failRequest",
                            {"requestId": request_id, "errorReason": "BlockedByClient"},
                            session=session)  # fmt: skip

    # --- aksi ----------------------------------------------------------------------------

    def navigate(self, url: str) -> None:
        main = self._require_main()
        self.blocked.clear()
        self._client.drain("Page.loadEventFired")
        result = self._client.call("Page.navigate", {"url": url}, session=main.session_id,
                                   timeout_s=self._budget())  # fmt: skip
        error = result.get("errorText")
        self._raise_if_blocked()
        if isinstance(error, str) and error:
            raise ResearchError("upstream_error", f"navigation failed: {error}")
        try:
            self._client.wait_for("Page.loadEventFired",
                                  lambda e: e.get("sessionId") == main.session_id,
                                  timeout_s=self._budget())  # fmt: skip
        except ResearchError as failure:
            # Halaman lambat (sumber yang menggantung): lanjut dengan yang sudah ada bila sesi
            # masih punya waktu; habis waktu sesi tetap gagal.
            if failure.code != "timeout" or self._left() <= 0:
                raise
        self._settle()
        self._raise_if_blocked()

    def scroll(self, direction: str) -> None:
        self._evaluate(SCROLL_SCRIPTS["up" if direction == "up" else "down"])
        self._settle()

    def snapshot(self) -> Snapshot:
        value = self._evaluate(SNAPSHOT_SCRIPT)
        return parse_snapshot(value, self._policy.allowlist)

    # --- bantuan -------------------------------------------------------------------------

    def _evaluate(self, script: str) -> object:
        main = self._require_main()
        world = self._client.call(
            "Page.createIsolatedWorld",
            {"frameId": main.frame_id, "worldName": "taos-read", "grantUniveralAccess": False},
            session=main.session_id, timeout_s=self._budget(),
        )  # fmt: skip
        budget = self._budget()
        result = self._client.call(
            "Runtime.evaluate",
            {"expression": script, "contextId": world.get("executionContextId"),
             "returnByValue": True, "timeout": int(budget * 1000)},
            session=main.session_id, timeout_s=budget,
        )  # fmt: skip
        if "exceptionDetails" in result:
            raise ResearchError("upstream_error", "page snapshot script failed")
        inner = result.get("result")
        return cast("dict[str, object]", inner).get("value") if isinstance(inner, dict) else None

    def _settle(self) -> None:
        start = self._clock()
        self._last_request = max(self._last_request, start)
        limit = min(SETTLE_MAX_S, self._left())
        while self._clock() - start < limit and self._clock() - self._last_request < IDLE_S:
            self._client.pump(0.05)

    def _raise_if_blocked(self) -> None:
        if self.blocked:
            raise ResearchError("invalid_input", self.blocked[0])

    def _require_main(self) -> MainFrame:
        if self._main is None:
            raise ResearchError("upstream_error", "browser tab is not ready")
        return self._main

    def _left(self) -> float:
        return self._end - self._clock()

    def _budget(self) -> float:
        left = self._left()
        if left <= 0:
            raise ResearchError("timeout", "browser session time budget exhausted")
        return min(self._action_s, left)
