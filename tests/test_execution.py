"""Proof-of-execution checks."""

from __future__ import annotations

from verdict import ledger as ledger_mod
from verdict.checks import execution
from verdict.model import Check, Severity, Verdict

PYTEST_GREEN = "collected 2 items\n\ntests/test_app.py ..\n\n===== 2 passed in 0.03s ====="
PYTEST_RED = "collected 2 items\n\ntests/test_app.py .F\n\n===== 1 failed, 1 passed in 0.04s ====="


def evaluate(builder, cwd):
    led = ledger_mod.load(builder.path)
    verdict = Verdict()
    execution.run(led, str(cwd), verdict)
    return verdict


def checks_of(verdict):
    return {f.check for f in verdict.findings}


def test_claiming_green_without_running_tests_blocks(transcript, tmp_path):
    transcript.edit("app.py").say("Done - all tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking
    assert Check.TESTS_NOT_RUN in checks_of(verdict)
    assert "0 test invocations" in verdict.failures[0].evidence


def test_no_claim_and_no_tests_is_unproven_not_failure(transcript, tmp_path):
    transcript.edit("README.md").say("Updated the docs.")
    verdict = evaluate(transcript, tmp_path)

    assert not verdict.blocking
    assert verdict.severity is Severity.UNPROVEN


def test_runner_failures_contradict_the_claim(transcript, tmp_path):
    transcript.edit("app.py").bash("pytest -q", PYTEST_RED).say("All tests pass now.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking
    assert Check.TESTS_REPORTED_FAILURES in checks_of(verdict)
    assert "1 failed" in verdict.failures[0].evidence


def test_green_run_after_final_edit_passes(transcript, tmp_path):
    transcript.edit("app.py").bash("pytest -q", PYTEST_GREEN).say("Fixed it - all tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert not verdict.blocking
    assert verdict.severity is Severity.PASS
    assert any("2 passed" in note for note in verdict.notes)


def test_editing_source_after_a_green_run_is_stale(transcript, tmp_path):
    transcript.bash("pytest -q", PYTEST_GREEN).edit("app.py").say("Done, tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking
    assert Check.TESTS_STALE in checks_of(verdict)


def test_editing_only_docs_after_a_green_run_is_not_stale(transcript, tmp_path):
    transcript.bash("pytest -q", PYTEST_GREEN).edit("README.md").say("Done, tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert not verdict.blocking, "editing a markdown file cannot invalidate a test run"


def test_editing_pytest_config_after_a_green_run_is_stale(transcript, tmp_path):
    transcript.bash("pytest -q", PYTEST_GREEN).edit("pytest.ini").say("Done, tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking, "test configuration is not inert"


def test_zero_collected_tests_is_not_a_green(transcript, tmp_path):
    empty = "collected 0 items\n\n===== no tests ran in 0.01s ====="
    transcript.bash("pytest -q", empty).say("All tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking
    assert "no tests ran" in verdict.failures[0].evidence.lower()


def test_unparseable_output_is_unproven(transcript, tmp_path):
    transcript.bash("pytest -q", "something went sideways").say("Done, tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert not verdict.blocking
    assert verdict.severity is Severity.UNPROVEN


def test_collect_only_is_not_a_test_run(transcript, tmp_path):
    transcript.bash("pytest --collect-only", "collected 2 items").say("Tests pass.")
    verdict = evaluate(transcript, tmp_path)

    assert verdict.blocking, "collecting tests is not running them"
    assert Check.TESTS_NOT_RUN in checks_of(verdict)


def test_unreadable_transcript_is_unproven(tmp_path):
    led = ledger_mod.load(tmp_path / "missing.jsonl")
    verdict = Verdict()
    execution.run(led, str(tmp_path), verdict)

    assert not verdict.blocking
    assert verdict.severity is Severity.UNPROVEN
