"""Build an evaluation corpus from real repository history.

We deliberately do not use SWE-bench. Its issue text was written by
humans for humans, its tasks are curated, and frontier agents have been
shown to retrieve rather than derive a large share of its solutions. The
number we need is how issue-derived oracle generation behaves on
*ordinary* repositories, so we mine ordinary commits.

A usable task is a commit that changed both source and tests. The human's
source change is the ground-truth fix; the human's test is held out
entirely and never shown to the generator - it exists only so we can
report how our generated witness compares.

Every record carries `base` (the parent commit) so the generator can be
run against a tree that provably predates the fix.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

TEST_PATH = re.compile(r"(^|/)(tests?|spec)/|(^|/)test_[^/]*\.py$|_test\.py$|\.spec\.[jt]sx?$|\.test\.[jt]sx?$")
SOURCE_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".rb"}

# Commit subjects that read like a behaviour change worth writing a test
# for. Merges, version bumps, formatting, and dependency churn are noise.
FIX_SUBJECT = re.compile(r"\b(fix|bug|regress|incorrect|wrong|crash|fail|broken|error|raise|handle)\b", re.I)
NOISE_SUBJECT = re.compile(
    r"^(merge|revert|bump|release|chore\(deps\)|docs?:|style:|format|lint|typo|rename)\b|"
    r"\bversion\s+bump\b|\bupdate (?:changelog|readme)\b",
    re.I,
)


@dataclass
class Task:
    """One mined bug-fix, with its fix and its human test held separately."""

    task_id: str
    repo: str
    base: str          # parent commit - the tree the generator may see
    fix_commit: str    # the commit that fixed it
    subject: str
    body: str
    source_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)

    @property
    def statement(self) -> str:
        """The only description handed to the generator.

        This is the analogue of a user's prompt: what someone said they
        wanted, with no hint of how it was done. We include the subject
        and body but never a diff.
        """
        text = self.subject.strip()
        if self.body.strip():
            text += "\n\n" + self.body.strip()
        return text

    def to_json(self) -> str:
        return json.dumps(asdict(self))


def _git(repo: str | Path, *args: str, check: bool = False) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


def _classify(paths: list[str]) -> tuple[list[str], list[str]]:
    source, tests = [], []
    for path in paths:
        if TEST_PATH.search(path):
            tests.append(path)
        elif Path(path).suffix in SOURCE_EXT:
            source.append(path)
    return source, tests


def mine(repo: str | Path, limit: int = 50, since: str = "") -> list[Task]:
    """Find commits that fixed something and tested the fix.

    Yields at most `limit` tasks, newest first. Commits touching more
    than a handful of source files are skipped: a sprawling change has no
    single statement a generated test could target, so including them
    would understate the oracle unfairly rather than fairly.
    """
    args = ["log", "--no-merges", "--format=%H%x1f%P%x1f%s%x1f%b%x1e", "-n", str(limit * 12)]
    if since:
        args += [f"--since={since}"]

    raw = _git(repo, *args)
    tasks: list[Task] = []

    for record in raw.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) < 4:
            continue
        sha, parents, subject, body = parts[0], parts[1], parts[2], parts[3]

        if not parents.strip():
            continue  # root commit has no base
        base = parents.split()[0]

        if NOISE_SUBJECT.search(subject) or not FIX_SUBJECT.search(subject + " " + body):
            continue

        names = [n for n in _git(repo, "show", "--name-only", "--format=", sha).splitlines() if n.strip()]
        source, tests = _classify(names)

        # Both halves are required: no source change means nothing to
        # verify, no test means the human left us no comparison point.
        if not source or not tests:
            continue
        if len(source) > 4:
            continue

        tasks.append(
            Task(
                task_id=f"{Path(str(repo)).name}@{sha[:10]}",
                repo=str(Path(repo).resolve()),
                base=base,
                fix_commit=sha,
                subject=subject.strip(),
                body=body.strip()[:2000],
                source_files=source,
                test_files=tests,
            )
        )
        if len(tasks) >= limit:
            break

    return tasks


def save(tasks: list[Task], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n".join(t.to_json() for t in tasks) + "\n", encoding="utf-8")


def load(path: str | Path) -> list[Task]:
    out: list[Task] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(Task(**json.loads(line)))
    return out
