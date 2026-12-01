// Representing matrices in JavaScript.
//
// Option 1 (default): nested arrays — the built-in 2D matrix. Easy and flexible.
// Option 2 (large numeric data): a flat TypedArray with (row * cols + col)
//          indexing. Contiguous memory, no per-row objects, faster for big data.

// ---------------------------------------------------------------------------
// Option 1: nested arrays  [[1, 2], [3, 4]]
// ---------------------------------------------------------------------------
const A = [
  [1, 2, 3],
  [4, 5, 6],
];

function matMul(A, B) {
  const r = A.length;
  const n = B.length;
  const c = B[0].length;
  const out = Array.from({ length: r }, () => new Array(c).fill(0));
  for (let i = 0; i < r; i++) {
    for (let k = 0; k < n; k++) {
      for (let j = 0; j < c; j++) {
        out[i][j] += A[i][k] * B[k][j];
      }
    }
  }
  return out;
}

const B = [
  [1, 0, 1],
  [0, 1, 0],
  [1, 0, 1],
];

console.log("A =", A);
console.log("A[1][2] =", A[1][2]); // 6
console.log("A * B =", matMul(A, B));

// ---------------------------------------------------------------------------
// Option 2: TypedArray (Float64Array) for large numeric matrices.
// ---------------------------------------------------------------------------
class FlatMatrix {
  constructor(rows, cols) {
    this.rows = rows;
    this.cols = cols;
    this.data = new Float64Array(rows * cols);
  }
  set(i, j, v) { this.data[i * this.cols + j] = v; }
  get(i, j) { return this.data[i * this.cols + j]; }
  row(i) { return this.data.slice(i * this.cols, i * this.cols + this.cols); }
}

const big = new FlatMatrix(1000, 1000);
big.set(3, 4, 9.5);
console.log("\nFlatMatrix 1000x1000, big.get(3,4) =", big.get(3, 4));
