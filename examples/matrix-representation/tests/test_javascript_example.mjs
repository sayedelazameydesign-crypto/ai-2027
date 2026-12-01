// Unit and CLI tests for examples/matrix-representation/javascript_example.js.
// Uses Node's built-in test runner (node:test) and evaluates the unmodified
// example in an isolated function scope to inspect its functions and classes.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const EXAMPLE_PATH = path.resolve(__dirname, "..", "javascript_example.js");

function loadExampleBindings() {
  const source = fs.readFileSync(EXAMPLE_PATH, "utf8");
  const logs = [];
  const fakeConsole = {
    log: (...args) => logs.push(args),
  };
  const loader = new Function(
    "console",
    `${source}\nreturn { A, B, matMul, FlatMatrix, big };`,
  );
  return { ...loader(fakeConsole), logs };
}

test("CLI execution exits 0 and prints expected matrix results", () => {
  const stdout = execFileSync(process.execPath, [EXAMPLE_PATH], {
    encoding: "utf8",
  });
  assert.match(stdout, /A\[1\]\[2\] = 6/);
  assert.match(stdout, /\[\s*4,\s*2,\s*4\s*\]/);
  assert.match(stdout, /\[\s*10,\s*5,\s*10\s*\]/);
  assert.match(stdout, /FlatMatrix 1000x1000, big\.get\(3,4\) = 9\.5/);
});

test("matMul computes expected 2x3 * 3x3 product matching C++ and NumPy", () => {
  const { A, B, matMul } = loadExampleBindings();
  assert.deepEqual(A, [
    [1, 2, 3],
    [4, 5, 6],
  ]);
  assert.equal(A[1][2], 6);
  assert.deepEqual(matMul(A, B), [
    [4, 2, 4],
    [10, 5, 10],
  ]);
});

test("matMul handles identity, zero, rectangular, 1x1, and negative matrices without mutating inputs", () => {
  const { matMul } = loadExampleBindings();

  const lhs = [
    [2, -1],
    [0, 3],
    [-4, 5],
  ];
  const rhs = [
    [1, 2, -3, 0],
    [4, -2, 1, 5],
  ];
  const lhsSnapshot = structuredClone(lhs);
  const rhsSnapshot = structuredClone(rhs);

  assert.deepEqual(matMul(lhs, rhs), [
    [-2, 6, -7, -5],
    [12, -6, 3, 15],
    [16, -18, 17, 25],
  ]);
  assert.deepEqual(lhs, lhsSnapshot);
  assert.deepEqual(rhs, rhsSnapshot);

  const identity2 = [
    [1, 0],
    [0, 1],
  ];
  assert.deepEqual(matMul(lhs, identity2), lhs);
  assert.deepEqual(matMul([[7]], [[-3]]), [[-21]]);
});

test("FlatMatrix uses contiguous Float64Array storage with accurate row-major indexing", () => {
  const { FlatMatrix, big } = loadExampleBindings();

  assert.ok(big.data instanceof Float64Array);
  assert.equal(big.rows, 1000);
  assert.equal(big.cols, 1000);
  assert.equal(big.data.length, 1_000_000);
  assert.equal(big.get(3, 4), 9.5);
  assert.equal(big.get(0, 0), 0);

  const m = new FlatMatrix(3, 4);
  m.set(0, 0, -1.25);
  m.set(1, 2, 42.5);
  m.set(2, 3, 100.75);

  assert.equal(m.get(0, 0), -1.25);
  assert.equal(m.get(1, 2), 42.5);
  assert.equal(m.get(2, 3), 100.75);
  assert.equal(m.data[1 * 4 + 2], 42.5);

  const row1 = m.row(1);
  assert.ok(row1 instanceof Float64Array);
  assert.deepEqual(Array.from(row1), [0, 0, 42.5, 0]);

  // Mutating the returned slice must not mutate the underlying matrix buffer.
  row1[2] = 999;
  assert.equal(m.get(1, 2), 42.5);
});
