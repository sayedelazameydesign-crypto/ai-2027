// Representing a 2D matrix in C++ with std::vector<std::vector<T>>.
//
// vector<vector<int>> is the idiomatic "built-in style" 2D matrix: easy to
// build, resize, and index. For maximum performance on large, fixed-size
// matrices, consider a single flat std::vector<T> with (row * cols + col)
// indexing instead (see notes below).

#include <iostream>
#include <vector>

using Matrix = std::vector<std::vector<int>>;

Matrix make_matrix(int rows, int cols, int start = 1) {
    Matrix m(rows, std::vector<int>(cols));
    for (int i = 0; i < rows; ++i)
        for (int j = 0; j < cols; ++j)
            m[i][j] = start + i * cols + j;
    return m;
}

// Matrix multiplication: (r x n) @ (n x c) -> (r x c)
Matrix multiply(const Matrix& A, const Matrix& B) {
    int r = A.size(), n = B.size(), c = B[0].size();
    Matrix out(r, std::vector<int>(c, 0));
    for (int i = 0; i < r; ++i)
        for (int k = 0; k < n; ++k)
            for (int j = 0; j < c; ++j)
                out[i][j] += A[i][k] * B[k][j];
    return out;
}

void print(const Matrix& m) {
    for (const auto& row : m) {
        for (int v : row) std::cout << v << ' ';
        std::cout << '\n';
    }
}

int main() {
    Matrix A = make_matrix(2, 3);  // 2x3
    Matrix B = {{1, 0, 1},
                {0, 1, 0},
                {1, 0, 1}};        // 3x3

    std::cout << "A:\n";
    print(A);
    std::cout << "\nA * B:\n";
    print(multiply(A, B));

    // Accessing a cell, a row, a column.
    std::cout << "\nA[1][2] = " << A[1][2] << '\n';

    // Performance note: a flat vector avoids per-row heap allocations.
    // int rows = 2, cols = 3;
    // std::vector<int> flat(rows * cols);
    // flat[i * cols + j] = value;  // index math
    return 0;
}
