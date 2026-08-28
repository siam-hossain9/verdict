"""Access to the repository's mechanical state.

Everything here degrades to None rather than raising. A repository we
cannot inspect must produce UNPROVEN findings, never FAIL - accusing an
agent of lying because `git` was missing would be the same category of
error we exist to prevent.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

TIMEOUT = 15


def _git(cwd: str | Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def is_repo(cwd: str | Path) -> bool:
    return (_git(cwd, "rev-parse", "--is-inside-work-tree") or "").strip() == "true"


def has_commit(cwd: str | Path) -> bool:
    """False for a repo with no commits yet, where HEAD does not resolve."""
    return _git(cwd, "rev-parse", "--verify", "HEAD") is not None


@dataclass
class Changes:
    modified: list[str]
    added: list[str]
    deleted: list[str]
    available: bool = True

    @property
    def touched(self) -> list[str]:
        return sorted({*self.modified, *self.added, *self.deleted})


def changes(cwd: str | Path) -> Changes:
    """Working-tree changes against HEAD, including untracked files."""
    if not is_repo(cwd) or not has_commit(cwd):
        return Changes([], [], [], available=False)

    modified: list[str] = []
    added: list[str] = []
    deleted: list[str] = []

    status = _git(cwd, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status is None:
        return Changes([], [], [], available=False)

    # -z output: "XY path\0" with an extra "\0orig\0" for renames.
    fields = [f for f in status.split("\0") if f]
    i = 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] == "R":
            # Rename: the following field is the original path.
            if i < len(fields):
                deleted.append(fields[i].replace("\\", "/"))
                i += 1
            added.append(path.replace("\\", "/"))
            continue
        path = path.replace("\\", "/")
        if "D" in code:
            deleted.append(path)
        elif code in ("??", "A ", " A", "AM"):
            added.append(path)
        else:
            modified.append(path)

    return Changes(modified, added, deleted)


def file_at_head(cwd: str | Path, path: str) -> str | None:
    """Contents of `path` as of HEAD, or None if it did not exist."""
    return _git(cwd, "show", f"HEAD:{path}")


def read_current(cwd: str | Path, path: str) -> str | None:
    target = Path(cwd) / path
    try:
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def diff_text(cwd: str | Path, paths: list[str] | None = None) -> str:
    args = ["diff", "HEAD", "--unified=0"]
    if paths:
        args += ["--", *paths]
    return _git(cwd, *args) or ""
