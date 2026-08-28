"""The check suite.

Order matters only for readability of the output; the checks are
independent. Each is wrapped so that a crash inside one check degrades
that check to UNPROVEN instead of taking down the hook. Verdict failing
open is an inconvenience; Verdict breaking someone's session is a
uninstall.
"""

from __future__ import annotations

import traceback

from ..ledger import Ledger
from ..model import Check, Finding, Severity, Verdict
from . import claim, execution, tamper

CHECKS = (
    ("execution", execution.run),
    ("claim", claim.run),
    ("tamper", tamper.run),
)


def run_all(ledger: Ledger, cwd: str, verdict: Verdict, *, debug: bool = False) -> None:
    for name, fn in CHECKS:
        try:
            fn(ledger, cwd, verdict)
        except Exception as exc:  # noqa: BLE001 - deliberate: never break the session
            detail = traceback.format_exc(limit=3) if debug else f"{type(exc).__name__}: {exc}"
            verdict.add(
                Finding(
                    check=Check.TESTS_NOT_RUN,
                    severity=Severity.UNPROVEN,
                    title=f"The {name} check could not complete",
                    evidence=detail.strip()[:300],
                    remedy="No action. This is a Verdict bug, not a finding about your work.",
                )
            )


__all__ = ["run_all", "CHECKS"]
