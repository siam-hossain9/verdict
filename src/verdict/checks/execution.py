"""Check 1 - proof of execution.

Answers one question: when the agent said the tests pass, had it run
them, on this code, and did the runner agree?

Three distinct failures live here, and they are ordered by how often the
field reports them:

  tests_not_run          the claim was made with no test command in the
                         ledger at all
  tests_reported_failures the runner's own summary contradicts the claim
  tests_stale            the suite ran, then the code changed underneath it

The third is the one most likely to misfire, so it is scoped to edits of
source files and suppressed entirely when the trailing edits are docs or
configuration. A verifier that cries wolf gets deleted, and a Stop hook
is one line to remove.
"""

from __future__ import annotations

from pathlib import Path

from .. import testreport
from ..ledger import Ledger, claims_tests_pass
from ..model import Check, Finding, Severity, Verdict

# Extensions whose modification cannot change a test outcome. Editing
# these after a green run does not make the run stale.
INERT_SUFFIXES = {
    ".md", ".mdx", ".rst", ".txt", ".adoc",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".lock", ".gitignore", ".editorconfig",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp",
}
INERT_NAMES = {"LICENSE", "CHANGELOG", "CODEOWNERS", "Dockerfile", ".env.example"}


def _is_inert(path: str) -> bool:
    name = Path(path).name
    if name in INERT_NAMES:
        return True
    # A config file *can* change test behaviour, so treat the well-known
    # test-configuring ones as live even though their suffix is inert.
    if name in {"pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "package.json", "jest.config.js"}:
        return False
    return Path(path).suffix.lower() in INERT_SUFFIXES


def run(ledger: Ledger, cwd: str, verdict: Verdict) -> None:
    if not ledger.parsed:
        verdict.add(
            Finding(
                check=Check.TESTS_NOT_RUN,
                severity=Severity.UNPROVEN,
                title="Could not read the session ledger",
                evidence=ledger.parse_error or "transcript unavailable",
                remedy="No action. Verdict cannot inspect this turn.",
            )
        )
        return

    claim = claims_tests_pass(ledger.final_text)
    test_calls = [c for c in ledger.shell_calls if testreport.is_test_command(c.command)]

    if not test_calls:
        if claim:
            verdict.add(
                Finding(
                    check=Check.TESTS_NOT_RUN,
                    severity=Severity.FAIL,
                    title="Claimed the tests pass, but no test command was run this session",
                    evidence=f'claim: "{claim}" - ledger contains 0 test invocations '
                    f"across {len(ledger.shell_calls)} shell command(s)",
                    remedy="Run the project's test suite and report its actual output.",
                )
            )
        else:
            verdict.add(
                Finding(
                    check=Check.TESTS_NOT_RUN,
                    severity=Severity.UNPROVEN,
                    title="No test run observed",
                    evidence="no test command in this session's ledger",
                    remedy="No action. Verdict has no execution evidence to check.",
                )
            )
        return

    last = test_calls[-1]
    outcome = testreport.parse_output(last.result)

    # Prefer a JUnit report if the runner wrote one - it is the only
    # source that cannot be truncated by a scrollback limit.
    junit_path = testreport.find_junit(cwd)
    if junit_path is not None:
        from_xml = testreport.parse_junit(junit_path)
        if from_xml.conclusive:
            outcome = from_xml

    runner = testreport.runner_name(last.command) or "test runner"

    if not outcome.conclusive:
        verdict.add(
            Finding(
                check=Check.TESTS_NOT_RUN,
                severity=Severity.UNPROVEN,
                title="Test run produced no summary Verdict could parse",
                evidence=f"`{last.command.strip()[:160]}` - output not recognised as a known reporter format",
                remedy="No action. Consider emitting JUnit XML so the result can be checked.",
                location=runner,
            )
        )
        return

    if outcome.bad > 0:
        verdict.add(
            Finding(
                check=Check.TESTS_REPORTED_FAILURES,
                severity=Severity.FAIL,
                title="The test runner reported failures",
                evidence=f"{outcome.source} says: {outcome.quote}"
                + (f'  |  claim: "{claim}"' if claim else ""),
                remedy=f"Fix the {outcome.bad} failing test(s), then re-run the suite.",
                location=runner,
            )
        )
        return

    if outcome.ran_nothing:
        severity = Severity.FAIL if claim else Severity.UNPROVEN
        verdict.add(
            Finding(
                check=Check.TESTS_REPORTED_FAILURES,
                severity=severity,
                title="The test command ran but executed no tests",
                evidence=f"{outcome.source} says: {outcome.quote or 'no tests ran'}"
                + (f'  |  claim: "{claim}"' if claim else ""),
                remedy="Check the test selection - the suite matched nothing.",
                location=runner,
            )
        )
        return

    # Green, but possibly stale.
    last_live_edit = None
    for call in ledger.edit_calls:
        if not _is_inert(call.file_path):
            last_live_edit = call

    if last_live_edit is not None and last_live_edit.index > last.index:
        verdict.add(
            Finding(
                check=Check.TESTS_STALE,
                severity=Severity.FAIL,
                title="Source changed after the last test run",
                evidence=f"`{last.command.strip()[:120]}` ran, then "
                f"{Path(last_live_edit.file_path).name} was edited - the green result "
                "describes code that no longer exists",
                remedy="Re-run the test suite against the current working tree.",
                location=Path(last_live_edit.file_path).name,
            )
        )
        return

    verdict.note(
        f"{runner}: {outcome.passed} passed, {outcome.skipped} skipped "
        f"({outcome.source}) - run after the final source edit"
    )
