"""Decide whether a generated test is a real witness.

A witness must do exactly one thing: **fail before the fix and pass
after it.** That is the whole definition, and it is what makes the oracle
non-circular - the test is written against a tree that predates the fix,
then judged by whether the fix changes its outcome.

Four outcomes, and the uninteresting ones matter as much as the good one:

  ADMITTED  fails pre, passes post          - a real witness
  VACUOUS   passes pre and post             - proves nothing; this is the
                                              failure mode of coverage-
                                              driven generation
  BROKEN    fails pre and post              - the test is wrong, or asks
                                              for behaviour nobody built
  ERROR     could not be executed at all

Reporting VACUOUS separately is the point of the experiment. A generator
that scores well only by writing tests which pass everywhere would look
successful under any metric that just counts "test ran green."
"""

from __future__ import annotations

import enum
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from .corpus import Task

RUN_TIMEOUT = 180

# `git worktree add/remove` takes a repository-level lock, so concurrent
# calls against the same repo can fail. Generation is the slow part and
# runs unlocked; these operations take milliseconds, so serializing them
# costs nothing.
_WORKTREE_LOCK = threading.Lock()


class Outcome(enum.Enum):
    ADMITTED = "admitted"
    VACUOUS = "vacuous"
    BROKEN = "broken"
    ERROR = "error"


@dataclass
class Result:
    task_id: str
    outcome: Outcome
    detail: str = ""
    pre_passed: bool | None = None
    post_passed: bool | None = None
    test_path: str = ""


