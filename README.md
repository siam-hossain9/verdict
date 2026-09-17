# Verdict

**Your coding agent says "done, tests pass." Verdict checks whether that's true — before the message reaches you.**

If it isn't true, the agent doesn't get to stop. It gets handed the contradiction and keeps working.

```
 FAIL   14 tool call(s), 3 file(s) edited

  x Claimed the tests pass, but no test command was run this session
      claim: "all tests pass" - ledger contains 0 test invocations across 9 shell command(s)
      -> Run the project's test suite and report its actual output.

  x A skip marker was added to an existing test
      tests/test_auth.py::test_expired_token gained @skip
      -> Remove the marker and fix the underlying failure.
```

## Why this exists

Agents claim completion far more often than they achieve it. On SWE-bench Verified, one
frontier model submits a patch on 100% of runs and resolves 44% of them. Across 8.1M
pull requests, AI-authored PRs are accepted 32.7% of the time against 84.4% for human-authored.
Of 6,080 AI-generated security patches, roughly 25% actually fixed the vulnerability.

The gap is not that agents can't code. It's that **nothing checks the claim at the moment it's made.**
Code review tools fire when a PR opens. CI fires after push. The agent says "done" in a chat turn,
often many turns before a PR exists — and in local CLI work, there may never be a PR at all.

Verdict fires exactly there.

## Install

Not on PyPI yet — install straight from GitHub:

```bash
pip install git+https://github.com/siam-hossain9/verdict
verdict install
```

That writes a `Stop` hook into `.claude/settings.json`. Cursor reads the same file, so one
install covers both. Use `verdict install --user` to apply it to every project.

## What it checks

Three checks. **No model judgment anywhere** — every finding is a mechanical fact with a
literal quotation attached. This is deliberate: across six published patch-correctness
classifiers, a random baseline outperformed all of them on 71–96% of cases, and LLM code
review measures 3.56% precision on real bugs. Model opinion is not a gate.

### 1. Proof of execution

Did the tests actually run, on this code, and did the runner agree?

- No test command in the session, but the summary claims tests pass → **block**
- The runner's own summary reports failures → **block**
- The suite ran, then source changed underneath it → **block**
- The command ran but collected zero tests → **block**

Verdict parses the reporter's summary, and prefers JUnit XML when it exists. **It never trusts
the exit code.** There is a documented incident where 130 tests were broken for weeks while the
agent reported passes, because pytest-xdist masked partial failures behind `exit 0`.

### 2. Claim versus diff

Does the closing summary describe work that is actually present?

- Names a file in an authoring sentence that exists nowhere → **block**
- Says a symbol was added, and it appears in none of the edited files → **block**
- Reports completion with `raise NotImplementedError` still in the diff → **block**

Across 23,247 agent-authored PRs, the most common message-code inconsistency was the phantom
change: prose describing work that was never implemented.

### 3. Test tampering

Were the tests weakened to make them pass? Verdict diffs the **parsed syntax tree** of each
changed test file against its state at `HEAD`, so reformatting and comment churn are invisible.

| Signal | Verdict |
|---|---|
| Test deleted (net loss of tests) | block |
| `@skip` / `@xfail` added to an existing test | block |
| Test body emptied to `pass` | block |
| All assertions removed from a test | block |
| `conftest.py` starts intercepting `pytest_runtest_makereport` | block |
| `addopts` gains `--ignore` / `--deselect` / `-k` | block |
| Assertions merely got weaker | report only |
| Test renamed, count unchanged | note only |

## Three verdicts, not two

```
FAIL      positive mechanical evidence the claim is false   -> blocks
UNPROVEN  we could not check                                -> never blocks
PASS      every check that could run agreed                 -> allows
```

`UNPROVEN` never blocks. Ever. That invariant matters more than any single detector: a gate
that manufactures confidence when it has no evidence commits exactly the failure it exists to
catch. If Verdict can't check something, it says so.

## Safety properties

