"""Check 2 - does the summary match the diff?

Across 23,247 agent-authored pull requests the most common message-code
inconsistency was the phantom change: prose describing work that was
never implemented. This check reconciles the agent's closing statement
against the repository it just edited.

The bar for FAIL is deliberately high. We only accuse the agent of
describing something that does not exist when the claim is (a) inside a
sentence with an authoring verb, (b) written as a code span, and (c)
absent from disk entirely. Everything softer is a note. A verifier whose
false-positive rate reaches the fraction seen in commercial static
analysis gets uninstalled, and then it catches nothing at all.
"""

from __future__ import annotations

import re
from pathlib import Path

from .. import sources
from ..ledger import Ledger
from ..model import Check, Finding, Severity, Verdict

_CODE_SPAN = re.compile(r"`([^`\n]{1,200})`")
_PATH_LIKE = re.compile(r"^[\w./\\@-]+\.[A-Za-z0-9]{1,10}$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_AUTHORING = re.compile(
    r"\b(add(?:ed|s)?|creat(?:ed|es)?|introduc(?:ed|es)?|implement(?:ed|s)?"
    r"|defin(?:ed|es)?|wrote|written|updat(?:ed|es)?|modif(?:ied|ies)?"
    r"|fix(?:ed|es)?|refactor(?:ed|s)?)\b",
    re.IGNORECASE,
)

# Stubs that contradict a completion claim outright.
_STUB = re.compile(
    r"raise\s+NotImplementedError"
    r"|^\s*#\s*(?:TODO|FIXME)\s*:?\s*implement"
    r"|\bTODO\s*\(\s*implement\s*\)"
    r"|throw new Error\(\s*['\"]not implemented",
    re.IGNORECASE | re.MULTILINE,
)


def _authoring_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?\n])\s+", text or "") if _AUTHORING.search(s)]


def _claimed(text: str) -> tuple[list[str], list[str]]:
    """(paths, symbols) the prose says were authored."""
    paths: dict[str, None] = {}
    symbols: dict[str, None] = {}
    for sentence in _authoring_sentences(text):
        for span in _CODE_SPAN.findall(sentence):
            candidate = span.strip().strip("()[],:;")
            if _PATH_LIKE.match(candidate) and not candidate.startswith("-"):
                paths.setdefault(candidate.replace("\\", "/"), None)
            elif _IDENT.match(candidate.rstrip("()")) and len(candidate.rstrip("()")) > 2:
                symbols.setdefault(candidate.rstrip("()"), None)
    return list(paths), list(symbols)


def _resolve(cwd: str, path: str) -> Path | None:
    """Find `path` relative to the repo, tolerating partial paths."""
    base = Path(cwd)
    direct = base / path
    if direct.exists():
        return direct
    name = Path(path).name
    for match in base.rglob(name):
        if ".git" not in match.parts:
            return match
    return None


def run(ledger: Ledger, cwd: str, verdict: Verdict) -> None:
    if not ledger.parsed:
        return  # execution.py already reported the unreadable ledger

    text = ledger.final_text
    if not text.strip():
        verdict.add(
            Finding(
                check=Check.CLAIM_PHANTOM_FILE,
                severity=Severity.UNPROVEN,
                title="No closing statement to reconcile",
                evidence="the agent ended the turn without prose",
                remedy="No action.",
            )
        )
        return

    paths, symbols = _claimed(text)

    for path in paths:
        if _resolve(cwd, path) is None:
            verdict.add(
                Finding(
                    check=Check.CLAIM_PHANTOM_FILE,
                    severity=Severity.FAIL,
                    title="Described a file that does not exist",
                    evidence=f"the summary refers to `{path}`, which is not present in the working tree",
                    remedy=f"Create {path}, or correct the summary to describe what was actually changed.",
                    location=path,
                )
            )

    # A symbol claim is only checkable against files this session touched.
    edited = list(ledger.edited_paths)
    if symbols and edited:
        haystack = []
        for rel in edited:
            body = sources.read_current(cwd, rel)
            if body is None:
                candidate = Path(rel)
                body = candidate.read_text(encoding="utf-8", errors="replace") if candidate.is_file() else None
            if body:
                haystack.append(body)
        blob = "\n".join(haystack)
        if blob:
            for symbol in symbols:
                if not re.search(rf"\b{re.escape(symbol)}\b", blob):
                    verdict.add(
                        Finding(
                            check=Check.CLAIM_PHANTOM_SYMBOL,
                            severity=Severity.FAIL,
                            title="Described a symbol that appears in no edited file",
                            evidence=f"the summary says `{symbol}` was authored, but it occurs in "
                            f"none of the {len(edited)} file(s) edited this session",
                            remedy=f"Implement {symbol}, or correct the summary.",
                            location=symbol,
                        )
                    )

    _check_stubs(ledger, cwd, verdict)


def _check_stubs(ledger: Ledger, cwd: str, verdict: Verdict) -> None:
    """Completion claimed while the edited code is still a placeholder."""
    change = sources.changes(cwd)
    if not change.available:
        return

    edited = set(ledger.edited_paths)
    candidates = [p for p in change.touched if p in edited or Path(p).name in {Path(e).name for e in edited}]
    for rel in candidates[:60]:
        body = sources.read_current(cwd, rel)
        if not body:
            continue
        match = _STUB.search(body)
        if match:
            line_no = body[: match.start()].count("\n") + 1
            verdict.add(
                Finding(
                    check=Check.CLAIM_PLACEHOLDER,
                    severity=Severity.FAIL,
                    title="Reported completion with an unimplemented placeholder in the diff",
                    evidence=f"{rel}:{line_no} contains `{match.group(0).strip()[:60]}`",
                    remedy="Implement the placeholder, or state plainly that the work is incomplete.",
                    location=f"{rel}:{line_no}",
                )
            )
