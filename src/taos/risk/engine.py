"""Risk Engine (FR-RISK-01..05, PRD 8): kode deterministik murni, Decimal, tanpa LLM.

Engine tidak mengubah state apa pun. Keputusan membawa `kill_triggers` (R15/R16) dan `cooldown`
(penolakan transient) yang ditindaklanjuti OMS.
"""

import json
import logging
from dataclasses import dataclass

from taos.domain.types import OrderIntent
from taos.risk.checks import (
    CATEGORIES,
    CHECKS,
    Category,
    Check,
    CheckContext,
    CheckResult,
    IntentKind,
    classify,
)
from taos.risk.snapshot import RiskLimits, RiskSnapshot

_log = logging.getLogger("taos.risk")


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    intent_kind: IntentKind
    failed_check: str | None
    failure_category: Category | None
    checks: tuple[CheckResult, ...]
    config_hash: str
    kill_triggers: tuple[str, ...] = ()

    @property
    def cooldown(self) -> bool:
        """Penolakan transient menunda order baru sementara (PRD 8.3)."""
        return not self.approved and self.failure_category == "transient"

    @property
    def reason(self) -> str:
        if self.approved:
            return "approved"
        failed = next(c for c in self.checks if c.name == self.failed_check)
        return f"{failed.name}: {failed.detail}"

    def details_json(self) -> str:
        """Nilai vs batas per pemeriksaan untuk `risk_decisions.details_json` (FR-RISK-05)."""
        return json.dumps(
            [
                {
                    "check": c.name,
                    "passed": c.passed,
                    "applicable": c.applicable,
                    "category": c.category,
                    "value": c.value,
                    "limit": c.limit,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
            ensure_ascii=False,
        )


class RiskEngine:
    def __init__(self, limits: RiskLimits, *, config_hash: str) -> None:
        self._limits = limits
        self._config_hash = config_hash

    @property
    def limits(self) -> RiskLimits:
        return self._limits

    @property
    def config_hash(self) -> str:
        return self._config_hash

    def evaluate(self, intent: OrderIntent, snapshot: RiskSnapshot) -> RiskDecision:
        kind = classify(intent)
        context = CheckContext(intent=intent, snap=snapshot, limits=self._limits, kind=kind)
        results = tuple(_run(name, check, context) for name, check in CHECKS)
        failed = next((r for r in results if not r.passed), None)
        triggers = tuple(r.name for r in results if r.trips_kill)
        return RiskDecision(
            approved=failed is None,
            intent_kind=kind,
            failed_check=failed.name if failed else None,
            failure_category=failed.category if failed else None,
            checks=results,
            config_hash=self._config_hash,
            kill_triggers=triggers,
        )


def _run(name: str, check: Check, context: CheckContext) -> CheckResult:
    try:
        return check(context)
    except Exception as exc:
        # Fail-closed (FR-RISK-04, invarian 8.4 nomor 3): pemeriksaan yang error = gagal.
        _log.exception("risk check %s raised", name)
        return CheckResult(
            name, False, CATEGORIES[name], detail=f"check raised {type(exc).__name__}"
        )
