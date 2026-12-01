"""Lightweight interval abstract interpretation for loop-bound auditing.

Inspired by Cousot & Cousot (1977): instead of tracking one concrete value
per variable, track an *interval* ``[low, high]`` that over-approximates
every value the variable can take. If the interval proves an array access
is in-bounds, the access is safe; if it *may* be out-of-bounds, the code
deserves a review — the classic off-by-one hiding in ``<=`` vs ``<``.

This module is deliberately small and honest:

* :class:`Interval` is exact interval arithmetic (add/sub/mul, intersect,
  hull-union, containment). No widening, no path sensitivity — it is a
  *checker*, not a verifier.
* :func:`check_array_access` answers the one question the auditor needs:
  "can this index interval escape ``[0, size)``?"
* :func:`scan_source` is a heuristic AST pass that flags the two patterns
  that actually cause off-by-ones in this repo's style: ``range(len(x)+1)``
  and ``while i <= len(x)`` (or ``<= n`` where ``n`` bounds a fixed-size
  buffer). Findings are *review prompts*, never proof obligations.

Explicit scope limits of the heuristic (deliberate, not oversights):

* **Direct AST only, no alias tracking.** If the index is copied to
  another name (``j = i; arr[j]``) or passed through a helper
  (``use(i)``), the scanner does not follow it and may miss the pattern.
  That is accepted: the scanner targets the direct ``arr[i]`` idiom that
  dominates this codebase, and alias analysis would be a different tool.
* **No interprocedural analysis.** Updates hidden inside called functions
  are invisible; ``_update_direction`` returning ``None`` ("unknown") is
  treated as possibly-increasing, never as proof of safety.
* **Subscript check is syntactic.** ``arr[i]`` counts even when the
  subscript is guarded by a ``break`` or ``if`` — the scanner asks for
  human review, it does not decide reachability.

Stdlib only. No provider, no I/O beyond reading the files the caller names.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

_NEG_INF = float("-inf")
_POS_INF = float("inf")


@dataclass(frozen=True)
class Interval:
    """Closed interval ``[low, high]`` over the reals (``±inf`` allowed)."""

    low: float
    high: float

    def __post_init__(self) -> None:
        """Refuse an empty interval (``low > high``)."""
        if self.low > self.high:
            raise ValueError(f"empty interval [{self.low}, {self.high}]")

    @classmethod
    def point(cls, value: float) -> Interval:
        """Singleton interval for one known value."""
        return cls(float(value), float(value))

    @classmethod
    def top(cls) -> Interval:
        """The whole line — "unknown, could be anything"."""
        return cls(_NEG_INF, _POS_INF)

    @property
    def width(self) -> float:
        """``high - low`` (``inf`` for unbounded intervals)."""
        return self.high - self.low

    def contains(self, value: float) -> bool:
        """Whether ``value`` lies in this interval (inclusive)."""
        return self.low <= value <= self.high

    def is_subset_of(self, other: Interval) -> bool:
        """Whether every value here is also in ``other``."""
        return other.low <= self.low and self.high <= other.high

    def intersect(self, other: Interval) -> Interval | None:
        """Overlap of two intervals, or ``None`` when disjoint."""
        low = max(self.low, other.low)
        high = min(self.high, other.high)
        if low > high:
            return None
        return Interval(low, high)

    def hull(self, other: Interval) -> Interval:
        """Smallest interval containing both (interval union)."""
        return Interval(min(self.low, other.low), max(self.high, other.high))

    def add(self, other: Interval) -> Interval:
        """Interval addition: ``[a,b] + [c,d] = [a+c, b+d]``."""
        return Interval(self.low + other.low, self.high + other.high)

    def sub(self, other: Interval) -> Interval:
        """Interval subtraction: ``[a,b] - [c,d] = [a-d, b-c]``."""
        return Interval(self.low - other.high, self.high - other.low)

    def mul(self, other: Interval) -> Interval:
        """Interval multiplication (all four corner products)."""
        products = [
            self.low * other.low,
            self.low * other.high,
            self.high * other.low,
            self.high * other.high,
        ]
        return Interval(min(products), max(products))

    def scale(self, factor: float) -> Interval:
        """Multiply by a scalar (negative factors flip the interval)."""
        return self.mul(Interval.point(factor))


def range_interval(start: int, stop: int, step: int = 1) -> Interval:
    """Index interval produced by ``range(start, stop, step)``.

    ``range`` excludes ``stop`` — the fact this whole module exists to
    enforce. For a positive step the produced values are
    ``[start, stop-1]``; for a negative step ``[stop+1, start]``.
    An empty range yields the empty interval's closest honest answer:
    ``[0, -1]`` is refused by :class:`Interval`, so callers must check
    ``stop <= start`` (positive step) themselves — see
    :func:`check_range_against_size`.
    """
    if step == 0:
        raise ValueError("range step must not be 0")
    if step > 0:
        if stop <= start:
            raise ValueError(f"empty range({start}, {stop}, {step})")
        return Interval(float(start), float(stop - 1))
    if stop >= start:
        raise ValueError(f"empty range({start}, {stop}, {step})")
    return Interval(float(stop + 1), float(start))


def check_range_against_size(start: int, stop: int, step: int, array_size: int) -> bool:
    """Whether ``range(start, stop, step)`` stays inside ``[0, array_size)``.

    Returns ``True`` when every produced index is a valid subscript.
    This is the off-by-one test: ``range(0, n)`` passes for a size-``n``
    array, ``range(0, n + 1)`` fails — the ``+1`` is the bug.
    """
    if array_size < 0:
        raise ValueError("array_size must be >= 0")
    if step == 0:
        raise ValueError("range step must not be 0")
    # Empty range touches nothing, so it is trivially in-bounds.
    if (step > 0 and stop <= start) or (step < 0 and stop >= start):
        return True
    produced = range_interval(start, stop, step)
    return produced.is_subset_of(Interval(0.0, float(array_size - 1)))


def check_array_access(index: Interval, array_size: int) -> bool:
    """Whether an index interval is provably inside ``[0, array_size)``.

    ``False`` means "may be out-of-bounds" (review it), not "is
    out-of-bounds" — interval analysis over-approximates by design.
    """
    if array_size < 0:
        raise ValueError("array_size must be >= 0")
    if array_size == 0:
        return False
    return index.is_subset_of(Interval(0.0, float(array_size - 1)))


def while_condition_max_index(op: str, bound: float) -> Interval:
    """Max index reachable under a ``while i <op> bound`` guard.

    ``<`` caps ``i`` at ``bound - 1``; ``<=`` caps it at ``bound`` — the
    one-character difference that walks off the end of a fixed-size array.
    ``op`` must be ``"<"`` or ``"<="``.
    """
    if op == "<":
        return Interval(_NEG_INF, float(bound) - 1.0)
    if op == "<=":
        return Interval(_NEG_INF, float(bound))
    raise ValueError(f"unsupported comparison {op!r}; expected '<' or '<='")


@dataclass(frozen=True)
class IntervalFinding:
    """One heuristic off-by-one review prompt from :func:`scan_source`."""

    filename: str
    lineno: int
    kind: str  # "range_len_plus_one" | "while_lte_len" | "while_lte_bound"
    message: str

    def to_dict(self) -> dict:
        """Serialise for JSON output."""
        return {
            "filename": self.filename,
            "lineno": self.lineno,
            "kind": self.kind,
            "message": self.message,
        }


def _is_len_call(node: ast.AST) -> bool:
    """Whether ``node`` is a ``len(...)`` call."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"


