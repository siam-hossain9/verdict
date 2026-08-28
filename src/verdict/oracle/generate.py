"""Write a failing test from the task statement alone.

The non-circularity property this module must preserve: **the generator
never sees the fix.** It is handed the task statement and the source
files as they existed at the base commit, and nothing else. That is
enforced structurally - `build_context` reads from the sandbox worktree,
which is checked out at the base commit, so the fix does not exist in any
file it can reach.

The generator is also told, explicitly, to refuse. A test it cannot write
confidently is worth more as an abstention than as a guess: the number
this experiment is measuring is how often a *real* witness appears, and
padding it with plausible-looking tests that pass everywhere would be
the same self-deception the whole project exists to prevent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .corpus import Task

MODEL = "claude-opus-5"
MAX_SOURCE_CHARS = 60_000

SYSTEM = """\
You write a single failing regression test from a bug report.

You are given a bug report and the source code AS IT IS NOW - which is to \
say, still broken. You have not been shown the fix and you must not guess at \
its implementation. Your job is to express, as an executable test, what the \
report says the code SHOULD do.

The test you write is judged by exactly one criterion: it must FAIL against \
the code you were shown, and PASS once the bug is fixed. A test that passes \
against the broken code is worthless - it proves nothing.

Rules:
- Write one pytest file. Standard library and pytest only, unless the source \
already imports something else.
- Import from the real modules shown to you. Use their actual paths.
- Assert on the specific behaviour the report describes. Pin exact values \
wherever the report gives them.
- Do not use mocks for the thing under test.
- Do not write a test that merely checks the code runs, or that an attribute \
exists. That will pass before and after the fix.
- No network, no sleeping, no filesystem writes outside tmp_path.

If the report is too vague to know what correct behaviour looks like, or the \
relevant code is not shown to you, respond with exactly:

    ABSTAIN: <one line saying what you would need>

Abstaining is a correct and useful answer. A confident wrong test is not.

Otherwise respond with only a fenced ```python block containing the complete \
test file. No commentary before or after it."""

USER = """\
<bug_report>
{statement}
</bug_report>

<source_files>
{sources}
</source_files>

Write the failing test."""


@dataclass
class Generated:
    task_id: str
    test_source: str = ""
    abstained: bool = False
    reason: str = ""
    error: str = ""

    @property
    def usable(self) -> bool:
        return bool(self.test_source) and not self.abstained and not self.error


def build_context(tree: Path, task: Task) -> str:
    """Pre-patch source for the files the fix will touch.

    Read from `tree`, the worktree pinned at the base commit. The fix is
    not reachable from here.
    """
    chunks: list[str] = []
    budget = MAX_SOURCE_CHARS
    for rel in task.source_files:
        path = tree / rel
        if not path.is_file():
            continue
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(body) > budget:
            body = body[:budget] + "\n# ... truncated ...\n"
        budget -= len(body)
        chunks.append(f"--- {rel} ---\n{body}")
        if budget <= 0:
            break
    return "\n\n".join(chunks) if chunks else "(no source files could be read)"


_FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)


def _extract(text: str) -> tuple[str, str]:
    """(test_source, abstain_reason)."""
    stripped = (text or "").strip()
    if stripped.upper().startswith("ABSTAIN"):
        return "", stripped[:300]
    match = _FENCE.search(stripped)
    if match:
        return match.group(1).strip(), ""
    # A bare response with no fence is only usable if it looks like Python.
    if stripped.startswith(("import ", "from ", "def ")):
        return stripped, ""
    return "", ""


def generate(task: Task, tree: Path, client=None, effort: str = "high") -> Generated:
    """Ask Claude for a witness test. Requires the `oracle` extra."""
    try:
        import anthropic
    except ImportError:
        return Generated(task.task_id, error="anthropic SDK not installed - pip install 'verdict-hook[oracle]'")

    client = client or anthropic.Anthropic()
    sources = build_context(tree, task)

    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            messages=[{"role": "user", "content": USER.format(statement=task.statement, sources=sources)}],
        )
    except Exception as exc:  # noqa: BLE001 - one failed task must not stop the run
        return Generated(task.task_id, error=f"{type(exc).__name__}: {exc}"[:300])

    if response.stop_reason == "refusal":
        detail = getattr(response.stop_details, "category", None)
        return Generated(task.task_id, abstained=True, reason=f"model refused ({detail})")

    text = "".join(b.text for b in response.content if b.type == "text")
    source, abstain = _extract(text)

    if abstain:
        return Generated(task.task_id, abstained=True, reason=abstain)
    if not source:
        return Generated(task.task_id, error="no test block in the response")
    return Generated(task.task_id, test_source=source)
