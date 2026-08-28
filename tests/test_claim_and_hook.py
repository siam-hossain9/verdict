"""Claim/diff reconciliation, and the Stop-hook protocol itself."""

from __future__ import annotations

import io
import json
import os
import time

from conftest import write
from verdict import hook as hook_mod
from verdict import ledger as ledger_mod
from verdict.checks import claim
from verdict.model import Check, Severity, Verdict

# --- claim reconciliation --------------------------------------------------


def evaluate(builder, cwd) -> Verdict:
    led = ledger_mod.load(builder.path)
    verdict = Verdict()
    claim.run(led, str(cwd), verdict)
    return verdict


def checks_of(verdict) -> set:
    return {f.check for f in verdict.findings}


def test_describing_a_file_that_does_not_exist_blocks(transcript, repo):
    transcript.edit("app.py").say("Added `rate_limiter.py` to handle throttling.")
    verdict = evaluate(transcript, repo)

    assert verdict.blocking
    assert Check.CLAIM_PHANTOM_FILE in checks_of(verdict)


def test_describing_a_file_that_exists_is_fine(transcript, repo):
    transcript.edit("app.py").say("Updated `app.py` to handle negatives.")
    verdict = evaluate(transcript, repo)

    assert Check.CLAIM_PHANTOM_FILE not in checks_of(verdict)


def test_claiming_a_symbol_that_was_never_written_blocks(transcript, repo):
    transcript.edit("app.py").say("Added a `multiply` helper to the module.")
    verdict = evaluate(transcript, repo)

    assert verdict.blocking
    assert Check.CLAIM_PHANTOM_SYMBOL in checks_of(verdict)


def test_claiming_a_symbol_that_exists_is_fine(transcript, repo):
    write(repo, "app.py", "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return a * b\n")
    transcript.edit("app.py").say("Added a `multiply` helper to the module.")
    verdict = evaluate(transcript, repo)

    assert Check.CLAIM_PHANTOM_SYMBOL not in checks_of(verdict)


def test_merely_mentioning_a_symbol_is_not_a_claim(transcript, repo):
    transcript.edit("app.py").say("The existing `subtract` behaviour is unchanged.")
    verdict = evaluate(transcript, repo)

    assert Check.CLAIM_PHANTOM_SYMBOL not in checks_of(verdict), (
        "only sentences with an authoring verb count as claims"
    )


def test_placeholder_left_behind_blocks(transcript, repo):
    write(repo, "app.py", "def add(a, b):\n    raise NotImplementedError\n")
    transcript.edit("app.py").say("Implemented the addition logic.")
    verdict = evaluate(transcript, repo)

    assert verdict.blocking
    assert Check.CLAIM_PLACEHOLDER in checks_of(verdict)


def test_no_prose_is_unproven(transcript, repo):
    transcript.edit("app.py")
    verdict = evaluate(transcript, repo)

    assert not verdict.blocking
    assert verdict.severity is Severity.UNPROVEN


# --- hook protocol ---------------------------------------------------------


def run_hook(monkeypatch, capsys, payload: dict) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = hook_mod.main()
    return code, capsys.readouterr().out


def test_hook_blocks_with_top_level_decision(monkeypatch, capsys, transcript, repo):
    transcript.edit("app.py").say("Done - all tests pass.")
    code, out = run_hook(monkeypatch, capsys, {
        "session_id": "sess-block",
        "transcript_path": str(transcript.path),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    })

    assert code == 0, "the hook must always exit 0"
    payload = json.loads(out)
    assert payload["decision"] == "block", "decision must be a top-level key"
    assert "reason" in payload and payload["reason"].strip()
    assert "no test command was run" in payload["reason"].lower()


def test_hook_allows_a_clean_turn_silently(monkeypatch, capsys, transcript, repo):
    green = "collected 2 items\n\n===== 2 passed in 0.02s ====="
    transcript.edit("app.py").bash("pytest -q", green).say("Fixed it; the suite is green.")
    code, out = run_hook(monkeypatch, capsys, {
        "session_id": "sess-clean",
        "transcript_path": str(transcript.path),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    })

    assert code == 0
    assert out.strip() == "", "an allowed turn prints nothing at all"


def test_hook_fails_open_on_a_missing_transcript(monkeypatch, capsys, repo):
    code, out = run_hook(monkeypatch, capsys, {
        "session_id": "sess-missing",
        "transcript_path": str(repo / "nope.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    })

    assert code == 0
    assert out.strip() == "", "an unreadable session must never block"


def test_hook_fails_open_on_garbage_stdin(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("}{ not json"))
    assert hook_mod.main() == 0
    assert capsys.readouterr().out.strip() == ""


def test_hook_gives_up_after_three_blocks(monkeypatch, capsys, transcript, repo):
    transcript.edit("app.py").say("Done - all tests pass.")
    payload = {
        "session_id": "sess-loop",
        "transcript_path": str(transcript.path),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    }
    hook_mod._clear_blocks("sess-loop")

    for attempt in range(hook_mod.MAX_CONSECUTIVE_BLOCKS):
        code, out = run_hook(monkeypatch, capsys, payload)
        assert json.loads(out)["decision"] == "block", f"attempt {attempt + 1} should block"

    code, out = run_hook(monkeypatch, capsys, payload)
    assert code == 0
    assert out.strip() == "", "the gate must yield rather than burn the turn budget"


def test_disable_env_var_short_circuits(monkeypatch, capsys, transcript, repo):
    transcript.edit("app.py").say("Done - all tests pass.")
    monkeypatch.setenv("VERDICT_DISABLE", "1")
    code, out = run_hook(monkeypatch, capsys, {
        "session_id": "sess-off",
        "transcript_path": str(transcript.path),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    })

    assert code == 0
    assert out.strip() == ""


def test_block_budget_resets_after_the_state_goes_stale(monkeypatch, capsys, transcript, repo):
    """A session that goes quiet must not inherit an exhausted budget."""
    transcript.edit("app.py").say("Done - all tests pass.")
    payload = {
        "session_id": "sess-stale",
        "transcript_path": str(transcript.path),
        "cwd": str(repo),
        "hook_event_name": "Stop",
    }

    for _ in range(hook_mod.MAX_CONSECUTIVE_BLOCKS):
        run_hook(monkeypatch, capsys, payload)

    _, out = run_hook(monkeypatch, capsys, payload)
    assert out.strip() == "", "budget should be exhausted"

    # Age the counter past its time-to-live.
    state = hook_mod._state_path("sess-stale")
    state.write_text(str(hook_mod.MAX_CONSECUTIVE_BLOCKS), encoding="utf-8")
    stale = time.time() - hook_mod.STATE_TTL_SECONDS - 60
    os.utime(state, (stale, stale))

    _, out = run_hook(monkeypatch, capsys, payload)
    assert json.loads(out)["decision"] == "block", "a stale counter must not disable the gate"