def _len_target(node: ast.AST) -> str | None:
    """Name inside ``len(x)`` when ``x`` is a plain name, else ``None``."""
    if _is_len_call(node) and isinstance(node, ast.Call) and node.args:
        arg = node.args[0]
        if isinstance(arg, ast.Name):
            return arg.id
    return None


def _uses_name_as_subscript(body: list[ast.stmt], name: str) -> bool:
    """Whether ``name`` is used as a subscript index inside ``body``.

    Matches ``arr[i]`` (slice is the name itself) and ``arr[i + 1]`` /
    ``arr[i - 1]`` (the name appears anywhere in the slice expression).
    A bare read like ``print(i)`` does *not* count — the variable must
    actually index something for the off-by-one to matter.
    """
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Subscript):
                for child in ast.walk(node.slice):
                    if isinstance(child, ast.Name) and child.id == name:
                        return True
    return False


def _update_direction(body: list[ast.stmt], name: str) -> str | None:
    """Direction ``name`` moves inside ``body``: "increasing"/"decreasing"/None.

    Recognises ``i += 1`` / ``i = i + 1`` (increasing) and ``i -= 1`` /
    ``i = i - 1`` (decreasing). Returns ``None`` when no update is found
    (the loop may be infinite, or the update is too complex to see — the
    caller treats ``None`` as "unknown", not as "safe").
    """
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                if node.target.id != name:
                    continue
                if isinstance(node.op, ast.Add):
                    return "increasing"
                if isinstance(node.op, ast.Sub):
                    return "decreasing"
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if not (isinstance(target, ast.Name) and target.id == name):
                    continue
                value = node.value
                if isinstance(value, ast.BinOp) and isinstance(value.left, ast.Name):
                    if value.left.id != name:
                        continue
                    if isinstance(value.op, ast.Add):
                        return "increasing"
                    if isinstance(value.op, ast.Sub):
                        return "decreasing"
    return None


