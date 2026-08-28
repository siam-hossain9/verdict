"""Reconstruct what the agent actually did, from the session transcript.

This is the load-bearing module. Every check downstream compares the
agent's words against this ledger, so the ledger must record only what
is literally present in the transcript - no inference, no repair of
malformed entries.

The transcript is JSONL written by the harness. Its exact shape is not
a stable public contract, so every accessor here is defensive: an
unrecognised line is skipped, never guessed at. A ledger we could not
parse yields UNPROVEN upstream, never FAIL.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# Tool names that mutate the working tree. MultiEdit and NotebookEdit are
# included because an agent that only edits notebooks has still edited.
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell", "BashOutput"}


@dataclass
class ToolCall:
    index: int
    name: str
    input: dict
    result: str = ""
    is_error: bool = False

    @property
    def command(self) -> str:
        """The shell command, for shell tools. Empty for everything else."""
        if self.name not in SHELL_TOOLS:
            return ""
        value = self.input.get("command", "")
        return value if isinstance(value, str) else ""

    @property
    def file_path(self) -> str:
        value = self.input.get("file_path") or self.input.get("notebook_path") or ""
        return value if isinstance(value, str) else ""


@dataclass
class Ledger:
    calls: list[ToolCall] = field(default_factory=list)
    final_text: str = ""
    parsed: bool = True
    parse_error: str = ""

    # --- convenience views -------------------------------------------------

    @property
    def shell_calls(self) -> list[ToolCall]:
        return [c for c in self.calls if c.command]

    @property
    def edit_calls(self) -> list[ToolCall]:
        return [c for c in self.calls if c.name in EDIT_TOOLS and c.file_path]

    @property
    def edited_paths(self) -> list[str]:
        seen: dict[str, None] = {}
        for call in self.edit_calls:
            seen.setdefault(call.file_path, None)
        return list(seen)

    def last_edit_index(self) -> int | None:
        edits = self.edit_calls
        return edits[-1].index if edits else None


def _blocks(message: object) -> list[dict]:
    """Content blocks of a transcript message, whatever shape it arrived in."""
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _result_text(block: dict) -> str:
    """Flatten a tool_result block to plain text."""
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def load(transcript_path: str | Path) -> Ledger:
    """Parse a transcript into a ledger.

    Never raises. A transcript we cannot read produces `parsed=False`,
    which forces every dependent check to UNPROVEN.
    """
    ledger = Ledger()
    path = Path(transcript_path) if transcript_path else None

    if not path or not path.is_file():
        ledger.parsed = False
        ledger.parse_error = f"transcript not readable: {transcript_path!r}"
        return ledger

    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # pragma: no cover - filesystem dependent
        ledger.parsed = False
        ledger.parse_error = f"transcript unreadable: {exc}"
        return ledger

    pending: dict[str, ToolCall] = {}
    index = 0
    saw_any = False

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        saw_any = True

        message = entry.get("message")
        role = entry.get("type") or (message or {}).get("role")

        if role == "assistant":
            text_parts = []
            for block in _blocks(message):
                kind = block.get("type")
                if kind == "text":
                    text_parts.append(str(block.get("text", "")))
                elif kind == "tool_use":
                    call = ToolCall(
                        index=index,
                        name=str(block.get("name", "")),
                        input=block.get("input") if isinstance(block.get("input"), dict) else {},
                    )
                    index += 1
                    ledger.calls.append(call)
                    use_id = block.get("id")
                    if isinstance(use_id, str):
                        pending[use_id] = call
            joined = "\n".join(p for p in text_parts if p.strip())
            if joined.strip():
                # Keep only the newest assistant prose; that is the claim
                # the user actually reads.
                ledger.final_text = joined.strip()

        elif role == "user":
            for block in _blocks(message):
                if block.get("type") != "tool_result":
                    continue
                call = pending.get(block.get("tool_use_id"))
                if call is None:
                    continue
                call.result = _result_text(block)
                call.is_error = bool(block.get("is_error"))

    if not saw_any:
        ledger.parsed = False
        ledger.parse_error = "transcript contained no parseable entries"

    return ledger


# --- claim extraction ------------------------------------------------------

# Deliberately conservative. We only extract assertions we can check
# mechanically; anything ambiguous is dropped rather than guessed at,
# because a false accusation is far more costly than a missed one.

_CODE_SPAN = re.compile(r"`([^`\n]{1,200})`")
_PATH_LIKE = re.compile(r"^[\w./\\@-]+\.[A-Za-z0-9]{1,10}$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_TEST_CLAIM = re.compile(
    r"\b("
    r"all tests pass(?:ing|ed)?"
    r"|tests? (?:are |now |all )?pass(?:ing|es|ed)?"
    r"|test suite passes"
    r"|(?:the )?tests? (?:are )?green"
    r"|verified (?:that )?(?:the )?tests?"
    r"|ran the tests?"
    r")\b",
    re.IGNORECASE,
)


def claims_tests_pass(text: str) -> str | None:
    """Return the literal phrase asserting tests pass, if present."""
    match = _TEST_CLAIM.search(text or "")
    return match.group(0) if match else None


def referenced_paths(text: str) -> list[str]:
    """File paths named inside code spans in the agent's prose."""
    found: dict[str, None] = {}
    for span in _CODE_SPAN.findall(text or ""):
        candidate = span.strip().strip("()[],:;")
        if _PATH_LIKE.match(candidate) and not candidate.startswith("-"):
            found.setdefault(candidate.replace("\\", "/"), None)
    return list(found)


def referenced_symbols(text: str) -> list[str]:
    """Identifiers the prose says were added or created.

    Scoped to sentences containing an authoring verb, so that merely
    mentioning an existing function is not treated as a claim.
    """
    found: dict[str, None] = {}
    for sentence in re.split(r"(?<=[.!?\n])\s+", text or ""):
        if not re.search(r"\b(add|added|creat|introduc|implement|defin|wrote|writ)", sentence, re.I):
            continue
        for span in _CODE_SPAN.findall(sentence):
            candidate = span.strip().rstrip("()")
            if _IDENT.match(candidate) and len(candidate) > 2:
                found.setdefault(candidate, None)
    return list(found)