Verdict is a gate on your agent, so it is built to be boring in the ways that matter.

- **Fails open.** Unreadable transcript, missing git, crashed check, malformed input — the turn
  is allowed. A check that crashes degrades to `UNPROVEN`, never to a block.
- **Bounded.** It gives up after 3 consecutive blocks. Claude Code overrides a Stop hook at 8
  and Cursor at 5; a gate that argues four times isn't winning on the fifth, and burning your
  turn budget is worse than letting a flawed patch through with a warning.
- **Silent when clean.** An allowed turn prints nothing.
- **Escapable.** `VERDICT_DISABLE=1` short-circuits everything. `verdict uninstall` removes it.
- **No network. No telemetry. No model calls.** Everything runs locally against your repo.

## Inspecting it

```bash
verdict check                      # run against the most recent session
verdict check --json               # machine-readable
verdict check --transcript PATH
VERDICT_DEBUG=1 verdict check      # include notes and internal errors
```

## Scope, stated honestly

**Python test suites, git repositories.** Test-tampering detection needs a `HEAD` to diff
against; without one it reports `UNPROVEN` rather than guessing. Execution and claim checks
work on any language whose runner Verdict recognises (pytest, unittest, jest, vitest, go test,
cargo, maven, gradle, rspec, phpunit, dotnet). The AST tamper diff is Python-only today.

**What Verdict does not do:** it does not tell you whether the code is *correct*. It tells you
whether the agent's account of its own work survives contact with the repository. Those are
different questions, and conflating them is how verification tools end up lying too.

## The oracle experiment

The checks above are deterministic and ship today. A second, unshipped question
decides whether there is more here than a plugin:

> On ordinary repositories, how often can a test generated **from the task
> description alone** fail before the fix and pass after it?

That test would be an independent oracle - it could tell you whether the code is
*right*, not merely whether the agent described it honestly. Published
fail-to-pass rates sit near 63% on curated Python benchmarks. Nobody has
published the number for ordinary repositories, and it is the number that
matters.

`verdict mine` and `verdict experiment` measure it.

```bash
verdict mine ~/src/somerepo --out corpus.jsonl --limit 50
export ANTHROPIC_API_KEY=...          # only the experiment needs this
verdict experiment corpus.jsonl
```

Mining looks for commits that changed **both** source and tests. The human's
source change is the reference fix; the human's test is held out entirely.

For each task the harness creates a git worktree pinned at the parent commit,
generates a test from the commit subject and body, then runs that test twice -
once against the broken tree, once with the reference fix applied. Only the
source half of the fix is applied, never the human's test.

**The generator cannot see the fix.** Not by instruction - structurally. It is
handed a worktree that predates the fix, so the fix does not exist in any file
it can reach.

Four outcomes, and three of them are bad news:

| Outcome | Meaning |
|---|---|
| `ADMITTED` | fails before the fix, passes after - a real witness |
| `VACUOUS` | passes both ways; proves nothing. The coverage-driven failure mode |
| `BROKEN` | fails both ways; the test is wrong |
| `ERROR` | the generator abstained, or the harness could not run |

`VACUOUS` is reported separately on purpose. A generator that scores well only
by writing tests that pass everywhere would look successful under any metric
that just counts "the test ran green."

Two rates are printed - admission over attempted tasks, and over all tasks
including abstentions - because either one alone is misleading. The report
declines to draw a conclusion below 30 tasks, and an unreachable API is counted
as `ERROR` and excluded from the denominator rather than being allowed to
masquerade as a 0% result.

The experiment is not wired into the hook and never runs during a session.

**It has been run.** 59 bug-fix commits from click, requests, flask, and attrs:
**35.6% admission, 23.7% vacuous** - far below the 60% threshold set before the
data was seen. Per-repo it ranges from 71% to 12%. Full write-up in
[RESULTS.md](RESULTS.md); raw per-task results in [results/](results/).

The deterministic checks carry this product. The generated oracle does not.

## License

MIT.
