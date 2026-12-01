"""Wavefront parallelism: split a DAG wave into conflict-free sub-waves.

Why this module exists
----------------------
``FleetRunner`` already executes dependency-ordered waves in parallel
threads, but it never asks whether two steps in the *same* wave touch the
same resource. Two steps that both write ``report.md`` (WAW), or where one
writes what the other reads (RAW), race each other even though the DAG
says they are independent. The fix is classic dependence analysis
(RAW / WAR / WAW, as in loop parallelization): build each step's
``read_set`` / ``write_set``, then partition the wave so that conflicting
steps land in *different* sub-waves while independent steps still run
together.

This module is pure stdlib and has no I/O. It does not change the runner;
it gives the runner (or any caller) a safe way to split a wave::

    from fleet2027.wavefront import ResourceAccess, partition_wavefronts

    accesses = [
        ResourceAccess("s1", read_set=frozenset({"in.txt"}), write_set=frozenset({"out.txt"})),
        ResourceAccess("s2", read_set=frozenset({"out.txt"}), write_set=frozenset({"log.txt"})),
    ]
    partition_wavefronts(accesses)  # [["s1"], ["s2"]] — s2 reads what s1 writes

Honest limits
-------------
* Resource names are opaque strings (file paths, keys, topics). The module
  cannot know that ``./out.txt`` and ``out.txt`` are the same file — callers
  must normalize names before building the sets.
* Partitioning is greedy (earliest fitting wave), not optimal graph
  coloring. It is deterministic and safe, which is what a runner needs;
  optimal coloring is NP-hard and buys nothing at fleet scale.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

#: Dependence kinds between two steps (a before b).
RAW = "RAW"  # a writes, b reads  (read-after-write)
WAR = "WAR"  # a reads, b writes  (write-after-read)
WAW = "WAW"  # both write         (write-after-write)


@dataclass(frozen=True)
class ResourceAccess:
    """One step's resource footprint."""

    step_id: str
    read_set: frozenset[str] = frozenset()
    write_set: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """Refuse an empty step id."""
        if not self.step_id:
            raise ValueError("step_id must not be empty")


@dataclass(frozen=True)
class Conflict:
    """One dependence between two steps sharing a resource."""

    first: str
    second: str
    kind: str  # RAW | WAR | WAW
    resource: str

    def to_dict(self) -> dict:
        """Serialise for JSON output."""
        return {
            "first": self.first,
            "second": self.second,
            "kind": self.kind,
            "resource": self.resource,
        }


def dependence_kinds(a: ResourceAccess, b: ResourceAccess) -> tuple[str, ...]:
    """Dependence kinds between ``a`` (earlier) and ``b`` (later).

    Read-read sharing is *not* a dependence — two readers never race.
    Returns a subset of ``(RAW, WAR, WAW)``; empty means independent.
    """
    kinds: list[str] = []
    if a.write_set & b.read_set:
        kinds.append(RAW)
    if a.read_set & b.write_set:
        kinds.append(WAR)
    if a.write_set & b.write_set:
        kinds.append(WAW)
    return tuple(kinds)


def conflicts(a: ResourceAccess, b: ResourceAccess) -> bool:
    """Whether ``a`` and ``b`` cannot run in the same sub-wave."""
    return bool(dependence_kinds(a, b))


def find_conflicts(accesses: Sequence[ResourceAccess]) -> list[Conflict]:
    """Every (pair, kind, resource) dependence, in input order.

    Deterministic: pairs are enumerated ``i < j`` in the order given, and
    resources within a pair are sorted. One :class:`Conflict` per
    (pair, kind, resource) — a pair sharing two resources yields two rows.
    """
    found: list[Conflict] = []
    for i in range(len(accesses)):
        for j in range(i + 1, len(accesses)):
            a, b = accesses[i], accesses[j]
            for resource in sorted(a.write_set & b.read_set):
                found.append(Conflict(a.step_id, b.step_id, RAW, resource))
            for resource in sorted(a.read_set & b.write_set):
                found.append(Conflict(a.step_id, b.step_id, WAR, resource))
            for resource in sorted(a.write_set & b.write_set):
                found.append(Conflict(a.step_id, b.step_id, WAW, resource))
    return found


def partition_wavefronts(accesses: Sequence[ResourceAccess]) -> list[list[str]]:
    """Split ``accesses`` into the fewest greedy conflict-free sub-waves.

    Each step is placed in the earliest sub-wave where it conflicts with
    nothing already there. Steps that never conflict stay together (full
    parallelism); conflicting steps are serialized across sub-waves in
    input order. The result is a list of step-id lists, each runnable in
    parallel. Empty input yields ``[]``.
    """
    waves: list[list[ResourceAccess]] = []
    for access in accesses:
        for wave in waves:
            if all(not conflicts(access, other) for other in wave):
                wave.append(access)
                break
        else:
            waves.append([access])
    return [[item.step_id for item in wave] for wave in waves]


def partition_with_dependencies(
    accesses: Sequence[ResourceAccess],
    depends_on: Mapping[str, Iterable[str]],
) -> list[list[str]]:
    """Wavefront partition that also respects DAG ``depends_on`` edges.

    A step is placed in the earliest sub-wave that (a) conflicts with
    nothing already there *and* (b) sits strictly after every dependency's
    sub-wave. Unknown dependency ids are ignored (the DAG validator owns
    that error); self-dependencies are ignored for the same reason.
    """
    by_id = {item.step_id: item for item in accesses}
    waves: list[list[ResourceAccess]] = []
    wave_index: dict[str, int] = {}
    for access in accesses:
        deps = [
            d
            for d in depends_on.get(access.step_id, ())
            if d in by_id and d != access.step_id
        ]
        earliest = 0
        for dep in deps:
            if dep in wave_index:
                earliest = max(earliest, wave_index[dep] + 1)
        placed = False
        for index in range(earliest, len(waves)):
            wave = waves[index]
            if all(not conflicts(access, other) for other in wave):
                wave.append(access)
                wave_index[access.step_id] = index
                placed = True
                break
        if not placed:
            # No existing wave at/after `earliest` fits: open a new one.
            # (If earliest == len(waves) this is the only possibility.)
            waves.append([access])
            wave_index[access.step_id] = len(waves) - 1
    return [[item.step_id for item in wave] for wave in waves]


__all__ = [
    "RAW",
    "WAR",
    "WAW",
    "Conflict",
    "ResourceAccess",
    "conflicts",
    "dependence_kinds",
    "find_conflicts",
    "partition_wavefronts",
    "partition_with_dependencies",
]