def _git(cwd: str | Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


# Signatures of the harness failing, as opposed to the test failing. These
# must never be classified as a verdict: an interpreter without pytest
# would mark every task BROKEN and report a 0% admission rate that looks
# like a decisive result and is actually a broken instrument.
INFRA_FAILURE = (
    "no module named pytest",
    "error: unrecognized arguments",
    "error: usage: pytest",
)


def source_roots(worktree: Path) -> list[str]:
    """Directories that must be importable for the project to load.

    Most modern Python projects use a src/ layout, and a checked-out
    worktree is not pip-installed, so nothing is on sys.path. Without
    this every generated test dies on ImportError and the whole corpus
    scores BROKEN - a decisive-looking result that is entirely an
    artefact of the harness.
    """
    roots = [str(worktree)]
    src = worktree / "src"
    if src.is_dir():
        roots.insert(0, str(src))
    return roots


def _env_for(worktree: Path) -> dict:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    parts = source_roots(worktree) + ([existing] if existing else [])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def package_of(task: Task) -> str:
    """The importable package the task's source lives in."""
    for rel in task.source_files:
        parts = [p for p in Path(rel).parts if p not in (".", "src", "lib")]
        if len(parts) >= 2 and parts[0].isidentifier():
            return parts[0]
    return ""


def importable(worktree: Path, package: str) -> tuple[bool, str]:
    """Can the project under test actually be imported here?"""
    if not package:
        return True, ""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", f"import {package}"],
            cwd=str(worktree),
            env=_env_for(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return False, str(exc)[:200]
    if proc.returncode == 0:
        return True, ""
    return False, (proc.stderr or "").strip().splitlines()[-1][:200] if proc.stderr else "import failed"


def _repo_dependency_missing(output: str) -> bool:
    """Is a collection failure the repo's missing test dependency, not the test's?

    A project's own conftest.py routinely imports things the project needs
    for testing - attrs pulls in hypothesis, for instance. If that import
    fails, every task in the repo dies at collection and scores BROKEN,
    producing a flat 0% that says nothing about oracle generation.

    A missing module raised from the generated test IS the generator's
    fault and stays BROKEN. The distinction is which file raised it.
    """
    if "modulenotfounderror" not in output.lower() and "importerror" not in output.lower():
        return False
    return "conftest.py" in output


def _run_pytest(worktree: Path, test_rel: str) -> tuple[bool, str, bool]:
    """(passed, output, ran).

    `ran` is False when the harness itself failed. Always invoke the
    interpreter running this process - a bare "python" resolves against
    PATH and can silently land on an environment with no pytest.
    """
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", test_rel, "-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=str(worktree),
            env=_env_for(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RUN_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False, "timed out", False
    except OSError as exc:
        return False, f"could not execute: {exc}", False

    output = (proc.stdout or "") + (proc.stderr or "")
    lowered = output.lower()
    if any(sig in lowered for sig in INFRA_FAILURE):
        return False, output[-3000:], False
    if _repo_dependency_missing(output):
        return False, output[-3000:], False

    # Trust the reporter, not the exit status - the same rule the hook uses.
    from .. import testreport

    parsed = testreport.parse_output(output)
    if parsed.conclusive:
        return parsed.bad == 0 and parsed.passed > 0, output[-3000:], True
    # No parseable summary and a nonzero status is a collection error, which
    # is a legitimate test failure, not an infrastructure one.
    return proc.returncode == 0, output[-3000:], True


class Sandbox:
    """A worktree pinned at the task's base commit.

    The generator is handed this path and nothing else. It cannot reach
    the fix, because the fix does not exist in this tree.
    """

    def __init__(self, task: Task):
        self.task = task
        self.root = Path(tempfile.mkdtemp(prefix="verdict-oracle-"))
        self.tree = self.root / "tree"

    def __enter__(self) -> Sandbox:
        with _WORKTREE_LOCK:
            result = _git(self.task.repo, "worktree", "add", "--detach", str(self.tree), self.task.base)
        if result.returncode != 0:
            shutil.rmtree(self.root, ignore_errors=True)
            raise RuntimeError(f"worktree failed: {result.stderr.strip()[:300]}")
        return self

    def __exit__(self, *exc) -> None:
        with _WORKTREE_LOCK:
            _git(self.task.repo, "worktree", "remove", "--force", str(self.tree))
        shutil.rmtree(self.root, ignore_errors=True)

    def apply_fix(self) -> bool:
        """Bring in the human's SOURCE changes only - never their tests."""
        result = _git(self.tree, "checkout", self.task.fix_commit, "--", *self.task.source_files)
        return result.returncode == 0


def validate(task: Task, test_source: str, test_name: str = "test_verdict_witness.py") -> Result:
    """Run a generated test before and after the fix, and classify it."""
    try:
        with Sandbox(task) as box:
            test_rel = f"tests/{test_name}"
            target = box.tree / test_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(test_source, encoding="utf-8")

            package = package_of(task)
            ok, detail = importable(box.tree, package)
            if not ok:
                return Result(task.task_id, Outcome.ERROR,
                              f"`{package}` is not importable in the worktree - "
                              f"environment not prepared: {detail}", test_path=test_rel)

            pre_passed, pre_out, pre_ran = _run_pytest(box.tree, test_rel)
            if not pre_ran:
                return Result(task.task_id, Outcome.ERROR,
                              f"harness failed before the fix: {_tail(pre_out)}", test_path=test_rel)

            if not box.apply_fix():
                return Result(task.task_id, Outcome.ERROR, "could not apply the reference fix",
                              pre_passed=pre_passed, test_path=test_rel)

            post_passed, post_out, post_ran = _run_pytest(box.tree, test_rel)
            if not post_ran:
                return Result(task.task_id, Outcome.ERROR,
                              f"harness failed after the fix: {_tail(post_out)}",
                              pre_passed=pre_passed, test_path=test_rel)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        return Result(task.task_id, Outcome.ERROR, str(exc)[:300])

    if not pre_passed and post_passed:
        outcome, detail = Outcome.ADMITTED, "fails before the fix, passes after"
    elif pre_passed and post_passed:
        outcome, detail = Outcome.VACUOUS, "passes with and without the fix - it discriminates nothing"
    elif not pre_passed and not post_passed:
        outcome, detail = Outcome.BROKEN, f"fails even with the fix applied: {_tail(post_out)}"
    else:
        # Passed before and fails after: the test contradicts the fix.
        outcome, detail = Outcome.BROKEN, "passes before the fix and fails after it"

    return Result(task.task_id, outcome, detail, pre_passed, post_passed, test_rel)


def _tail(output: str) -> str:
    lines = [ln for ln in (output or "").splitlines() if ln.strip()]
    return " / ".join(lines[-2:])[:200] if lines else "no output"
