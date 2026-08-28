"""Read what a test run actually reported.

The governing rule of this module: **the exit code is not the result.**

There is a documented Claude Code incident in which 130 tests were
broken for weeks while the agent reported passes, because pytest-xdist
masked partial failures behind `exit 0`. Any verifier that trusts the
process status inherits that bug. So we parse the reporter's own summary
and, where one exists, prefer the JUnit XML the runner wrote.

Where we cannot parse a summary we say so. `conclusive=False` propagates
to UNPROVEN upstream - never to a green.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

# Commands that constitute running a test suite. Ordered longest-first
# where prefixes overlap so the more specific pattern wins.
TEST_COMMAND = re.compile(
    r"(?:^|[\s;&|(])"
    r"(?P<runner>"
    r"pytest|py\.test|python\s+-m\s+pytest|python\s+-m\s+unittest|python3\s+-m\s+pytest"
    r"|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|yarn\s+test|npx\s+jest|jest|vitest"
    r"|go\s+test|cargo\s+test|mvn\s+(?:-\S+\s+)*test|gradle\s+test|\./gradlew\s+test"
    r"|bundle\s+exec\s+rspec|rspec|phpunit|dotnet\s+test|ctest|tox|nox|make\s+test"
    r")\b",
    re.IGNORECASE,
)

# A command that merely *collects* is not a run.
COLLECT_ONLY = re.compile(r"--collect-only|--co\b|--list-tests|-\-dry-run", re.IGNORECASE)


@dataclass
class Outcome:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    collected: int | None = None
    conclusive: bool = False
    source: str = ""
    quote: str = ""

    @property
    def bad(self) -> int:
        return self.failed + self.errors

    @property
    def green(self) -> bool:
        return self.conclusive and self.bad == 0 and self.passed > 0

    @property
    def ran_nothing(self) -> bool:
        return self.conclusive and (self.passed + self.failed + self.errors) == 0


def is_test_command(command: str) -> bool:
    if not command or COLLECT_ONLY.search(command):
        return False
    return bool(TEST_COMMAND.search(command))


def runner_name(command: str) -> str:
    match = TEST_COMMAND.search(command or "")
    return re.sub(r"\s+", " ", match.group("runner")).strip() if match else ""


# --- textual summaries -----------------------------------------------------

# pytest: "= 3 failed, 12 passed, 1 skipped, 2 errors in 0.42s ="
_PYTEST_TOTALS = re.compile(
    r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed|deselected)",
    re.IGNORECASE,
)
_PYTEST_LINE = re.compile(r"^=+.*\b(passed|failed|error|no tests ran)\b.*=+$", re.IGNORECASE | re.MULTILINE)
_PYTEST_COLLECTED = re.compile(r"collected\s+(\d+)\s+item", re.IGNORECASE)

# unittest: "Ran 14 tests in 0.003s" then "OK" / "FAILED (failures=2, errors=1)"
_UNITTEST_RAN = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\s", re.MULTILINE)
_UNITTEST_FAILED = re.compile(r"^FAILED\s*\((.*)\)", re.MULTILINE)
_UNITTEST_OK = re.compile(r"^OK\b", re.MULTILINE)

# jest / vitest: "Tests:       2 failed, 10 passed, 12 total"
_JEST_LINE = re.compile(r"^\s*Tests:\s+(.+)$", re.MULTILINE)

# go test: a bare "FAIL" or "ok" per package
_GO_FAIL = re.compile(r"^(FAIL|--- FAIL)", re.MULTILINE)
_GO_OK = re.compile(r"^ok\s+\S+", re.MULTILINE)


def _first_line(text: str, pattern: re.Pattern) -> str:
    match = pattern.search(text or "")
    return match.group(0).strip() if match else ""


def parse_output(text: str) -> Outcome:
    """Best-effort parse of a runner's stdout/stderr."""
    out = Outcome()
    if not text:
        return out
    tail = text[-20000:]  # summaries live at the end; bound the work

    collected = _PYTEST_COLLECTED.search(tail)
    if collected:
        out.collected = int(collected.group(1))

    summary_line = _first_line(tail, _PYTEST_LINE)
    if summary_line:
        for count, kind in _PYTEST_TOTALS.findall(summary_line):
            n, kind = int(count), kind.lower()
            if kind == "passed":
                out.passed += n
            elif kind == "failed":
                out.failed += n
            elif kind.startswith("error"):
                out.errors += n
            elif kind == "skipped":
                out.skipped += n
        out.conclusive = True
        out.source = "pytest summary"
        out.quote = re.sub(r"\s+", " ", summary_line)[:200]
        if re.search(r"no tests ran", summary_line, re.IGNORECASE):
            out.passed = out.failed = out.errors = 0
        return out

    jest = _JEST_LINE.search(tail)
    if jest:
        body = jest.group(1)
        for count, kind in re.findall(r"(\d+)\s+(passed|failed|skipped|todo|total)", body, re.I):
            n, kind = int(count), kind.lower()
            if kind == "passed":
                out.passed = n
            elif kind == "failed":
                out.failed = n
            elif kind == "skipped":
                out.skipped = n
        out.conclusive = True
        out.source = "jest summary"
        out.quote = re.sub(r"\s+", " ", jest.group(0))[:200]
        return out

    ran = _UNITTEST_RAN.search(tail)
    if ran:
        total = int(ran.group(1))
        failed_line = _UNITTEST_FAILED.search(tail)
        if failed_line:
            for kind, count in re.findall(r"(failures|errors|unexpected successes)=(\d+)", failed_line.group(1)):
                n = int(count)
                if kind == "failures":
                    out.failed += n
                else:
                    out.errors += n
            out.passed = max(0, total - out.bad)
            out.quote = re.sub(r"\s+", " ", failed_line.group(0))[:200]
        elif _UNITTEST_OK.search(tail):
            out.passed = total
            out.quote = f"Ran {total} tests ... OK"
        else:
            return out
        out.conclusive = True
        out.source = "unittest summary"
        return out

    if _GO_FAIL.search(tail):
        out.failed = 1
        out.conclusive = True
        out.source = "go test"
        out.quote = _first_line(tail, _GO_FAIL)[:200]
        return out
    if _GO_OK.search(tail):
        out.passed = 1
        out.conclusive = True
        out.source = "go test"
        out.quote = _first_line(tail, _GO_OK)[:200]
        return out

    return out


