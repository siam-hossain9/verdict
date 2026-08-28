"""Measure how often issue-derived oracle generation produces a real witness.

This experiment exists to answer one question, and the answer decides
whether the paid tier of this product is worth building:

    On ordinary repositories, what fraction of tasks yield a test that
    fails before the fix and passes after it?

Published fail-to-pass rates sit around 63% on curated Python bug-fix
benchmarks. If the number here lands far below that, the generated oracle
cannot carry a product and the deterministic checks are the whole thing.

Two rates are reported, and the gap between them matters:

    admission over attempted  - of tasks the generator was willing to try
    admission over all        - of every task, counting abstentions

A generator that abstains often but is right when it commits is a
different product from one that always answers and is often vacuous. Both
numbers are printed because either alone is misleading.
"""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import generate as gen
from .corpus import Task
from .validate import Outcome, Result, Sandbox, validate


@dataclass
class Record:
    task_id: str
    subject: str
    outcome: str
    detail: str = ""
    abstained: bool = False
    abstain_reason: str = ""
    error: str = ""
    test_source: str = ""
    raw: str = ""


@dataclass
class Report:
    records: list[Record] = field(default_factory=list)

    @property
    def counts(self) -> Counter:
        return Counter(r.outcome for r in self.records)

    @property
    def total(self) -> int:
        return len(self.records)

    @property
    def attempted(self) -> int:
        """Tasks where a test was actually produced and run."""
        return sum(1 for r in self.records if not r.abstained and not r.error)

    @property
    def admitted(self) -> int:
        return self.counts[Outcome.ADMITTED.value]

    def rate_over_attempted(self) -> float:
        return self.admitted / self.attempted if self.attempted else 0.0

    def rate_over_all(self) -> float:
        return self.admitted / self.total if self.total else 0.0

    def render(self) -> str:
        c = self.counts
        lines = [
            "",
            "  Oracle generation experiment",
            "  " + "-" * 52,
            f"  tasks                 {self.total}",
            f"  generated + run       {self.attempted}",
            f"  abstained             {sum(1 for r in self.records if r.abstained)}",
            f"  errored               {sum(1 for r in self.records if r.error)}",
            "",
            f"  ADMITTED  (fails pre, passes post)   {c[Outcome.ADMITTED.value]}",
            f"  VACUOUS   (passes both - proves nil) {c[Outcome.VACUOUS.value]}",
            f"  BROKEN    (fails both)               {c[Outcome.BROKEN.value]}",
            f"  ERROR     (could not run)            {c[Outcome.ERROR.value]}",
            "",
            f"  admission over attempted   {self.rate_over_attempted():.1%}",
            f"  admission over all tasks   {self.rate_over_all():.1%}",
            "",
        ]

        threshold = 0.60
        if self.total < 30:
            lines.append(f"  Sample of {self.total} is too small to decide anything. Mine more tasks.")
        elif self.rate_over_all() >= threshold:
            lines.append(f"  Above the {threshold:.0%} decision threshold. The generated oracle is viable.")
        else:
            lines.append(f"  Below the {threshold:.0%} decision threshold.")
            lines.append("  The deterministic checks are carrying the product; the oracle is not.")
        lines.append("")
        return "\n".join(lines)

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(
            "\n".join(json.dumps(asdict(r)) for r in self.records) + "\n", encoding="utf-8"
        )


def run_one(task: Task, client=None, effort: str = "high", backend: str = "cli") -> Record:
    """Generate a witness for one task and classify it."""
    try:
        with Sandbox(task) as box:
            produced = gen.generate(task, box.tree, client=client, effort=effort, backend=backend)

            if produced.abstained:
                return Record(task.task_id, task.subject, Outcome.ERROR.value,
                              abstained=True, abstain_reason=produced.reason,
                              detail="generator declined")
            if produced.error:
                return Record(task.task_id, task.subject, Outcome.ERROR.value,
                              error=produced.error, detail="generation failed",
                              raw=produced.raw)
    except (RuntimeError, OSError) as exc:
        return Record(task.task_id, task.subject, Outcome.ERROR.value,
                      error=str(exc)[:300], detail="sandbox failed")

    # Validation gets its own sandbox so the generator's tree is gone by
    # the time the fix is applied - nothing it wrote can leak forward.
    result: Result = validate(task, produced.test_source)
    return Record(
        task_id=task.task_id,
        subject=task.subject,
        outcome=result.outcome.value,
        detail=result.detail,
        test_source=produced.test_source,
    )


def run(tasks: list[Task], client=None, effort: str = "high", backend: str = "cli",
        jobs: int = 1, on_result=None) -> Report:
    """Run the corpus, optionally with `jobs` tasks in flight at once.

    Each task is almost entirely subprocess wait - a model call, then two
    pytest runs - so threads are the right tool and the speedup is close
    to linear until the provider rate-limits you.
    """
    report = Report()
    total = len(tasks)

    if jobs <= 1:
        for index, task in enumerate(tasks, 1):
            record = run_one(task, client=client, effort=effort, backend=backend)
            report.records.append(record)
            if on_result:
                on_result(index, total, record)
        return report

    done = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(run_one, task, client, effort, backend): task
            for task in tasks
        }
        for future in as_completed(futures):
            task = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # noqa: BLE001 - one task must not sink the run
                record = Record(task.task_id, task.subject, Outcome.ERROR.value,
                                error=str(exc)[:300], detail="task raised")
            report.records.append(record)
            done += 1
            if on_result:
                on_result(done, total, record)
    return report
