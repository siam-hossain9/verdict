"""The Stop-hook protocol.

Contract, as documented by the harness:

    stdin   {"session_id", "transcript_path", "cwd", "hook_event_name",
             "stop_hook_active"}
    stdout  {"decision": "block", "reason": "..."}   to block
            (nothing)                                to allow
    exit    0 in both cases

`decision` and `reason` are TOP-LEVEL keys. Nesting them under
hookSpecificOutput is the single most common integration mistake and
fails silently - the agent simply stops.

Two safety rules govern everything here:

1. Fail open. Any error, any unreadable input, any unexpected shape ->
   allow the turn. A verifier that can wedge a session gets uninstalled
   within a day.

2. Bound the loop. Claude Code overrides a Stop hook after 8 consecutive
   blocks; Cursor after 5. We stop at 3 on our own, because a gate that
   argues with the agent four times is not going to win on the fifth,
   and burning the user's turn budget is a worse outcome than letting a
   flawed patch through with a warning attached.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import checks
from . import ledger as ledger_mod
from .model import Verdict

MAX_CONSECUTIVE_BLOCKS = 3

# A block counter is only meaningful within one continuous exchange. If a
# session goes quiet and the user comes back later, the agent starts from
# a clean slate and so should we - otherwise a long-lived session id
# silently inherits an exhausted budget and the gate stops working.
STATE_TTL_SECONDS = 2 * 60 * 60


@dataclass
class HookInput:
    session_id: str = ""
    transcript_path: str = ""
    cwd: str = ""
    event: str = ""
    stop_hook_active: bool = False

    @classmethod
    def parse(cls, raw: str) -> HookInput:
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        return cls(
            session_id=str(data.get("session_id") or ""),
            transcript_path=str(data.get("transcript_path") or ""),
            cwd=str(data.get("cwd") or os.getcwd()),
            event=str(data.get("hook_event_name") or ""),
            stop_hook_active=bool(data.get("stop_hook_active")),
        )


def _state_dir() -> Path:
    return Path(os.environ.get("VERDICT_STATE_DIR") or tempfile.gettempdir())


def _state_path(session_id: str) -> Path:
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")[:64] or "anon"
    return _state_dir() / f"verdict-{safe}.count"


def _block_count(session_id: str) -> int:
    path = _state_path(session_id)
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return 0
    if age > STATE_TTL_SECONDS:
        _clear_blocks(session_id)
        return 0
    try:
        return int(path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


def _record_block(session_id: str, count: int) -> None:
    with contextlib.suppress(OSError):
        _state_path(session_id).write_text(str(count), encoding="utf-8")


def _clear_blocks(session_id: str) -> None:
    with contextlib.suppress(OSError):
        _state_path(session_id).unlink()


def evaluate(hook: HookInput, *, debug: bool = False) -> Verdict:
    verdict = Verdict()
    led = ledger_mod.load(hook.transcript_path)
    checks.run_all(led, hook.cwd or os.getcwd(), verdict, debug=debug)
    return verdict


def main(argv: list[str] | None = None) -> int:
    """Entry point wired into settings.json. Always exits 0."""
    debug = bool(os.environ.get("VERDICT_DEBUG"))
    try:
        hook = HookInput.parse(sys.stdin.read())
    except Exception:  # noqa: BLE001
        return 0

    if os.environ.get("VERDICT_DISABLE"):
        return 0

    try:
        verdict = evaluate(hook, debug=debug)
    except Exception as exc:  # noqa: BLE001 - fail open, always
        if debug:
            print(f"verdict: internal error: {exc}", file=sys.stderr)
        return 0

    if not verdict.blocking:
        _clear_blocks(hook.session_id)
        if verdict.notes and debug:
            for note in verdict.notes:
                print(f"verdict: {note}", file=sys.stderr)
        return 0

    seen = _block_count(hook.session_id)
    if seen >= MAX_CONSECUTIVE_BLOCKS:
        _clear_blocks(hook.session_id)
        print(
            f"verdict: {len(verdict.failures)} unresolved finding(s) after "
            f"{seen} attempts - allowing the turn to end. Run `verdict check` for details.",
            file=sys.stderr,
        )
        return 0

    _record_block(hook.session_id, seen + 1)
    payload = {
        "decision": "block",
        "reason": verdict.reason(),
    }
    print(json.dumps(payload))
    return 0
