"""Pre-execution AST safety gate & untrusted dependency classifier.

Enforces the ``stdlib_first_gated_pip`` policy before any synthesized Python
capability ever reaches a subprocess:
  1. Syntax errors are caught via ``ast.parse`` with exact line/column context.
  2. Dangerous imports, dynamic code execution (``eval``/``exec``/``__import__``),
     shell escapes, destructive filesystem calls, and dunder introspection are
     rejected fail-closed.
  3. Non-stdlib third-party imports are flagged as ``external_dependencies``
     requiring an explicit Level 4 (``PRIVILEGED_OPS``) human grant rather than
     ever triggering automatic ``pip install``.
  4. Any ``pip install`` strings scraped from untrusted external documentation
     are converted into inert ``GatedPipSuggestion`` records after strict
     PEP-508 package-name validation.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import re
import sys
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import sha256_text

from .contracts import PermissionLevel

SAFE_STDLIB_ROOTS: frozenset[str] = frozenset(
    {
        "__future__",
        "abc",
        "argparse",
        "array",
        "base64",
        "bisect",
        "calendar",
        "collections",
        "contextlib",
        "copy",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "difflib",
        "enum",
        "fractions",
        "functools",
        "gzip",
        "hashlib",
        "heapq",
        "hmac",
        "html",
        "io",
        "itertools",
        "json",
        "math",
        "numbers",
        "operator",
        "os",
        "pathlib",
        "pprint",
        "queue",
        "random",
        "re",
        "secrets",
        "sqlite3",
        "statistics",
        "string",
        "struct",
        "tarfile",
        "textwrap",
        "time",
        "tomllib",
        "typing",
        "unicodedata",
        "urllib",
        "uuid",
        "xml",
        "zipfile",
        "zlib",
    }
)

BANNED_STDLIB_ROOTS: frozenset[str] = frozenset(
    {
        "atexit",
        "builtins",
        "code",
        "codeop",
        "compileall",
        "concurrent",
        "ctypes",
        "fcntl",
        "ftplib",
        "gc",
        "http",
        "imaplib",
        "importlib",
        "inspect",
        "marshal",
        "multiprocessing",
        "pickle",
        "poplib",
        "pty",
        "py_compile",
        "resource",
        "runpy",
        "shelve",
        "shutil",
        "signal",
        "smtplib",
        "socket",
        "ssl",
        "subprocess",
        "sys",
        "telnetlib",
        "tempfile",
        "termios",
        "tty",
        "webbrowser",
    }
)

BANNED_BUILTINS: frozenset[str] = frozenset(
    {
        "__builtins__",
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "globals",
        "hasattr",
        "input",
        "locals",
        "memoryview",
        "setattr",
        "vars",
    }
)

SAFE_OS_ATTRS: frozenset[str] = frozenset(
    {
        "cpu_count",
        "environ",
        "fspath",
        "getcwd",
        "linesep",
        "listdir",
        "name",
        "path",
        "scandir",
        "sep",
    }
)

BANNED_ATTR_NAMES: frozenset[str] = frozenset(
    {
        "__bases__",
        "__builtins__",
        "__class__",
        "__closure__",
        "__code__",
        "__delattr__",
        "__dict__",
        "__getattr__",
        "__getattribute__",
        "__globals__",
        "__import__",
        "__loader__",
        "__mro__",
        "__reduce__",
        "__reduce_ex__",
        "__setattr__",
        "__spec__",
        "__subclasses__",
        "ag_frame",
        "chmod",
        "chown",
        "chroot",
        "cr_frame",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "f_back",
        "f_builtins",
        "f_globals",
        "f_locals",
        "fork",
        "forkpty",
        "gi_frame",
        "kill",
        "lchmod",
        "link",
        "popen",
        "putenv",
        "remove",
        "removedirs",
        "rename",
        "renames",
        "replace",
        "rmdir",
        "rmtree",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "symlink",
        "system",
        "tb_frame",
        "truncate",
        "unlink",
        "unsetenv",
    }
)

_PEP508_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$")
_PIP_LINE_RE = re.compile(
    r"(?:python3?\s+-m\s+)?pip3?\s+install\s+([^\r\n`\"']+)",
    re.IGNORECASE,
)
_SHELL_INJECTION_CHARS = frozenset({";", "&", "|", "`", "$", "(", ")", "\\"})
_CODE_FENCE_RE = re.compile(r"^\s*```(?:python|py)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)


def strip_markdown_code_fences(raw_text: str) -> str:
    """Extract clean Python code if a provider wrapped its response in triple backticks."""
    stripped = raw_text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip() + "\n"
    return stripped + ("\n" if stripped else "")


@dataclass(frozen=True)
class GatedPipSuggestion:
    """Inert record of an external package mentioned in untrusted documentation.

    Never auto-executed: promoting or installing requires an explicit single-use
    human ``PrivilegedGrant`` at ``PermissionLevel.PRIVILEGED_OPS``.
    """

    package_name: str
    raw_command: str
    untrusted_source: bool = True
    required_level: PermissionLevel = PermissionLevel.PRIVILEGED_OPS
    auto_execute: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_name": self.package_name,
            "raw_command": self.raw_command,
            "untrusted_source": self.untrusted_source,
            "required_level": int(self.required_level),
            "auto_execute": self.auto_execute,
        }


@dataclass(frozen=True)
class AstInspectionReport:
    """Deterministic static analysis verdict for synthesized Python code."""

    ok: bool
    code_sha256: str
    stdlib_only: bool
    violations: tuple[str, ...]
    external_dependencies: tuple[str, ...]
    imported_modules: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code_sha256": self.code_sha256,
            "stdlib_only": self.stdlib_only,
            "violations": list(self.violations),
            "external_dependencies": list(self.external_dependencies),
            "imported_modules": list(self.imported_modules),
        }


def extract_gated_pip_suggestions(doc_text: str) -> tuple[GatedPipSuggestion, ...]:
    """Parse ``pip install`` mentions into sanitized, non-executable suggestions.

    Any shell metacharacters, custom index URLs, git+/http URLs, or malformed
    package tokens found in untrusted READMEs are dropped fail-closed.
    """
    suggestions: list[GatedPipSuggestion] = []
    seen: set[str] = set()
    for match in _PIP_LINE_RE.finditer(doc_text):
        raw_args = match.group(1).strip()
        if not raw_args or any(ch in raw_args for ch in _SHELL_INJECTION_CHARS):
            continue
        tokens = raw_args.split()
        if any(
            tok.startswith("-")
            or "/" in tok
            or tok in {"<", ">", ">>", "<<"}
            or tok.startswith("git+")
            for tok in tokens
        ):
            continue
        for tok in tokens:
            base_pkg = re.split(r"[<>=!~\[]", tok, maxsplit=1)[0].strip()
            if not _PEP508_NAME_RE.match(base_pkg):
                continue
            normalized = base_pkg.lower()
            if normalized in seen:
                continue
            seen.add(normalized)
            suggestions.append(
                GatedPipSuggestion(
                    package_name=base_pkg,
                    raw_command=f"python3 -m pip install {base_pkg}",
                )
            )
    return tuple(suggestions)


class AstSafetyGate:
    """Inspects Python AST before sandbox execution under ``stdlib_first_gated_pip``."""

    def __init__(self, *, allow_external_packages: frozenset[str] = frozenset()) -> None:
        self._allow_external = frozenset(pkg.lower() for pkg in allow_external_packages)
        self._stdlib_names: frozenset[str] = frozenset(getattr(sys, "stdlib_module_names", ()))

    def inspect(self, code: str) -> AstInspectionReport:
        digest = sha256_text(code)
        if not code.strip():
            return AstInspectionReport(
                ok=False,
                code_sha256=digest,
                stdlib_only=True,
                violations=("Synthesized code is empty",),
                external_dependencies=(),
                imported_modules=(),
            )
        try:
            tree = ast.parse(code, filename="<synthesized_capability>")
        except SyntaxError as exc:
            msg = f"SyntaxError at line {exc.lineno}, col {exc.offset}: {exc.msg}"
            return AstInspectionReport(
                ok=False,
                code_sha256=digest,
                stdlib_only=True,
                violations=(msg,),
                external_dependencies=(),
                imported_modules=(),
            )

        violations: list[str] = []
        external_deps: list[str] = []
        imported: list[str] = []
        os_aliases: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self._check_module_name(
                        alias.name,
                        lineno=node.lineno,
                        violations=violations,
                        external_deps=external_deps,
                        imported=imported,
                    )
                    if alias.name == "os":
                        os_aliases.add(alias.asname or "os")

            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    violations.append(f"Line {node.lineno}: relative imports are forbidden in standalone capabilities")
                    continue
                mod_name = node.module or ""
                self._check_module_name(
                    mod_name,
                    lineno=node.lineno,
                    violations=violations,
                    external_deps=external_deps,
                    imported=imported,
                )
                if mod_name == "urllib":
                    for alias in node.names:
                        if alias.name != "parse":
                            violations.append(
                                f"Line {node.lineno}: 'from urllib import {alias.name}' is forbidden; only urllib.parse is allowed"
                            )
                if mod_name == "os":
                    for alias in node.names:
                        if alias.name not in SAFE_OS_ATTRS:
                            violations.append(
                                f"Line {node.lineno}: 'from os import {alias.name}' is forbidden in sandbox"
                            )

        direct_os_attr_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id in os_aliases:
                    direct_os_attr_nodes.add(id(node.value))

        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if node.id in BANNED_BUILTINS:
                    violations.append(f"Line {node.lineno}: identifier '{node.id}' is forbidden")
                elif node.id in os_aliases and id(node) not in direct_os_attr_nodes:
                    violations.append(
                        f"Line {node.lineno}: aliasing or passing module '{node.id}' as a value is forbidden"
                    )

            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in {"open", "Path"} and node.args:
                    first_arg = node.args[0]
                    if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                        lit = first_arg.value.strip()
                        norm_lit = lit.replace("\\", "/")
                        if (
                            norm_lit.startswith(("/", "~"))
                            or ":" in norm_lit
                            or ".." in norm_lit.split("/")
                        ):
                            violations.append(
                                f"Line {node.lineno}: literal path {lit!r} escapes confined sandbox workspace"
                            )

            elif isinstance(node, ast.Attribute):
                attr = node.attr
                if attr in BANNED_ATTR_NAMES:
                    violations.append(f"Line {node.lineno}: attribute access '.{attr}' is forbidden")
                elif isinstance(node.value, ast.Name) and node.value.id in os_aliases:
                    if attr not in SAFE_OS_ATTRS:
                        violations.append(
                            f"Line {node.lineno}: 'os.{attr}' is forbidden; allowed os attributes: {sorted(SAFE_OS_ATTRS)}"
                        )

        unique_ext = tuple(sorted(set(external_deps)))
        for pkg in unique_ext:
            if pkg.lower() not in self._allow_external:
                violations.append(
                    f"External package '{pkg}' blocked by stdlib_first_gated_pip policy "
                    f"(rewrite with Python stdlib or request Level-4 PRIVILEGED_OPS approval)"
                )

        unique_violations = tuple(dict.fromkeys(violations))
        unique_imports = tuple(sorted(set(imported)))
        return AstInspectionReport(
            ok=len(unique_violations) == 0,
            code_sha256=digest,
            stdlib_only=len(unique_ext) == 0,
            violations=unique_violations,
            external_dependencies=unique_ext,
            imported_modules=unique_imports,
        )

    def _check_module_name(
        self,
        full_name: str,
        *,
        lineno: int,
        violations: list[str],
        external_deps: list[str],
        imported: list[str],
    ) -> None:
        if not full_name:
            violations.append(f"Line {lineno}: empty module import is forbidden")
            return
        imported.append(full_name)
        parts = full_name.split(".")
        root = parts[0]

        if root == "urllib" and len(parts) > 1 and parts[1] != "parse":
            violations.append(
                f"Line {lineno}: '{full_name}' is forbidden in sandbox; only 'urllib.parse' is permitted"
            )
            return

        if root == "xml" and len(parts) > 1 and parts[1] in {"sax", "dom"}:
            violations.append(f"Line {lineno}: '{full_name}' is forbidden due to XXE surface")
            return

        if root in BANNED_STDLIB_ROOTS:
            violations.append(f"Line {lineno}: module '{full_name}' is forbidden in sandbox")
            return

        if root in SAFE_STDLIB_ROOTS:
            return

        if root in self._stdlib_names:
            violations.append(f"Line {lineno}: stdlib module '{full_name}' is outside the sandbox allowlist")
            return

        external_deps.append(root)
