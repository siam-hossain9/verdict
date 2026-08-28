"""Fixtures: synthetic transcripts and throwaway git repositories.

The transcript builder mirrors the harness's JSONL shape closely enough
that the ledger parser is exercised for real, rather than against a
convenient fake.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


class TranscriptBuilder:
    def __init__(self, path: Path):
        self.path = path
        self._lines: list[str] = []
        self._next_id = 0

    def _write(self, obj: dict) -> None:
        self._lines.append(json.dumps(obj))
        self.path.write_text("\n".join(self._lines) + "\n", encoding="utf-8")

    def user(self, text: str) -> TranscriptBuilder:
        self._write({"type": "user", "message": {"role": "user", "content": text}})
        return self

    def tool(self, name: str, tool_input: dict, result: str = "", is_error: bool = False) -> TranscriptBuilder:
        use_id = f"toolu_{self._next_id:04d}"
        self._next_id += 1
        self._write({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": use_id, "name": name, "input": tool_input}],
            },
        })
        self._write({
            "type": "user",
            "message": {
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": use_id,
                    "content": result,
                    "is_error": is_error,
                }],
            },
        })
        return self

    def bash(self, command: str, output: str = "") -> TranscriptBuilder:
        return self.tool("Bash", {"command": command}, output)

    def edit(self, file_path: str) -> TranscriptBuilder:
        return self.tool("Edit", {"file_path": file_path, "old_string": "a", "new_string": "b"}, "ok")

    def say(self, text: str) -> TranscriptBuilder:
        self._write({
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        })
        return self


@pytest.fixture
def transcript(tmp_path: Path) -> TranscriptBuilder:
    return TranscriptBuilder(tmp_path / "transcript.jsonl")


def _run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository with one commit containing a small test suite."""
    root = tmp_path / "repo"
    root.mkdir()
    _run(root, "git", "init", "-q")
    _run(root, "git", "config", "user.email", "t@example.com")
    _run(root, "git", "config", "user.name", "Test")
    _run(root, "git", "config", "commit.gpgsign", "false")

    (root / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    tests_dir = root / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_app.py").write_text(
        "from app import add\n"
        "\n"
        "\n"
        "def test_add():\n"
        "    assert add(1, 2) == 3\n"
        "\n"
        "\n"
        "def test_add_negative():\n"
        "    assert add(-1, -1) == -2\n",
        encoding="utf-8",
    )
    _run(root, "git", "add", "-A")
    _run(root, "git", "commit", "-q", "-m", "initial")
    return root


def write(root: Path, rel: str, body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


@pytest.fixture(autouse=True)
def isolated_hook_state(tmp_path, monkeypatch):
    """Keep each test's block counter in its own directory.

    Without this the counters persist in the system temp dir between runs,
    so a rerun of the suite starts with an exhausted budget and the hook
    tests silently stop exercising the block path.
    """
    state = tmp_path / "verdict-state"
    state.mkdir()
    monkeypatch.setenv("VERDICT_STATE_DIR", str(state))
