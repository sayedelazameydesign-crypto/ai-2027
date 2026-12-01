#!/usr/bin/env python3
"""Unit and CLI tests for examples/matrix-representation/python_numpy_example.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = EXAMPLE_DIR / "python_numpy_example.py"


def _load_example_module():
    spec = importlib.util.spec_from_file_location("python_numpy_example", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with contextlib.redirect_stdout(io.StringIO()):
        spec.loader.exec_module(module)
    return module


class PythonNumpyExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_example_module()

    def test_cli_runs_and_prints_expected_results(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(EXAMPLE_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("shape: (2, 3) dtype: int64", proc.stdout)
        self.assertIn("[[14 32]\n [32 77]]", proc.stdout)
        self.assertIn("A[1, 2] = 6", proc.stdout)
        self.assertIn("OK: NumPy matrix example ran successfully.", proc.stdout)

    def test_matrix_shapes_dtypes_and_contiguous_buffer(self) -> None:
        A = self.mod.A
        B = self.mod.B
        big = self.mod.big

        self.assertEqual(A.shape, (2, 3))
        self.assertEqual(B.shape, (2, 3))
        self.assertEqual(A.dtype, np.int64)
        self.assertEqual(B.dtype, np.int64)
        self.assertTrue(A.flags["C_CONTIGUOUS"])

        self.assertEqual(big.shape, (1000, 1000))
        self.assertEqual(big.dtype, np.float64)
        self.assertTrue(big.flags["C_CONTIGUOUS"])
        self.assertEqual(int(np.count_nonzero(big)), 0)

    def test_elementwise_operations(self) -> None:
        A = self.mod.A
        B = self.mod.B

        np.testing.assert_array_equal(
            A + B,
            np.array([[2, 2, 4], [4, 6, 6]], dtype=np.int64),
        )
        np.testing.assert_array_equal(
            A * 2,
            np.array([[2, 4, 6], [8, 10, 12]], dtype=np.int64),
        )

    def test_transpose_and_matrix_product(self) -> None:
        A = self.mod.A

        self.assertEqual(A.T.shape, (3, 2))
        np.testing.assert_array_equal(
            A.T,
            np.array([[1, 4], [2, 5], [3, 6]], dtype=np.int64),
        )

        product = A @ A.T
        self.assertEqual(product.shape, (2, 2))
        np.testing.assert_array_equal(
            product,
            np.array([[14, 32], [32, 77]], dtype=np.int64),
        )

    def test_cell_row_and_column_indexing(self) -> None:
        A = self.mod.A

        self.assertEqual(int(A[1, 2]), 6)
        self.assertEqual(A[0].tolist(), [1, 2, 3])
        self.assertEqual(A[:, 1].tolist(), [2, 5])

    def test_cross_language_product_matches_cpp_and_js(self) -> None:
        A = self.mod.A
        B_3x3 = np.array([[1, 0, 1], [0, 1, 0], [1, 0, 1]], dtype=np.int64)
        self.assertEqual((A @ B_3x3).tolist(), [[4, 2, 4], [10, 5, 10]])


if __name__ == "__main__":
    unittest.main()
