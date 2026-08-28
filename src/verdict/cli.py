"""Command line interface.

    verdict install [--project|--user]   wire the Stop hook into settings
    verdict hook                         hook entrypoint (reads stdin)
    verdict check [--transcript PATH]    run the checks and print a report
    verdict uninstall                    remove the hook
    verdict mine REPO                    build an experiment corpus from git history
    verdict experiment CORPUS            measure issue-derived oracle generation

`check` exists so the checks are inspectable outside an agent session.
You should be able to see exactly what the gate would have said, on
demand, without waiting for an agent to lie to you.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import checks
from . import hook as hook_mod
from . import ledger as ledger_mod
from .model import Severity, Verdict

HOOK_COMMAND = "verdict hook"

GREEN, YELLOW, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[1m", "\033[0m",
)


def _colour() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _paint(text: str, code: str) -> str:
    return f"{code}{text}{OFF}" if _colour() else text


# --- install ---------------------------------------------------------------

def _settings_path(scope: str) -> Path:
    if scope == "user":
        return Path.home() / ".claude" / "settings.json"
    return Path.cwd() / ".claude" / "settings.json"


def _load_settings(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def install(scope: str) -> int:
    path = _settings_path(scope)
    settings = _load_settings(path)

    hooks = settings.setdefault("hooks", {})
    stop = hooks.setdefault("Stop", [])
    if not isinstance(stop, list):
        print("verdict: existing 'Stop' hook config is not a list; refusing to overwrite", file=sys.stderr)
        return 1

    for matcher in stop:
        for entry in (matcher or {}).get("hooks", []):
            if entry.get("command", "").strip() == HOOK_COMMAND:
                print(f"Already installed in {path}")
                return 0

    stop.append({"hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": 60}]})

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"verdict: could not write {path}: {exc}", file=sys.stderr)
        return 1

    print(f"Installed the Stop hook in {path}")
    print("Cursor reads this file too - no second install needed.")
    return 0


def uninstall(scope: str) -> int:
    path = _settings_path(scope)
    settings = _load_settings(path)
    stop = settings.get("hooks", {}).get("Stop")
    if not isinstance(stop, list):
        print(f"Not installed in {path}")
        return 0

    kept = []
    removed = 0
    for matcher in stop:
        entries = [e for e in (matcher or {}).get("hooks", []) if e.get("command", "").strip() != HOOK_COMMAND]
        removed += len((matcher or {}).get("hooks", [])) - len(entries)
        if entries:
            kept.append({**matcher, "hooks": entries})

    if not removed:
        print(f"Not installed in {path}")
        return 0

    settings["hooks"]["Stop"] = kept
    if not kept:
        settings["hooks"].pop("Stop")
    try:
        path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"verdict: could not write {path}: {exc}", file=sys.stderr)
        return 1
    print(f"Removed the Stop hook from {path}")
    return 0


# --- check -----------------------------------------------------------------

def _latest_transcript() -> str:
    """Most recently modified transcript under ~/.claude/projects."""
    root = Path.home() / ".claude" / "projects"
    newest: tuple[float, Path] | None = None
    if root.is_dir():
        for candidate in root.rglob("*.jsonl"):
            try:
                mtime = candidate.stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest[0]:
                newest = (mtime, candidate)
    return str(newest[1]) if newest else ""


def check(transcript: str, cwd: str, as_json: bool) -> int:
    led = ledger_mod.load(transcript or _latest_transcript())
    verdict = Verdict()
    checks.run_all(led, cwd, verdict, debug=bool(os.environ.get("VERDICT_DEBUG")))

    if as_json:
        print(json.dumps(
            {
                "severity": verdict.severity.value,
                "blocking": verdict.blocking,
                "findings": [
                    {
                        "check": f.check.value,
                        "severity": f.severity.value,
                        "title": f.title,
                        "evidence": f.evidence,
                        "remedy": f.remedy,
                        "location": f.location,
                    }
                    for f in verdict.findings
                ],
                "notes": verdict.notes,
            },
            indent=2,
        ))
        return 1 if verdict.blocking else 0

    _print_report(verdict, led)
    return 1 if verdict.blocking else 0


def _print_report(verdict: Verdict, led: ledger_mod.Ledger) -> None:
    label = {
        Severity.FAIL: _paint(" FAIL ", RED + BOLD),
        Severity.UNPROVEN: _paint(" UNPROVEN ", YELLOW + BOLD),
        Severity.PASS: _paint(" PASS ", GREEN + BOLD),
    }[verdict.severity]

    print(f"\n{label}  {len(led.calls)} tool call(s), {len(led.edited_paths)} file(s) edited\n")

    for finding in verdict.failures:
        print(_paint("  x ", RED) + _paint(finding.title, BOLD))
        print(f"      {finding.evidence}")
        print(_paint(f"      -> {finding.remedy}\n", DIM))

    for finding in verdict.unproven:
        print(_paint("  ? ", YELLOW) + finding.title)
        print(_paint(f"      {finding.evidence}\n", DIM))

    for note in verdict.notes:
        print(_paint(f"  . {note}", DIM))

    if verdict.severity is Severity.PASS:
        print(_paint("  Every check that could run agreed with the agent's claim.", DIM))
    elif verdict.severity is Severity.UNPROVEN:
        print(_paint("\n  Nothing contradicted the claim, but it could not be confirmed.", DIM))
        print(_paint("  Unproven findings never block a turn.", DIM))
    print()


# --- experiment ------------------------------------------------------------

def mine(repo: str, out: str, limit: int, since: str) -> int:
    from .oracle import corpus

    try:
        tasks = corpus.mine(repo, limit=limit, since=since)
    except (RuntimeError, OSError) as exc:
        print(f"verdict: could not mine {repo}: {exc}", file=sys.stderr)
        return 1

    if not tasks:
        print("No usable tasks found. A task needs a commit that changed both source and tests.")
        return 1

    corpus.save(tasks, out)
    print(f"Mined {len(tasks)} task(s) into {out}\n")
    for task in tasks[:10]:
        print(f"  {task.task_id}  {task.subject[:70]}")
    if len(tasks) > 10:
        print(f"  ... and {len(tasks) - 10} more")
    return 0


def experiment(corpus_path: str, out: str, limit: int, effort: str, backend: str = "cli",
               jobs: int = 1) -> int:
    from .oracle import corpus as corpus_mod
    from .oracle import experiment as exp

    try:
        tasks = corpus_mod.load(corpus_path)
    except OSError as exc:
        print(f"verdict: could not read {corpus_path}: {exc}", file=sys.stderr)
        return 1
    if limit:
        tasks = tasks[:limit]
    if not tasks:
        print("verdict: corpus is empty", file=sys.stderr)
        return 1

    if backend == "cli":
        from .oracle.generate import claude_binary
        if not claude_binary():
            print("verdict: `claude` is not on PATH. Install Claude Code, or use --backend sdk "
                  "with ANTHROPIC_API_KEY set.", file=sys.stderr)
            return 1

    cost = "on your Claude Code subscription" if backend == "cli" else "billed per token"
    print(f"Running {len(tasks)} task(s) at effort={effort}, backend={backend}, jobs={jobs} ({cost}).", flush=True)
    print("Each task generates a test against the pre-fix tree, then runs it before and after the fix."+chr(10), flush=True)

    # Append as we go. A multi-hour run must not lose everything to an
    # interruption, and stdout is block-buffered when it is not a tty, so
    # progress is invisible without an explicit flush.
    from dataclasses import asdict

    sink = Path(out)
    sink.parent.mkdir(parents=True, exist_ok=True)
    sink.write_text("", encoding="utf-8")

    def progress(index: int, total: int, record) -> None:
        mark = {"admitted": "+", "vacuous": "~", "broken": "x", "error": "?"}.get(record.outcome, "?")
        print(f"  [{index:>3}/{total}] {mark} {record.outcome:<9} {record.subject[:58]}", flush=True)
        with sink.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(record)) + chr(10))

    report = exp.run(tasks, effort=effort, backend=backend, jobs=jobs, on_result=progress)
    print(report.render())
    print(f"  Full results written to {out}\n")
    return 0


# --- entry -----------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verdict",
        description="Check whether a coding agent's completion claim is true.",
    )
    sub = parser.add_subparsers(dest="command")

    p_install = sub.add_parser("install", help="wire the Stop hook into settings.json")
    p_install.add_argument("--user", action="store_const", const="user", dest="scope")
    p_install.add_argument("--project", action="store_const", const="project", dest="scope")

    p_uninstall = sub.add_parser("uninstall", help="remove the Stop hook")
    p_uninstall.add_argument("--user", action="store_const", const="user", dest="scope")
    p_uninstall.add_argument("--project", action="store_const", const="project", dest="scope")

    p_check = sub.add_parser("check", help="run the checks and print a report")
    p_check.add_argument("--transcript", default="", help="transcript path (default: most recent)")
    p_check.add_argument("--cwd", default=os.getcwd())
    p_check.add_argument("--json", action="store_true")

    sub.add_parser("hook", help="hook entrypoint; reads the event from stdin")

    p_mine = sub.add_parser("mine", help="build an experiment corpus from a repo's history")
    p_mine.add_argument("repo")
    p_mine.add_argument("--out", default="corpus.jsonl")
    p_mine.add_argument("--limit", type=int, default=50)
    p_mine.add_argument("--since", default="")

    p_exp = sub.add_parser("experiment", help="measure issue-derived oracle generation")
    p_exp.add_argument("corpus")
    p_exp.add_argument("--out", default="oracle-results.jsonl")
    p_exp.add_argument("--limit", type=int, default=0)
    p_exp.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p_exp.add_argument("--jobs", type=int, default=1,
                       help="tasks to run concurrently (each is mostly subprocess wait)")
    p_exp.add_argument("--backend", default="cli", choices=["cli", "sdk"],
                       help="cli runs on your Claude Code subscription (free); sdk bills API tokens")

    args = parser.parse_args(argv)

    if args.command == "hook":
        return hook_mod.main()
    if args.command == "install":
        return install(args.scope or "project")
    if args.command == "uninstall":
        return uninstall(args.scope or "project")
    if args.command == "check":
        return check(args.transcript, args.cwd, args.json)
    if args.command == "mine":
        return mine(args.repo, args.out, args.limit, args.since)
    if args.command == "experiment":
        return experiment(args.corpus, args.out, args.limit, args.effort, args.backend, args.jobs)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
