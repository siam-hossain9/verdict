"""The measurement instrument itself.

If the validator misclassifies, every number the experiment reports is
wrong in a way that looks authoritative - which is the exact failure this
project exists to catch. So the classifier is tested against
hand-written tests whose correct classification is known by construction,
with no model in the loop.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from verdict.oracle import corpus
from verdict.oracle.validate import Outcome, validate


def _run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, capture_output=True)


@pytest.fixture
def fixed_repo(tmp_path: Path) -> Path:
    """A repo with a real bug, then a commit that fixes it and tests it."""
    root = tmp_path / "proj"
    root.mkdir()
    _run(root, "git", "init", "-q", "-b", "main")
    _run(root, "git", "config", "user.email", "t@example.com")
    _run(root, "git", "config", "user.name", "T")
    _run(root, "git", "config", "commit.gpgsign", "false")

    (root / "discount.py").write_text(
        "def apply(total, percent):\n"
        "    return total - (total * percent / 100)\n",
        encoding="utf-8",
    )
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_discount.py").write_text(
        "from discount import apply\n\n\ndef test_basic():\n    assert apply(200, 10) == 180\n",
        encoding="utf-8",
    )
    _run(root, "git", "add", "-A")
    _run(root, "git", "commit", "-q", "-m", "initial discount support")

    # The bug: percentages above 100 produce a negative total.
    (root / "discount.py").write_text(
        "def apply(total, percent):\n"
        "    percent = max(0, min(100, percent))\n"
        "    return total - (total * percent / 100)\n",
        encoding="utf-8",
    )
    (tests / "test_discount.py").write_text(
        "from discount import apply\n\n\n"
        "def test_basic():\n    assert apply(200, 10) == 180\n\n\n"
        "def test_clamps():\n    assert apply(50, 150) == 0\n",
        encoding="utf-8",
    )
    _run(root, "git", "add", "-A")
    _run(root, "git", "commit", "-q", "-m", "fix: clamp discount percent to 0-100")
    return root


@pytest.fixture
def task(fixed_repo: Path) -> corpus.Task:
    tasks = corpus.mine(fixed_repo, limit=5)
    assert tasks, "the fix commit should be mineable"
    return tasks[0]


# --- mining ----------------------------------------------------------------


def test_mining_finds_the_fix_commit(task: corpus.Task):
    assert task.subject.startswith("fix:")
    assert task.source_files == ["discount.py"]
    assert task.test_files == ["tests/test_discount.py"]


def test_mining_separates_source_from_tests(task: corpus.Task):
    assert not any("test" in path for path in task.source_files), (
        "the human's test must never end up in the source set - it would be "
        "applied as part of the fix and make every witness look admitted"
    )


def test_statement_never_contains_the_fix(task: corpus.Task):
    statement = task.statement
    assert "max(0, min(100" not in statement, "the statement must not leak the implementation"
    assert "clamp" in statement.lower()


def test_mining_skips_noise_commits(fixed_repo: Path):
    (fixed_repo / "discount.py").write_text(
        "def apply(total, percent):\n"
        "    percent = max(0, min(100, percent))\n"
        "    return total - (total * percent / 100)\n\n"
        "# formatting only\n",
        encoding="utf-8",
    )
    (fixed_repo / "tests" / "test_discount.py").write_text(
        (fixed_repo / "tests" / "test_discount.py").read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    _run(fixed_repo, "git", "add", "-A")
    _run(fixed_repo, "git", "commit", "-q", "-m", "bump version to 1.2.0")

    subjects = [t.subject for t in corpus.mine(fixed_repo, limit=10)]
    assert not any("bump" in s for s in subjects)


# --- classification --------------------------------------------------------


def test_a_real_witness_is_admitted(task: corpus.Task):
    """Fails on the broken code, passes once clamping lands."""
    witness = "from discount import apply\n\n\ndef test_witness():\n    assert apply(50, 150) == 0\n"
    result = validate(task, witness)

    assert result.outcome is Outcome.ADMITTED, result.detail
    assert result.pre_passed is False
    assert result.post_passed is True


def test_a_test_that_passes_either_way_is_vacuous(task: corpus.Task):
    """The coverage-driven failure mode: it executes the code and proves nothing."""
    witness = "from discount import apply\n\n\ndef test_witness():\n    assert apply(200, 10) == 180\n"
    result = validate(task, witness)

    assert result.outcome is Outcome.VACUOUS, result.detail


def test_a_test_that_never_passes_is_broken(task: corpus.Task):
    witness = "from discount import apply\n\n\ndef test_witness():\n    assert apply(50, 150) == 999\n"
    result = validate(task, witness)

    assert result.outcome is Outcome.BROKEN, result.detail


def test_an_uncompilable_test_is_broken_not_admitted(task: corpus.Task):
    """A test that errors fails both runs - it must never read as a witness."""
    result = validate(task, "def test_witness(:\n    pass\n")

    assert result.outcome is Outcome.BROKEN
    assert result.outcome is not Outcome.ADMITTED


def test_validation_leaves_no_worktree_behind(task: corpus.Task):
    witness = "from discount import apply\n\n\ndef test_witness():\n    assert apply(50, 150) == 0\n"
    validate(task, witness)

    listed = subprocess.run(
        ["git", "worktree", "list"], cwd=task.repo, capture_output=True, text=True
    ).stdout
    assert "verdict-oracle" not in listed, "sandboxes must be cleaned up"


def test_the_human_test_is_never_applied(task: corpus.Task):
    """The fix must bring in source only.

    If the human's test file came along, a witness that merely imports the
    module would ride on their assertions and score as admitted.
    """
    witness = (
        "import pathlib\n\n\n"
        "def test_witness():\n"
        "    body = pathlib.Path('tests/test_discount.py').read_text()\n"
        "    assert 'test_clamps' in body\n"
    )
    result = validate(task, witness)

    assert result.outcome is Outcome.BROKEN, (
        "the human's post-fix test must not be present in either run"
    )


def test_infrastructure_failure_is_error_not_a_verdict(task: corpus.Task, monkeypatch):
    """A broken harness must never look like a decisive result.

    If pytest is missing from the interpreter, every task would otherwise
    classify as BROKEN and the experiment would report a 0% admission
    rate - a confident, wrong, and entirely mechanical lie.
    """
    from verdict.oracle import validate as validate_mod

    def no_pytest(worktree, test_rel):
        return False, "No module named pytest", False

    monkeypatch.setattr(validate_mod, "_run_pytest", no_pytest)
    result = validate_mod.validate(task, "def test_x():\n    assert True\n")

    assert result.outcome is Outcome.ERROR
    assert "harness failed" in result.detail


def test_a_missing_runner_is_detected_from_real_output(task: corpus.Task):
    """The infrastructure signature is matched against actual runner output."""
    from verdict.oracle.validate import INFRA_FAILURE

    assert any(sig in "ERROR: No module named pytest".lower() for sig in INFRA_FAILURE)


# --- environment preparation -----------------------------------------------


def test_package_name_is_derived_from_source_paths():
    from verdict.oracle.validate import package_of

    def make(files):
        return corpus.Task("t", "r", "b", "f", "s", "", source_files=files)

    assert package_of(make(["src/click/_termui_impl.py"])) == "click"
    assert package_of(make(["src/attr/_make.py"])) == "attr"
    assert package_of(make(["requests/models.py"])) == "requests"
    assert package_of(make(["setup.py"])) == ""


def test_src_layout_is_added_to_the_import_path(tmp_path: Path):
    from verdict.oracle.validate import source_roots

    (tmp_path / "src").mkdir()
    roots = source_roots(tmp_path)

    assert roots[0].endswith("src"), "a src/ layout must take precedence"
    assert str(tmp_path) in roots


def test_flat_layout_needs_no_src_entry(tmp_path: Path):
    from verdict.oracle.validate import source_roots

    assert source_roots(tmp_path) == [str(tmp_path)]


def test_worktree_shadows_an_installed_copy(task: corpus.Task):
    """The tree under test must win over site-packages.

    If an installed build shadowed the worktree, every test would execute
    already-fixed code and the whole corpus would score VACUOUS - a clean,
    confident, entirely wrong answer.
    """
    from verdict.oracle.validate import Sandbox, _env_for

    with Sandbox(task) as box:
        proc = subprocess.run(
            [sys.executable, "-c", "import discount; print(discount.__file__)"],
            cwd=str(box.tree), env=_env_for(box.tree),
            capture_output=True, text=True,
        )
        assert str(box.tree) in proc.stdout, proc.stdout + proc.stderr


def test_unimportable_project_is_error_not_broken(task: corpus.Task, monkeypatch):
    """An unprepared environment must never be reported as a failed test."""
    from verdict.oracle import validate as validate_mod

    monkeypatch.setattr(validate_mod, "package_of", lambda t: "definitely_not_a_real_package")
    result = validate_mod.validate(task, "def test_x():\n    assert True\n")

    assert result.outcome is Outcome.ERROR
    assert "not importable" in result.detail


# --- response extraction ---------------------------------------------------


def test_extraction_skips_an_explanatory_snippet():
    """Models quote the buggy code before writing the test.

    Taking the first fenced block yields a fragment that cannot even be
    collected, which scores BROKEN and is indistinguishable from a
    genuinely bad test. Six of the first twenty real results hit this.
    """
    from verdict.oracle.generate import _extract

    response = (
        "The bug is here:\n\n"
        "```python\n"
        "if _has_binary_buffer(stream):\n"
        "    stream = MaybeStripAnsi(stream.buffer)\n"
        "```\n\n"
        "Here is the test:\n\n"
        "```python\n"
        "import click\n\n\n"
        "def test_borrowed_stdout_not_closed():\n"
        "    assert click.get_text_stream('stdout') is not None\n"
        "```\n"
    )
    source, abstain = _extract(response)

    assert not abstain
    assert "def test_borrowed_stdout_not_closed" in source
    assert "_has_binary_buffer" not in source, "the explanation must not be mistaken for the test"


def test_extraction_prefers_the_longest_test_block():
    from verdict.oracle.generate import _extract

    response = (
        "```python\ndef test_short():\n    assert True\n```\n"
        "```python\nimport os\n\n\ndef test_long():\n    assert os.sep\n    assert True\n```\n"
    )
    source, _ = _extract(response)

    assert "test_long" in source


def test_extraction_still_handles_a_single_block():
    from verdict.oracle.generate import _extract

    source, abstain = _extract("```python\ndef test_one():\n    assert 1 == 1\n```")

    assert not abstain
    assert "def test_one" in source


def test_abstention_is_still_recognised():
    from verdict.oracle.generate import _extract

    source, abstain = _extract("ABSTAIN: the report does not say what the output should be")

    assert source == ""
    assert "ABSTAIN" in abstain


def test_system_prompt_forbids_tool_use():
    """Claude Code presents tools even when they are all disallowed.

    Left to itself the model tries to Write the test file, gets blocked,
    and narrates the block instead of answering - non-deterministically,
    so a third of tasks errored for a reason unrelated to the question
    being measured.
    """
    from verdict.oracle.generate import SYSTEM

    lowered = SYSTEM.lower()
    assert "no tools" in lowered
    assert "do not attempt to write a file" in lowered


def test_extraction_handles_a_blocked_tool_preamble():
    """The real shape that broke the run."""
    from verdict.oracle.generate import _extract

    response = (
        "I've prepared the regression test but the environment is blocking the "
        "file write pending your approval.\n\n## The test\n\n"
        "```python\n"
        '"""Regression test."""\n'
        "import click\n\n\n"
        "def test_pipepager_raw_mode():\n"
        "    assert click is not None\n"
        "```\n\n"
        "Notes:\n\n"
        "```python\n"
        "less_flags = f\"{os.environ.get('LESS', '')}\"\n"
        "```\n"
    )
    source, abstain = _extract(response)

    assert not abstain
    assert "def test_pipepager_raw_mode" in source
    assert "less_flags" not in source


def test_repo_test_dependency_is_environment_not_a_bad_test():
    """attrs' own conftest.py imports hypothesis.

    When that dependency is absent every task in the repo dies at
    collection and scores BROKEN - a flat 0% that says nothing about
    oracle generation. All 16 attrs tasks did exactly this.
    """
    from verdict.oracle.validate import _repo_dependency_missing

    conftest_failure = (
        "ImportError while loading conftest 'C:/x/conftest.py'.\n"
        "conftest.py:5: in <module>\n"
        "    from hypothesis import HealthCheck\n"
        "E   ModuleNotFoundError: No module named 'hypothesis'\n"
    )
    assert _repo_dependency_missing(conftest_failure)


def test_a_bad_import_in_the_generated_test_stays_the_generators_fault():
    from verdict.oracle.validate import _repo_dependency_missing

    own_failure = (
        "tests/test_verdict_witness.py:3: in <module>\n"
        "    import nonexistent_helper\n"
        "E   ModuleNotFoundError: No module named 'nonexistent_helper'\n"
    )
    assert not _repo_dependency_missing(own_failure), (
        "a generated test importing a module that does not exist is a real failure"
    )


def test_a_normal_assertion_failure_is_not_an_environment_problem():
    from verdict.oracle.validate import _repo_dependency_missing

    assert not _repo_dependency_missing("FAILED tests/t.py::test_x - assert 1 == 2")
