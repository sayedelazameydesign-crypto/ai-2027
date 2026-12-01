"""Unit tests for interval abstract interpretation (stdlib only)."""

from __future__ import annotations

import pytest

from ai2027_protocol.interval_analysis import (
    Interval,
    check_array_access,
    check_range_against_size,
    range_interval,
    scan_source,
    while_condition_max_index,
)


def test_interval_arithmetic() -> None:
    a = Interval(1.0, 3.0)
    b = Interval(2.0, 4.0)
    assert a.add(b) == Interval(3.0, 7.0)
    assert a.sub(b) == Interval(-3.0, 1.0)
    assert a.mul(b) == Interval(2.0, 12.0)
    assert a.hull(b) == Interval(1.0, 4.0)
    assert a.intersect(b) == Interval(2.0, 3.0)
    assert Interval(0.0, 1.0).intersect(Interval(2.0, 3.0)) is None


def test_interval_containment() -> None:
    assert Interval(0.0, 9.0).contains(9.0)
    assert not Interval(0.0, 9.0).contains(10.0)
    assert Interval(2.0, 5.0).is_subset_of(Interval(0.0, 9.0))
    assert not Interval(0.0, 10.0).is_subset_of(Interval(0.0, 9.0))


def test_interval_rejects_empty() -> None:
    with pytest.raises(ValueError):
        Interval(5.0, 4.0)


def test_range_interval_excludes_stop() -> None:
    # range(0, 10) -> [0, 9]; the stop itself is never produced.
    assert range_interval(0, 10) == Interval(0.0, 9.0)
    assert range_interval(2, 5) == Interval(2.0, 4.0)
    # Negative step: range(10, 0, -1) -> [1, 10]
    assert range_interval(10, 0, -1) == Interval(1.0, 10.0)
    with pytest.raises(ValueError):
        range_interval(0, 10, 0)
    with pytest.raises(ValueError):
        range_interval(5, 5)  # empty


def test_check_range_against_size_off_by_one() -> None:
    # The classic bug: range(0, n+1) walks one past a size-n array.
    assert check_range_against_size(0, 10, 1, 10) is True
    assert check_range_against_size(0, 11, 1, 10) is False
    assert check_range_against_size(0, 9, 1, 10) is True
    # Empty range touches nothing.
    assert check_range_against_size(5, 5, 1, 10) is True


def test_check_array_access() -> None:
    assert check_array_access(Interval(0.0, 9.0), 10) is True
    assert check_array_access(Interval(0.0, 10.0), 10) is False
    assert check_array_access(Interval(-1.0, 5.0), 10) is False
    assert check_array_access(Interval(0.0, 0.0), 0) is False


def test_while_condition_lt_vs_lte() -> None:
    # < caps at bound-1 (safe for size-bound arrays); <= caps at bound (bug).
    # The low end is -inf (start unknown), so full subset checks need an
    # explicit [0, high] interval — the high end is what decides safety.
    assert while_condition_max_index("<", 10).high == 9.0
    assert while_condition_max_index("<=", 10).high == 10.0
    assert check_array_access(Interval(0.0, 9.0), 10) is True
    assert check_array_access(Interval(0.0, 10.0), 10) is False
    with pytest.raises(ValueError):
        while_condition_max_index("==", 10)


def test_scan_source_flags_range_len_plus_one() -> None:
    source = "for i in range(len(items) + 1):\n    print(items[i])\n"
    findings = scan_source(source)
    assert len(findings) == 1
    assert findings[0].kind == "range_len_plus_one"
    assert findings[0].lineno == 1


def test_scan_source_flags_while_lte_len() -> None:
    source = "i = 0\nwhile i <= len(items):\n    print(items[i])\n    i += 1\n"
    findings = scan_source(source)
    assert len(findings) == 1
    assert findings[0].kind == "while_lte_len"


def test_scan_source_flags_while_lte_named_bound() -> None:
    source = "while i <= n:\n    print(arr[i])\n    i += 1\n"
    findings = scan_source(source)
    assert len(findings) == 1
    assert findings[0].kind == "while_lte_bound"


def test_scan_source_ignores_non_index_counters() -> None:
    # A bare `while i <= n` whose `i` never subscripts is a size/bound/
    # counter, not an array index — the off-by-one cannot bite there.
    assert scan_source("while i <= n:\n    i += 1\n") == []
    assert scan_source("while i <= len(items):\n    i += 1\n") == []
    # Decreasing counter that happens to subscript is not a forward index.
    assert scan_source("while i <= n:\n    print(arr[i])\n    i -= 1\n") == []
    # Subscript with offset still counts as index usage.
    findings = scan_source("while i <= n:\n    print(arr[i + 1])\n    i += 1\n")
    assert len(findings) == 1
    assert findings[0].kind == "while_lte_bound"


def test_scan_source_documents_alias_limitation() -> None:
    # Explicit scope limit (see module docstring): no alias tracking.
    # `j = i; arr[j]` hides the index behind another name, so the direct
    # AST check misses it. This test pins the current behaviour so a
    # future alias-aware upgrade changes it deliberately, not silently.
    assert scan_source("while i <= len(items):\n    j = i\n    print(items[j])\n    i += 1\n") == []
    # Passing the index through a helper is likewise out of scope.
    assert scan_source("while i <= len(items):\n    use(i)\n    i += 1\n") == []


def test_scan_source_ignores_correct_idioms() -> None:
    assert scan_source("for i in range(len(items)):\n    print(items[i])\n") == []
    assert scan_source("while i < len(items):\n    i += 1\n") == []
    assert scan_source("for i in range(10):\n    print(i)\n") == []
    assert scan_source("def broken(:\n") == []  # syntax error -> no findings, no crash
    # "N bytes remain" chunked-parsing idiom: left side is arithmetic, not
    # a bare index, so `<=` is the safe guard here.
    assert scan_source("while pos + 8 <= len(data):\n    pos += 8\n") == []
    assert scan_source("while pos + 4 <= limit:\n    pos += 1\n") == []