def scan_source(source: str, filename: str = "<source>") -> list[IntervalFinding]:
    """Heuristic off-by-one scan of one Python source string.

    Flags (as *review prompts*, not errors):

    * ``range(len(x) + 1)`` / ``range(..., len(x) + 1)`` — the produced
      index ``len(x)`` is out-of-bounds for ``x``.
    * ``while i <= len(x)`` where ``i`` is a bare index variable *used as
      a subscript* in the body — ``i`` can equal ``len(x)``.
    * ``while i <= n`` where ``i`` is a bare index used as a subscript
      and ``n`` is a plain name — same risk when ``n`` is a buffer size;
      flagged for review because the scanner cannot prove what ``n`` holds.

    ``while i < len(x)`` and ``range(len(x))`` are *not* flagged: they are
    the correct idioms. ``while pos + 8 <= len(x)`` is also *not* flagged:
    the left side is arithmetic ("at least 8 bytes remain"), not a bare
    index, so the guard is the safe idiom for chunked parsing. A bare
    ``while i <= n`` whose ``i`` never indexes anything (a size, bound, or
    decreasing counter) is likewise *not* flagged — the off-by-one only
    matters when the variable actually subscripts.
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return []
    findings: list[IntervalFinding] = []
    for node in ast.walk(tree):
        # range(len(x) + 1) — stop is len(x)+1, so index len(x) is produced.
        is_range_call = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "range"
        )
        if is_range_call:
            for arg in node.args:
                if (
                    isinstance(arg, ast.BinOp)
                    and isinstance(arg.op, ast.Add)
                    and _is_len_call(arg.left)
                    and isinstance(arg.right, ast.Constant)
                    and arg.right.value == 1
                ):
                    target = _len_target(arg.left) or "?"
                    findings.append(
                        IntervalFinding(
                            filename=filename,
                            lineno=node.lineno,
                            kind="range_len_plus_one",
                            message=(
                                f"range(..., len({target}) + 1) produces index "
                                f"len({target}), which is out-of-bounds for {target}; "
                                "use range(len(...)) or guard the last iteration."
                            ),
                        )
                    )
        # while i <= len(x) / while i <= n — only when the left side is a
        # bare index variable *used as a subscript* in the body.
        # `while pos + 8 <= len(x)` (arithmetic left side) and bare
        # counters/sizes that never index anything are not flagged.
        if isinstance(node, ast.While) and isinstance(node.test, ast.Compare):
            test = node.test
            if (
                len(test.ops) == 1
                and isinstance(test.ops[0], ast.LtE)
                and len(test.comparators) == 1
                and isinstance(test.left, ast.Name)
            ):
                index_name = test.left.id
                if not _uses_name_as_subscript(node.body, index_name):
                    continue  # not an index — size/bound/counter, not our bug
                if _update_direction(node.body, index_name) == "decreasing":
                    continue  # decreasing counter, not a forward index
                comparator = test.comparators[0]
                target = _len_target(comparator)
                if target is not None:
                    findings.append(
                        IntervalFinding(
                            filename=filename,
                            lineno=node.lineno,
                            kind="while_lte_len",
                            message=(
                                f"while ... <= len({target}) lets the index reach "
                                f"len({target}), which is out-of-bounds for {target}; "
                                "use < instead of <=."
                            ),
                        )
                    )
                elif isinstance(comparator, ast.Name):
                    findings.append(
                        IntervalFinding(
                            filename=filename,
                            lineno=node.lineno,
                            kind="while_lte_bound",
                            message=(
                                f"while ... <= {comparator.id} may walk one past "
                                f"the end if {comparator.id} is a size/bound; "
                                "confirm < vs <= against the buffer size."
                            ),
                        )
                    )
    return findings


def scan_file(path: Path) -> list[IntervalFinding]:
    """Scan one file on disk (unreadable / unparsable files yield no findings)."""
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return scan_source(source, filename=str(path))


def scan_project(project_dir: Path) -> list[IntervalFinding]:
    """Scan every ``*.py`` file under ``project_dir`` (sorted, deterministic)."""
    findings: list[IntervalFinding] = []
    for path in sorted(project_dir.rglob("*.py")):
        if any(part in {"__pycache__", ".venv", "venv", "node_modules"} for part in path.parts):
            continue
        findings.extend(scan_file(path))
    return findings


__all__ = [
    "Interval",
    "IntervalFinding",
    "check_array_access",
    "check_range_against_size",
    "range_interval",
    "scan_file",
    "scan_project",
    "scan_source",
    "while_condition_max_index",
]
