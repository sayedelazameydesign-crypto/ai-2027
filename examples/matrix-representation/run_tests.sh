#!/usr/bin/env bash
# Test runner for examples/matrix-representation/ (Python/NumPy, C++17, Node.js, SQLite).
# Compiles binaries into a temporary directory and leaves the working tree clean.

set -euo pipefail

EXAMPLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${EXAMPLE_DIR}/../.." && pwd)"

export PYTHONDONTWRITEBYTECODE=1

# Resolve Python interpreter (explicit $PYTHON > repo .venv with numpy > python3).
if [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="${PYTHON}"
elif [[ -x "${REPO_ROOT}/.venv/bin/python" ]] && \
     "${REPO_ROOT}/.venv/bin/python" -c "import numpy, sqlite3" >/dev/null 2>&1; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="python3"
fi

CXX_BIN="${CXX:-g++}"
NODE_BIN="${NODE:-node}"

# Preflight toolchain checks.
command -v "${PYTHON_BIN}" >/dev/null 2>&1 || {
  echo "ERROR: Python interpreter not found (${PYTHON_BIN})." >&2
  exit 1
}
"${PYTHON_BIN}" -c "import numpy, sqlite3" >/dev/null 2>&1 || {
  echo "ERROR: '${PYTHON_BIN}' requires numpy and sqlite3 (try: pip install numpy)." >&2
  exit 1
}
command -v "${CXX_BIN}" >/dev/null 2>&1 || {
  echo "ERROR: C++17 compiler not found (${CXX_BIN})." >&2
  exit 1
}
command -v "${NODE_BIN}" >/dev/null 2>&1 || {
  echo "ERROR: Node.js runtime not found (${NODE_BIN})." >&2
  exit 1
}

TMP_DIR="$(mktemp -d)"
cleanup() {
  rm -rf "${TMP_DIR}"
}
trap cleanup EXIT

echo "=== [1/4] Python + NumPy tests ==="
"${PYTHON_BIN}" "${EXAMPLE_DIR}/tests/test_python_numpy_example.py" -v 2>&1

echo ""
echo "=== [2/4] C++17 example + unit tests ==="
"${CXX_BIN}" -std=c++17 -Wall -Wextra -Werror \
  "${EXAMPLE_DIR}/cpp_example.cpp" -o "${TMP_DIR}/matrix"
"${TMP_DIR}/matrix" >/dev/null
"${CXX_BIN}" -std=c++17 -Wall -Wextra -Werror \
  "${EXAMPLE_DIR}/tests/test_cpp_example.cpp" -o "${TMP_DIR}/test_cpp_example"
"${TMP_DIR}/test_cpp_example"

echo ""
echo "=== [3/4] JavaScript (Node.js) tests ==="
"${NODE_BIN}" --test "${EXAMPLE_DIR}/tests/test_javascript_example.mjs"

echo ""
echo "=== [4/4] Database (SQLite + SQL schema) tests ==="
"${PYTHON_BIN}" "${EXAMPLE_DIR}/tests/test_db_example.py" -v 2>&1

echo ""
echo "ALL MATRIX REPRESENTATION TESTS PASSED."
