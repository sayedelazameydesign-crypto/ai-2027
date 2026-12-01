"""Database storage of a matrix as one cell per row.

Demonstrates the guidance: store each value as a record tagged with (matrix_id,
row, col) instead of one huge field. Uses SQLite (stdlib only); works the same
way on Postgres/MySQL with the schema in sql_storage.sql.
"""

import sqlite3

SCHEMA = """
CREATE TABLE matrices (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    rows INTEGER NOT NULL,
    cols INTEGER NOT NULL
);
CREATE TABLE matrix_cells (
    matrix_id INTEGER NOT NULL,
    row_idx   INTEGER NOT NULL,
    col_idx   INTEGER NOT NULL,
    value     REAL NOT NULL,
    PRIMARY KEY (matrix_id, row_idx, col_idx)
);
"""

M = [[1, 2, 3],
     [4, 5, 6]]


def store(conn, name, matrix):
    cur = conn.cursor()
    cur.execute("INSERT INTO matrices (name, rows, cols) VALUES (?, ?, ?)",
                (name, len(matrix), len(matrix[0])))
    mid = cur.lastrowid
    cur.executemany(
        "INSERT INTO matrix_cells (matrix_id, row_idx, col_idx, value) VALUES (?, ?, ?, ?)",
        [(mid, i, j, v) for i, row in enumerate(matrix) for j, v in enumerate(row)],
    )
    conn.commit()
    return mid


def load(conn, matrix_id):
    cur = conn.cursor()
    rows, cols = cur.execute(
        "SELECT rows, cols FROM matrices WHERE id = ?", (matrix_id,)
    ).fetchone()
    grid = [[0.0] * cols for _ in range(rows)]
    for r, c, v in cur.execute(
        "SELECT row_idx, col_idx, value FROM matrix_cells WHERE matrix_id = ? "
        "ORDER BY row_idx, col_idx", (matrix_id,)
    ):
        grid[r][c] = v
    return grid


def main():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    mid = store(conn, "demo", M)
    restored = load(conn, mid)
    print("Stored matrix id:", mid)
    for row in restored:
        print(row)
    assert restored == M
    print("OK: matrix round-tripped through the database.")


if __name__ == "__main__":
    main()