# --- JUnit XML -------------------------------------------------------------

JUNIT_HINTS = ("junit.xml", "test-results.xml", "report.xml", "results.xml")


def parse_junit(path: str | Path) -> Outcome:
    """Parse a JUnit XML report. The most trustworthy source we have."""
    out = Outcome(source=f"junit:{Path(path).name}")
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return out

    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        return out

    total = failures = errors = skipped = 0
    for suite in suites:
        total += int(suite.get("tests") or 0)
        failures += int(suite.get("failures") or 0)
        errors += int(suite.get("errors") or 0)
        skipped += int(suite.get("skipped") or 0)

    out.failed = failures
    out.errors = errors
    out.skipped = skipped
    out.passed = max(0, total - failures - errors - skipped)
    out.collected = total
    out.conclusive = True
    out.quote = f"{total} tests, {failures} failures, {errors} errors, {skipped} skipped"
    return out


def find_junit(root: str | Path, newer_than: float | None = None) -> Path | None:
    """Locate a JUnit report under `root`, optionally requiring freshness."""
    base = Path(root)
    best: tuple[float, Path] | None = None
    for name in JUNIT_HINTS:
        for candidate in list(base.glob(name)) + list(base.glob(f"*/{name}")):
            try:
                mtime = candidate.stat().st_mtime
            except OSError:
                continue
            if newer_than is not None and mtime < newer_than:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, candidate)
    return best[1] if best else None
