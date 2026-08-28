# Can a test generated from the task description alone verify an agent's work?

**Measured answer: 35.6% of the time. Not often enough to build on.**

Run on 2026-08-28 against 59 real bug-fix commits mined from four ordinary
Python projects. Generator: Claude Opus via `claude -p`, `effort=medium`,
6 concurrent. Reproduce with `verdict mine` and `verdict experiment`.

## Why this question

Verdict's shipped checks verify that an agent described its work honestly.
They cannot tell you whether the code is *correct*, because there is no
independent oracle. If one could be generated cheaply — a test written from
the task description, before the patch exists — that would be a materially
better product. Published fail-to-pass rates sit near 63% on curated Python
benchmarks. Nobody had published the number for ordinary repositories.

## Method

For each mined commit: create a git worktree pinned at the parent, generate a
test from the commit message and the pre-fix source, then run that test twice —
once against the broken tree, once with only the *source* half of the reference
fix applied. The human's own test is never applied.

The generator cannot see the fix. Not by instruction — structurally. It is
handed a tree that predates the fix.

## Result

```
tasks                 59
ADMITTED  (fails pre, passes post)   21
VACUOUS   (passes both - proves nil) 14
BROKEN    (fails both)               23
ERROR                                 1

admission over all tasks   35.6%
vacuous rate               23.7%
```

Breakdown of the 23 broken: 13 real assertion failures, 5 fixture/setup
errors, 4 collection errors, 1 test contradicting the fix. No environment
failures.

**Robustness.** Even if all 9 ambiguous broken cases were harness bugs rather
than generator failures, admission would be 42% — still far below the 60%
threshold set before the data was seen. The conclusion does not depend on the
residual uncertainty.

## Per-repository

| Repo | Tasks | Admission |
|---|---|---|
| requests | 7 | 71% |
| click | 30 | 43% |
| flask | 6 | 17% |
| attrs | 16 | 12% |

A 6x spread across four ordinary projects. `requests` — concrete HTTP
behaviour with observable outputs — nearly clears the bar. `attrs` — metaclass
and slots machinery — is close to useless. Statement length does not predict
this: `requests` has the *shortest* commit messages in the corpus and the
highest score. Domain does.

A verifier whose value swings from 71% to 12% depending on the repository
cannot be sold on a headline number.

## The vacuous rate matters more than the admission rate

Nearly a quarter of generated tests pass with *and* without the fix.

A low admission rate makes the oracle weak — it stays silent when it should
speak. A vacuous test is worse: it goes green on broken code and gets trusted.
That is the precise failure this project exists to catch, reproduced inside the
proposed remedy for it.

## Six harness bugs, each of which would have published a confident wrong number

The instrument was wrong more often than it was right, and every failure looked
like a result:

| Bug | Would have reported |
|---|---|
| Ran bare `python`, no pytest | 0% |
| Timeout below the real 275s cost | ~0% under concurrency |
| Worktree not on `sys.path` | 0% |
| Extracted the explanation, not the test | 47% instead of 64% |
| Model blocked on tool use, narrated the block | 33% spurious errors |
| Repo's own conftest imported a missing package | 0% for an entire repo |

None was visible from the summary line. Each took opening individual records
and asking *why* each failure failed. The measured 35.6% is reported only
because every failure in the final run was categorized by cause first.

This is the strongest argument in the whole project for verification tooling,
and the strongest warning about trusting its output.

## Limitations

- Commit messages are not agent prompts. They are written after the fix, by
  someone who understood it.
- Python only, four projects, n=59.
- `effort=medium`, and the prompt was not tuned. Several failures are missing
  imports in otherwise sound tests — cheap to fix, likely worth a few points.
  Not attempted here: tuning against this corpus and re-reporting would be
  fitting the measurement to the answer, and the gap is too large for it to
  matter. Clearing 60% needs roughly a doubling.

## Conclusion

The deterministic checks carry the product. The generated oracle does not.

Raw per-task results, including every generated test, are reproducible via the
commands above.
