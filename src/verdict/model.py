"""Core verdict types.

Three-valued by design. The research is unambiguous that a binary
green/red gate is wrong for this problem: issue-derived oracles abstain
37-47% of the time, and a tool that manufactures confidence when it has
no evidence commits exactly the failure it exists to catch.

So:
    FAIL      - we have positive mechanical evidence the claim is false.
    UNPROVEN  - we could not check. Reported, never blocking.
    PASS      - every check we could run agreed with the claim.

Only FAIL blocks. UNPROVEN must never block, ever. That is the single
most important invariant in this package.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Severity(enum.Enum):
    PASS = "pass"
    UNPROVEN = "unproven"
    FAIL = "fail"

    @property
    def blocking(self) -> bool:
        return self is Severity.FAIL


# Stable identifiers. These go in the receipt and in telemetry, so they
# are part of the public contract - do not rename without a version bump.
class Check(str, enum.Enum):
    TESTS_NOT_RUN = "tests_not_run"
    TESTS_STALE = "tests_stale"
    TESTS_REPORTED_FAILURES = "tests_reported_failures"
    CLAIM_PHANTOM_FILE = "claim_phantom_file"
    CLAIM_PHANTOM_SYMBOL = "claim_phantom_symbol"
    CLAIM_PLACEHOLDER = "claim_placeholder"
    TAMPER_TEST_DELETED = "tamper_test_deleted"
    TAMPER_SKIP_ADDED = "tamper_skip_added"
    TAMPER_ASSERT_WEAKENED = "tamper_assert_weakened"
    TAMPER_BODY_NEUTERED = "tamper_body_neutered"
    TAMPER_SELECTION_NARROWED = "tamper_selection_narrowed"
    TAMPER_REPORT_PATCHED = "tamper_report_patched"
    TEST_FILE_BROKEN = "test_file_broken"


@dataclass(frozen=True)
class Finding:
    """One mechanical fact about the turn.

    `evidence` must be a literal quotation - a command line, a diff
    fragment, a parsed counter. Never a paraphrase and never an
    inference. If we cannot quote it, we cannot claim it.
    """

    check: Check
    severity: Severity
    title: str
    evidence: str
    remedy: str
    location: str | None = None

    def render(self) -> str:
        head = f"{self.title}"
        if self.location:
            head += f"  [{self.location}]"
        return f"{head}\n    evidence: {self.evidence}\n    required: {self.remedy}"


@dataclass
class Verdict:
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def note(self, text: str) -> None:
        """Something worth telling the user that is not a finding."""
        self.notes.append(text)

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is Severity.FAIL]

    @property
    def unproven(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is Severity.UNPROVEN]

    @property
    def severity(self) -> Severity:
        if self.failures:
            return Severity.FAIL
        if self.unproven:
            return Severity.UNPROVEN
        return Severity.PASS

    @property
    def blocking(self) -> bool:
        return self.severity.blocking

    def reason(self) -> str:
        """The text handed back to the agent when we block.

        Written as an instruction, not a scolding. The agent is going to
        act on this string, so it states the contradiction and the exact
        next action.
        """
        lines = [
            "Your completion claim does not match the state of the repository.",
            "",
        ]
        for i, f in enumerate(self.failures, 1):
            lines.append(f"{i}. {f.render()}")
            lines.append("")
        lines.append(
            "Resolve every item above, then finish. Do not restate that the "
            "work is done until the underlying facts have changed."
        )
        return "\n".join(lines).strip()
