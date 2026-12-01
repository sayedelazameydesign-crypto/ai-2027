"""Representing matrices in Python with NumPy.

Why NumPy: it stores data in a contiguous, typed, C-backed buffer and vectorizes
operations, so element-wise math and linear algebra are both fast and concise.
"""

import numpy as np

# Build a 2x3 matrix. NumPy keeps the data in a single flat, typed buffer.
A = np.array([[1, 2, 3],
              [4, 5, 6]], dtype=np.int64)
B = np.array([[1, 0, 1],
              [0, 1, 0]], dtype=np.int64)

print("A =\n", A)
print("shape:", A.shape, "dtype:", A.dtype)

# Element-wise operations (no Python loops needed)
print("\nA + B =\n", A + B)
print("A * 2 =\n", A * 2)

# Linear algebra
print("\nTranspose of A:\n", A.T)
print("Matrix product A @ A.T:\n", A @ A.T)  # 2x3 @ 3x2 -> 2x2

# Accessing a single cell / row / column
print("\nA[1, 2] =", A[1, 2])   # 6
print("A[0]    =", A[0])       # first row
print("A[:, 1] =", A[:, 1])    # second column

# For big data: prefer np.zeros / np.empty + a fixed dtype to avoid reallocation.
big = np.zeros((1000, 1000), dtype=np.float64)

if __name__ == "__main__":
    # Quick sanity check that the shapes line up with expectations.
    assert (A @ A.T).shape == (2, 2)
    print("\nOK: NumPy matrix example ran successfully.")
