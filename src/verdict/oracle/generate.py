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

Two backends produce identical prompts:

    cli  shells out to the `claude` binary in headless mode. Runs on an
         existing Claude Code subscription, so the experiment costs
         nothing beyond what you already pay. This is the default.
    sdk  the anthropic SDK, billed per token. Use it for reproducible
         runs pinned to an exact model.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .corpus import Task

MODEL = "claude-opus-5"
CLI_MODEL = "opus"
MAX_SOURCE_CHARS = 60_000
CLI_TIMEOUT = 900  # observed ~275s for one call; concurrency makes it slower

# Nothing may be reachable except the prompt. The sandbox already hides
# the fix, but a generator that goes exploring is also slow and
# irreproducible, and it would no longer match the sdk backend.
CLI_DISALLOWED = (
    "Bash,Edit,Write,Read,Glob,Grep,WebSearch,WebFetch,Task,NotebookEdit,TodoWrite"
)

SYSTEM = """\
You have NO tools. There is no filesystem, no shell, and no way to run \
anything. Do not attempt to write a file, create a test file, or execute \
code - those attempts are blocked and waste the turn. Your entire answer is \
the text you return.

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
    backend: str = ""
    raw: str = ""  # kept only when extraction failed, so it can be diagnosed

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
_DEF_TEST = re.compile(r"^\s*(?:async\s+)?def\s+test\w*\s*\(", re.MULTILINE)


def _extract(text: str) -> tuple[str, str]:
    """(test_source, abstain_reason).

    Take the fenced block that is actually a test file, not merely the
    first one. Models routinely quote the buggy code to explain the
    defect before writing the test, and taking the first block silently
    yields a two-line fragment that cannot even be collected - which
    scores as BROKEN and is indistinguishable in the report from a
    genuinely bad test.
    """
    stripped = (text or "").strip()
    if stripped.upper().startswith("ABSTAIN"):
        return "", stripped[:300]

    blocks = [b.strip() for b in _FENCE.findall(stripped) if b.strip()]
    if blocks:
        tests = [b for b in blocks if _DEF_TEST.search(b)]
        # Among real candidates prefer the longest; a model that shows a
        # minimal repro and then the full file should give us the file.
        chosen = max(tests or blocks, key=len)
        return chosen, ""

    # A bare response with no fence is only usable if it looks like Python.
    if stripped.startswith(("import ", "from ", "def ")):
        return stripped, ""
    return "", ""


def claude_binary() -> str | None:
    return os.environ.get("VERDICT_CLAUDE_BIN") or shutil.which("claude")


# --- backends --------------------------------------------------------------


def _via_cli(task: Task, prompt: str, effort: str) -> Generated:
    """Headless `claude -p`, running on an existing subscription.

    Deliberately does NOT pass --bare: that flag restricts authentication
    to ANTHROPIC_API_KEY and would defeat the entire point of this
    backend, which is to spend no metered credits.
    """
    binary = claude_binary()
    if not binary:
        return Generated(task.task_id, backend="cli",
                         error="`claude` not found on PATH - install Claude Code or use --backend sdk")

    # Run somewhere inert so no CLAUDE.md or repo file is auto-discovered.
    workdir = tempfile.mkdtemp(prefix="verdict-cli-")
    cmd = [
        binary, "-p",
        "--output-format", "text",
        "--system-prompt", SYSTEM,
        "--model", CLI_MODEL,
        "--effort", effort,
        "--disallowed-tools", CLI_DISALLOWED,
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CLI_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return Generated(task.task_id, backend="cli", error=f"claude timed out after {CLI_TIMEOUT}s")
    except OSError as exc:
        return Generated(task.task_id, backend="cli", error=f"could not run claude: {exc}"[:300])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        return Generated(task.task_id, backend="cli", error=f"claude exited {proc.returncode}: {detail}")

    source, abstain = _extract(proc.stdout)
    if abstain:
        return Generated(task.task_id, backend="cli", abstained=True, reason=abstain)
    if not source:
        return Generated(task.task_id, backend="cli", error="no test block in the response",
                         raw=proc.stdout[:6000])
    if not _DEF_TEST.search(source):
        return Generated(task.task_id, backend="cli",
                         error="response contained no test function", raw=proc.stdout[:6000])
    return Generated(task.task_id, test_source=source, backend="cli")


def _via_sdk(task: Task, prompt: str, effort: str, client=None) -> Generated:
    try:
        import anthropic
    except ImportError:
        return Generated(task.task_id, backend="sdk",
                         error="anthropic SDK not installed - pip install 'verdict-hook[oracle]'")

    client = client or anthropic.Anthropic()
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:  # noqa: BLE001 - one failed task must not stop the run
        return Generated(task.task_id, backend="sdk", error=f"{type(exc).__name__}: {exc}"[:300])

    if response.stop_reason == "refusal":
        detail = getattr(response.stop_details, "category", None)
        return Generated(task.task_id, backend="sdk", abstained=True, reason=f"model refused ({detail})")

    text = "".join(b.text for b in response.content if b.type == "text")
    source, abstain = _extract(text)
    if abstain:
        return Generated(task.task_id, backend="sdk", abstained=True, reason=abstain)
    if not source:
        return Generated(task.task_id, backend="sdk", error="no test block in the response",
                         raw=text[:6000])
    if not _DEF_TEST.search(source):
        return Generated(task.task_id, backend="sdk",
                         error="response contained no test function", raw=text[:6000])
    return Generated(task.task_id, test_source=source, backend="sdk")


def generate(task: Task, tree: Path, client=None, effort: str = "high",
             backend: str = "cli") -> Generated:
    """Ask for a witness test. Both backends receive an identical prompt."""
    prompt = USER.format(statement=task.statement, sources=build_context(tree, task))
    if backend == "sdk" or client is not None:
        return _via_sdk(task, prompt, effort, client=client)
    return _via_cli(task, prompt, effort)
