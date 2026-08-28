"""Verdict - check whether a coding agent's completion claim is true.

Three mechanical checks, no model judgment:

  1. proof of execution   did the tests actually run, on this code, and
                          did the runner agree?
  2. claim vs diff        does the closing summary describe work that is
                          actually present?
  3. test tampering       were the tests weakened to make them pass?

Verdicts are three-valued. Only FAIL blocks; UNPROVEN is reported and
never blocks, because a gate that manufactures confidence when it has no
evidence commits the failure it exists to catch.
"""

__version__ = "0.1.0"

from .model import Check, Finding, Severity, Verdict

__all__ = ["Check", "Finding", "Severity", "Verdict", "__version__"]
