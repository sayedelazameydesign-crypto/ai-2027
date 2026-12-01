#!/usr/bin/env python3
"""Unit and CLI tests for db_example.py and sql_storage.sql."""

from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
DB_EXAMPLE_PATH = EXAMPLE_DIR / "db_example.py"
SQL_STORAGE_PATH = EXAMPLE_DIR / "sql_storage.sql"


def _load_db_module():
    spec = importlib.util.spec_from_file_location("db_example", DB_EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DatabaseMatrixExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db = _load_db_module()

    def _fresh_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.executescript(self.db.SCHEMA)
        return conn

    def test_cli_runs_and_prints_expected_output(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(DB_EXAMPLE_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Stored matrix id: 1", proc.stdout)
        self.assertIn("[1.0, 2.0, 3.0]", proc.stdout)
        self.assertIn("[4.0, 5.0, 6.0]", proc.stdout)
        self.assertIn("OK: matrix round-tripped through the database.", proc.stdout)

    def test_store_and_load_roundtrip_demo_matrix(self) -> None:
        with self._fresh_conn() as conn:
            mid = self.db.store(conn, "demo", self.db.M)
            self.assertEqual(mid, 1)
            restored = self.db.load(conn, mid)
            self.assertEqual(restored, [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
            self.assertEqual(restored, self.db.M)

    def test_multiple_matrices_isolated_by_matrix_id(self) -> None:
        m1 = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]
        m2 = [[10.0, 20.0], [30.0, 40.0], [50.0, 60.0]]
        with self._fresh_conn() as conn:
            id1 = self.db.store(conn, "first", m1)
            id2 = self.db.store(conn, "second", m2)
            self.assertNotEqual(id1, id2)
            self.assertEqual(self.db.load(conn, id1), m1)
            self.assertEqual(self.db.load(conn, id2), m2)

    def test_float_negative_and_single_cell_matrices(self) -> None:
        floats = [[-3.5, 0.0, 0.25], [1e-6, 42.125, -99.75]]
        single = [[7.5]]
        with self._fresh_conn() as conn:
            fid = self.db.store(conn, "floats", floats)
            sid = self.db.store(conn, "single", single)
            self.assertEqual(self.db.load(conn, fid), floats)
            self.assertEqual(self.db.load(conn, sid), single)

    def test_primary_key_prevents_duplicate_cell_coordinates(self) -> None:
        with self._fresh_conn() as conn:
            mid = self.db.store(conn, "demo", [[1.0, 2.0]])
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO matrix_cells (matrix_id, row_idx, col_idx, value) "
                    "VALUES (?, 0, 1, 99.0)",
                    (mid,),
                )

    def test_sql_storage_script_schema_queries_cascade_and_sparse(self) -> None:
        sql_script = SQL_STORAGE_PATH.read_text(encoding="utf-8")
        with sqlite3.connect(":memory:") as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(sql_script)

            # Verify both indexes from sql_storage.sql exist.
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            self.assertIn("idx_cells_matrix_row", indexes)
            self.assertIn("idx_cells_matrix_col", indexes)

            # Reconstruct seeded matrix (id = 1) using db_example.load.
            self.assertEqual(
                self.db.load(conn, 1),
                [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
            )

            # Verify single-row query from sql_storage.sql.
            row1 = conn.execute(
                "SELECT col_idx, value FROM matrix_cells "
                "WHERE matrix_id = 1 AND row_idx = 1 ORDER BY col_idx"
            ).fetchall()
            self.assertEqual(row1, [(0, 4.0), (1, 5.0), (2, 6.0)])

            # Sparse matrix: store only non-zero cells, reconstruct zeros elsewhere.
            conn.execute(
                "INSERT INTO matrices (id, name, rows, cols) VALUES (2, 'sparse', 3, 3)"
            )
            conn.execute(
                "INSERT INTO matrix_cells (matrix_id, row_idx, col_idx, value) "
                "VALUES (2, 0, 2, 5.5), (2, 2, 1, -2.0)"
            )
            self.assertEqual(
                self.db.load(conn, 2),
                [[0.0, 0.0, 5.5], [0.0, 0.0, 0.0], [0.0, -2.0, 0.0]],
            )

            # ON DELETE CASCADE removes child cells when parent matrix is deleted.
            conn.execute("DELETE FROM matrices WHERE id = 1")
            remaining = conn.execute(
                "SELECT COUNT(*) FROM matrix_cells WHERE matrix_id = 1"
            ).fetchone()[0]
            self.assertEqual(remaining, 0)


if __name__ == "__main__":
    unittest.main()
