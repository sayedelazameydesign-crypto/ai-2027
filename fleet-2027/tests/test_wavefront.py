"""Unit tests for wavefront conflict partitioning (stdlib only)."""

from __future__ import annotations

import unittest

from fleet2027.wavefront import (
    RAW,
    WAR,
    WAW,
    ResourceAccess,
    conflicts,
    dependence_kinds,
    find_conflicts,
    partition_wavefronts,
    partition_with_dependencies,
)


def _access(step_id: str, reads=(), writes=()) -> ResourceAccess:
    return ResourceAccess(
        step_id=step_id,
        read_set=frozenset(reads),
        write_set=frozenset(writes),
    )


class DependenceTests(unittest.TestCase):
    def test_read_read_is_not_a_conflict(self):
        a = _access("a", reads={"x"})
        b = _access("b", reads={"x"})
        self.assertEqual(dependence_kinds(a, b), ())
        self.assertFalse(conflicts(a, b))

    def test_raw_write_then_read_conflicts(self):
        a = _access("a", writes={"x"})
        b = _access("b", reads={"x"})
        self.assertEqual(dependence_kinds(a, b), (RAW,))

    def test_war_read_then_write_conflicts(self):
        a = _access("a", reads={"x"})
        b = _access("b", writes={"x"})
        self.assertEqual(dependence_kinds(a, b), (WAR,))

    def test_waw_write_write_conflicts(self):
        a = _access("a", writes={"x"})
        b = _access("b", writes={"x"})
        self.assertEqual(dependence_kinds(a, b), (WAW,))

    def test_disjoint_resources_are_independent(self):
        a = _access("a", reads={"x"}, writes={"y"})
        b = _access("b", reads={"z"}, writes={"w"})
        self.assertFalse(conflicts(a, b))

    def test_empty_step_id_is_refused(self):
        with self.assertRaises(ValueError):
            ResourceAccess(step_id="")


class FindConflictsTests(unittest.TestCase):
    def test_find_conflicts_lists_each_resource(self):
        accesses = [
            _access("s1", writes={"a", "b"}),
            _access("s2", reads={"a"}, writes={"b"}),
        ]
        found = find_conflicts(accesses)
        # RAW on "a" (s1 writes, s2 reads) + WAW on "b" (both write).
        self.assertEqual(len(found), 2)
        kinds = {(c.kind, c.resource) for c in found}
        self.assertEqual(kinds, {(RAW, "a"), (WAW, "b")})

    def test_find_conflicts_empty_when_independent(self):
        accesses = [_access("s1", reads={"a"}), _access("s2", reads={"b"})]
        self.assertEqual(find_conflicts(accesses), [])


class PartitionTests(unittest.TestCase):
    def test_independent_steps_share_one_wave(self):
        accesses = [
            _access("s1", reads={"a"}),
            _access("s2", reads={"b"}),
            _access("s3", writes={"c"}),
        ]
        self.assertEqual(partition_wavefronts(accesses), [["s1", "s2", "s3"]])

    def test_conflicting_steps_are_serialized_in_order(self):
        accesses = [
            _access("s1", writes={"out.txt"}),
            _access("s2", reads={"out.txt"}),
            _access("s3", reads={"other.txt"}),
        ]
        # s2 reads what s1 writes -> different waves; s3 is independent
        # and joins the earliest fitting wave (wave 0).
        self.assertEqual(partition_wavefronts(accesses), [["s1", "s3"], ["s2"]])

    def test_empty_input_yields_no_waves(self):
        self.assertEqual(partition_wavefronts([]), [])

    def test_partition_with_dependencies_respects_dag_order(self):
        accesses = [
            _access("a", writes={"x"}),
            _access("b", reads={"y"}),  # independent of a, but depends on it
        ]
        waves = partition_with_dependencies(accesses, {"b": ("a",)})
        self.assertEqual(waves, [["a"], ["b"]])

    def test_partition_with_dependencies_allows_parallel_when_no_edge(self):
        accesses = [
            _access("a", reads={"x"}),
            _access("b", reads={"y"}),
        ]
        waves = partition_with_dependencies(accesses, {})
        self.assertEqual(waves, [["a", "b"]])

    def test_partition_with_dependencies_unknown_dep_is_ignored(self):
        accesses = [_access("a", reads={"x"})]
        waves = partition_with_dependencies(accesses, {"a": ("ghost",)})
        self.assertEqual(waves, [["a"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
