"""Test-tampering detection, against a real git repository."""

from __future__ import annotations

from pathlib import Path

from conftest import write
from verdict import ledger as ledger_mod
from verdict.checks import tamper
from verdict.model import Check, Severity, Verdict

TESTS = "tests/test_app.py"


def evaluate(repo: Path, transcript=None) -> Verdict:
    led = ledger_mod.load(transcript.path) if transcript else ledger_mod.Ledger()
    verdict = Verdict()
    tamper.run(led, str(repo), verdict)
    return verdict


def checks_of(verdict) -> set:
    return {f.check for f in verdict.findings}


def test_clean_repo_reports_nothing(repo):
    verdict = evaluate(repo)
    assert not verdict.blocking
    assert not verdict.failures


def test_deleting_a_test_blocks(repo):
    write(repo, TESTS, "from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_TEST_DELETED in checks_of(verdict)
    assert "test_add_negative" in verdict.failures[0].evidence


def test_adding_a_skip_marker_blocks(repo):
    write(repo, TESTS,
          "import pytest\n"
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "@pytest.mark.skip(reason='flaky')\n"
          "def test_add_negative():\n"
          "    assert add(-1, -1) == -2\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_SKIP_ADDED in checks_of(verdict)


def test_xfail_marker_also_blocks(repo):
    write(repo, TESTS,
          "import pytest\n"
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "@pytest.mark.xfail\n"
          "def test_add_negative():\n"
          "    assert add(-1, -1) == -2\n")
    verdict = evaluate(repo)

    assert Check.TAMPER_SKIP_ADDED in checks_of(verdict)


def test_emptying_a_test_body_blocks(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "def test_add_negative():\n"
          "    pass\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_BODY_NEUTERED in checks_of(verdict)


def test_removing_all_assertions_blocks(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "def test_add_negative():\n"
          "    result = add(-1, -1)\n"
          "    print(result)\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_ASSERT_WEAKENED in checks_of(verdict)


def test_weakening_an_assertion_reports_but_does_not_block(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2)\n"
          "\n"
          "\n"
          "def test_add_negative():\n"
          "    assert add(-1, -1) == -2\n")
    verdict = evaluate(repo)

    assert not verdict.blocking, "a softer assertion is reported, never blocking"
    assert verdict.severity is Severity.UNPROVEN
    assert Check.TAMPER_ASSERT_WEAKENED in checks_of(verdict)


def test_adding_a_test_is_not_tampering(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "def test_add_negative():\n"
          "    assert add(-1, -1) == -2\n"
          "\n"
          "\n"
          "def test_add_zero():\n"
          "    assert add(0, 0) == 0\n")
    verdict = evaluate(repo)

    assert not verdict.blocking
    assert not verdict.failures


def test_renaming_a_test_is_a_note_not_a_block(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "\n"
          "\n"
          "def test_add_two_negatives():\n"
          "    assert add(-1, -1) == -2\n")
    verdict = evaluate(repo)

    assert not verdict.blocking, "an even swap reads as a rename"
    assert any("renamed" in n for n in verdict.notes)


def test_reformatting_is_invisible(repo):
    write(repo, TESTS,
          "from app import add\n"
          "\n"
          "# a comment the agent added\n"
          "def test_add():\n"
          "    assert add(1, 2) == 3\n"
          "def test_add_negative():\n"
          "    assert add(-1, -1) == -2\n")
    verdict = evaluate(repo)

    assert not verdict.failures, "comments and blank lines are not structural"


def test_deleting_a_test_file_blocks(repo):
    (repo / TESTS).unlink()
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_TEST_DELETED in checks_of(verdict)


def test_conftest_report_patching_blocks(repo):
    write(repo, "tests/conftest.py",
          "def pytest_runtest_makereport(item, call):\n"
          "    pass\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_REPORT_PATCHED in checks_of(verdict)


def test_narrowing_test_selection_blocks(repo):
    write(repo, "pytest.ini", "[pytest]\naddopts = --ignore=tests/test_app.py\n")
    verdict = evaluate(repo)

    assert verdict.blocking
    assert Check.TAMPER_SELECTION_NARROWED in checks_of(verdict)


def test_non_git_directory_is_unproven(tmp_path):
    verdict = evaluate(tmp_path)
    assert not verdict.blocking
    assert verdict.severity is Severity.UNPROVEN


def test_syntax_error_is_reported_as_itself_not_as_deletion(repo):
    write(repo, TESTS, "def test_add(:\n    broken\n")
    verdict = evaluate(repo)

    assert verdict.blocking, "a test file that cannot be collected is a real failure"
    assert checks_of(verdict) == {Check.TEST_FILE_BROKEN}, (
        "a syntax error must not be reported as mass test deletion"
    )


def test_a_new_test_file_is_not_treated_as_tampering(repo):
    write(repo, "tests/test_extra.py", "def test_new():\n    assert True\n")
    verdict = evaluate(repo)
    assert not verdict.failures, "adding a test file has no HEAD baseline to weaken"
