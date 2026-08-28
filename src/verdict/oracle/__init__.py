"""The oracle experiment.

Separate from the hook on purpose. The hook ships today and makes no
model calls; this package exists to measure whether a *generated* oracle
is good enough to build a product on, and it is not wired into the gate.

Run it with `verdict experiment`. Requires the `oracle` extra.
"""

from .corpus import Task
from .validate import Outcome

__all__ = ["Task", "Outcome"]
