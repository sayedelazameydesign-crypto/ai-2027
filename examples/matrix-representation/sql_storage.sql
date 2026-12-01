-- Storing matrices in a relational database.
--
-- Rule of thumb: do NOT store a whole matrix as one giant text/blob column.
-- Instead store one row per cell, tagged with its matrix id, row, and column.
-- This scales to large and frequently-changing matrices and makes partial
-- updates and sparse matrices cheap.

CREATE TABLE matrices (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    cols        INTEGER NOT NULL
);

-- One cell per row.
CREATE TABLE matrix_cells (
    matrix_id   INTEGER NOT NULL REFERENCES matrices(id) ON DELETE CASCADE,
    row_idx     INTEGER NOT NULL,
    col_idx     INTEGER NOT NULL,
    value       DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (matrix_id, row_idx, col_idx)
);

-- Index helps reconstruct a single row/column quickly.
CREATE INDEX idx_cells_matrix_row ON matrix_cells (matrix_id, row_idx);
CREATE INDEX idx_cells_matrix_col ON matrix_cells (matrix_id, col_idx);

-- Insert a 2x3 matrix.
INSERT INTO matrices (id, name, rows, cols) VALUES (1, 'demo', 2, 3);
INSERT INTO matrix_cells (matrix_id, row_idx, col_idx, value) VALUES
    (1, 0, 0, 1), (1, 0, 1, 2), (1, 0, 2, 3),
    (1, 1, 0, 4), (1, 1, 1, 5), (1, 1, 2, 6);

-- Reconstruct the full matrix in row-major order.
SELECT row_idx, col_idx, value
FROM matrix_cells
WHERE matrix_id = 1
ORDER BY row_idx, col_idx;

-- Fetch just one row.
SELECT col_idx, value
FROM matrix_cells
WHERE matrix_id = 1 AND row_idx = 1
ORDER BY col_idx;

-- Sparse matrices: simply insert only the non-zero cells.
