"""Read-only, bounded CSIE discovery without imports, probes, credentials or shell."""

from __future__ import annotations

import ast
import json
import os
import re
import stat
import subprocess
import tomllib
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal

from kernel2027 import canonical_json, sha256_bytes, sha256_text, utc_now

from .security import redact_secrets
from .system_intelligence_models import (
    ArchitectureEdge,
    DeclaredDependency,
    DiscoveredRoute,
    InventoryComponent,
    InventoryFile,
    ReportedCapability,
    SystemIdentity,
    SystemSnapshot,
)

MAX_PATHS = 30000
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 32 * MAX_FILE_BYTES
MAX_STRUCTURE_ROWS = 50000
_PRIVATE_DIRS = frozenset(
    {".git", ".venv", "node_modules", ".cache", ".arena", ".ai2027_studio", ".ai2027_work"}
)
_REGISTRY = "docs/evidence/registry.json"
_ROUTE = re.compile(r"/[A-Za-z0-9_{}:./-]{0,240}\Z")
_NAME = re.compile(r"[A-Za-z0-9_.@/-]{1,160}\Z")


def permitted_path(value: str) -> bool:
    """Reject private/unsafe paths before opening or publishing their names."""
    path = PurePosixPath(value)
    if (
        not value
        or not path.parts
        or path.as_posix() != value
        or path.is_absolute()
        or "\\" in value
        or ".." in path.parts
    ):
        return False
    if any(ord(c) < 32 for c in value) or len(value) > 512:
        return False
    for part in path.parts:
        low = part.lower()
        if (
            low in _PRIVATE_DIRS
            or low.startswith(".env")
            or low in {"env.local", "local-pairings.json", ".netrc", ".npmrc", ".pypirc"}
            or any(term in low for term in ("credential", "private-key", "id_rsa", "id_ed25519"))
            or low.endswith((".pem", ".key", ".p12", ".pfx"))
        ):
            return False
    return redact_secrets(value) == value


def read_source(root: Path, relative: str, *, maximum: int = MAX_FILE_BYTES) -> bytes:
    """Read regular bounded files through no-follow directory descriptors on POSIX."""
    if not permitted_path(relative):
        raise ValueError("Path is outside the collector policy.")
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = PurePosixPath(relative).parts
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_fd
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        try:
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
                raise ValueError("Not a bounded regular source file.")
            data = bytearray()
            while len(data) <= maximum:
                chunk = os.read(file_fd, min(65536, maximum + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            after = os.fstat(file_fd)
            if len(data) > maximum or (before.st_size, before.st_mtime_ns) != (
                after.st_size,
                after.st_mtime_ns,
            ):
                raise ValueError("Source exceeded the bound or changed while reading.")
            return bytes(data)
        finally:
            os.close(file_fd)
    finally:
        os.close(descriptor)


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed local read-only Git calls, no shell
        ["git", "-c", "core.fsmonitor=false", "-C", str(root), *arguments],  # noqa: S607
        env={
            "PATH": os.defpath,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0",
        },
        capture_output=True,
        timeout=15,
        check=True,
    )
    if len(result.stdout) > 8 * MAX_FILE_BYTES:
        raise ValueError("Git metadata exceeded the collector bound.")
    return result.stdout.decode("utf-8", errors="strict")


def _component(path: str) -> str:
    parts = PurePosixPath(path).parts
    if len(parts) == 1:
        return "root"
    return "/".join(parts[:2]) if parts[0] == "projects" and len(parts) > 2 else parts[0]


def parse_python(
    data: bytes, path: str
) -> tuple[int, list[ArchitectureEdge], list[DiscoveredRoute]]:
    """Parse AST only: never import discovered code or serialize source/docstrings."""
    tree = ast.parse(data, filename="<csie-source>")
    edges: list[ArchitectureEdge] = []
    routes: list[DiscoveredRoute] = []
    symbols = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else (
                    ["." * node.level + node.module]
                    if node.module
                    else ["." * node.level + alias.name for alias in node.names]
                )
            )
            for name in names:
                if _NAME.fullmatch(name) and redact_secrets(name) == name:
                    edges.append(
                        ArchitectureEdge(
                            source=path, target=name, evidence_path=path, line=node.lineno
                        )
                    )
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            symbols += 1
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in {"get", "post", "put", "patch", "delete", "head"}
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)
                ):
                    route = decorator.args[0].value
                    if _ROUTE.fullmatch(route) and redact_secrets(route) == route:
                        routes.append(
                            DiscoveredRoute(
                                path=route,
                                method=decorator.func.attr.upper(),
                                evidence_path=path,
                                line=decorator.lineno,
                            )
                        )
    return symbols, edges, routes


def parse_manifest(data: bytes, path: str) -> list[DeclaredDependency]:
    """Extract names only from Python/JS manifests; never scripts, URLs or settings."""
    result: list[DeclaredDependency] = []
    ecosystem: Literal["python", "javascript"]
    if path.endswith("pyproject.toml"):
        raw = tomllib.loads(data.decode("utf-8"))
        entries = raw.get("project", {}).get("dependencies", [])
        names = [re.split(r"[<>=!~;\[ @]", item, maxsplit=1)[0] for item in entries]
        ecosystem = "python"
    else:
        raw = json.loads(data)
        names = list(raw.get("dependencies", {})) + list(raw.get("devDependencies", {}))
        ecosystem = "javascript"
    for name in sorted(set(names)):
        if isinstance(name, str) and _NAME.fullmatch(name) and redact_secrets(name) == name:
            result.append(DeclaredDependency(name=name, ecosystem=ecosystem, evidence_path=path))
    return result


def _reported_capabilities(
    root: Path,
) -> tuple[list[ReportedCapability], list[str], str | None, str | None]:
    try:
        data = read_source(root, _REGISTRY)
        raw = json.loads(data)
        records = raw["capabilities"]
        if not isinstance(records, list) or len(records) > 1000:
            raise ValueError("Invalid capability records.")
        result = []
        known: list[str] = []
        for record in records:
            raw_paths = record["source"]["paths"]
            if not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= 128:
                raise ValueError("Invalid registry source paths.")
            source_paths = tuple(raw_paths)
            if not all(isinstance(p, str) and permitted_path(p) for p in source_paths):
                raise ValueError("Unsafe registry paths.")
            known.extend(source_paths)
            verification = record.get("verification", {})
            evidence = verification.get("evidence_artifact_path")
            integrity: Literal["MATCH", "MISMATCH", "UNAVAILABLE", "NOT_CHECKED"] = "NOT_CHECKED"
            if (
                isinstance(evidence, str)
                and evidence.startswith("docs/evidence/reports/")
                and evidence.endswith(".json")
                and permitted_path(evidence)
            ):
                try:
                    actual = sha256_bytes(read_source(root, evidence))
                    integrity = (
                        "MATCH"
                        if actual == verification.get("evidence_artifact_sha256")
                        else "MISMATCH"
                    )
                except (OSError, ValueError):
                    integrity = "UNAVAILABLE"
            else:
                evidence = None
            # Only bounded identifiers/enums/dates are projected, never summaries or commands.
            values = [
                record["id"],
                record["implementation_status"],
                record["proof_level"],
                record["claim_status"],
                verification.get("result", "UNKNOWN"),
                verification.get("verified_at") or "UNKNOWN",
            ]
            if not all(
                isinstance(v, str) and _NAME.fullmatch(v) and redact_secrets(v) == v for v in values
            ):
                raise ValueError("Invalid registry label.")
            result.append(
                ReportedCapability(
                    capability_id=values[0],
                    component_paths=source_paths,
                    reported_implementation=values[1],
                    reported_proof=values[2],
                    reported_claim=values[3],
                    reported_result=values[4],
                    reported_verified_at=values[5],
                    evidence_path=evidence,
                    artifact_integrity=integrity,
                )
            )
        return result, known, None, sha256_bytes(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], [], "registry_unavailable_or_invalid", None


def collect_system_snapshot(root: Path) -> SystemSnapshot:
    """Inventory one operator-selected Git root with explicit static-only coverage."""
    root = root.resolve(strict=True)
    if Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise ValueError("Select the repository root, not a subdirectory.")
    head = _git(root, "rev-parse", "HEAD").strip()
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    before = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    all_paths = sorted(
        set(
            filter(
                None,
                _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(
                    "\0"
                ),
            )
        )
    )
    if len(all_paths) > MAX_PATHS:
        raise ValueError("Path bound exceeded; refusing a silently truncated inventory.")
    capabilities, known, registry_issue, registry_digest = _reported_capabilities(root)
    registered = {_component(p + "/_") for p in known}
    files: list[InventoryFile] = []
    edges: list[ArchitectureEdge] = []
    routes: list[DiscoveredRoute] = []
    dependencies: list[DeclaredDependency] = []
    total_bytes = 0
    excluded = 0
    for path in all_paths:
        if not permitted_path(path):
            excluded += 1
            continue
        component = _component(path)
        analysis: Literal["python_ast", "manifest", "metadata_only", "archive_metadata", "not_read"]
        analysis = "archive_metadata" if path.startswith("projects/") else "metadata_only"
        issue, digest, symbols = None, None, 0
        if analysis != "archive_metadata" and (
            path.endswith(".py") or PurePosixPath(path).name in {"pyproject.toml", "package.json"}
        ):
            try:
                if total_bytes >= MAX_TOTAL_BYTES:
                    raise ValueError("Aggregate byte budget exhausted.")
                data = read_source(
                    root, path, maximum=min(MAX_FILE_BYTES, MAX_TOTAL_BYTES - total_bytes)
                )
                total_bytes += len(data)
                digest = sha256_bytes(data)
                if path.endswith(".py"):
                    symbols, new_edges, new_routes = parse_python(data, path)
                    edges.extend(new_edges)
                    routes.extend(new_routes)
                    analysis = "python_ast"
                else:
                    dependencies.extend(parse_manifest(data, path))
                    analysis = "manifest"
            except FileNotFoundError:
                analysis, issue = "not_read", "source_missing"
            except (OSError, ValueError, SyntaxError, TypeError, AttributeError, RecursionError):
                analysis, issue = "not_read", "unreadable_unsupported_or_budget_exceeded"
        if len(edges) + len(routes) + len(dependencies) > MAX_STRUCTURE_ROWS:
            raise ValueError("Structure row bound exceeded; snapshot refused.")
        files.append(
            InventoryFile(
                path=path,
                component=component,
                analysis=analysis,
                sha256=digest,
                issue=issue,
                symbols=symbols,
            )
        )
    counts = Counter(item.component for item in files)
    components = []
    for name in sorted(counts):
        members = [item for item in files if item.component == name]
        state: Literal["ARCHIVED", "REGISTRY_REFERENCED", "DISCOVERED_UNREGISTERED"] = (
            "ARCHIVED"
            if name.startswith("projects/")
            else "REGISTRY_REFERENCED"
            if name in registered
            else "DISCOVERED_UNREGISTERED"
        )
        components.append(
            InventoryComponent(
                component_id=name,
                path_count=counts[name],
                status=state,
                manifests=tuple(f.path for f in members if f.analysis == "manifest"),
                tests=tuple(
                    f.path for f in members if PurePosixPath(f.path).name.startswith("test_")
                ),
            )
        )
    after = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    head_after = _git(root, "rev-parse", "HEAD").strip()
    unknowns = [
        "runtime_services_not_probed",
        "provider_and_connector_connections_not_probed",
        "permissions_and_tenant_isolation_not_probed",
        "root_causes_not_diagnosed",
        "production_approval_not_checked",
        "registry_freshness_requires_existing_validator",
        "non_python_apis_dynamic_imports_and_mounted_route_prefixes_not_resolved",
        "archive_contents_not_read",
        "snapshot_is_not_a_transactional_filesystem_image",
    ]
    if registry_issue:
        unknowns.append(registry_issue)
    payload = dict(
        observed_at=utc_now(),
        identity=SystemIdentity(
            branch=redact_secrets(branch),
            head_sha=head,
            dirty=bool(before),
            capture_changed=before != after or head != head_after,
        ),
        files=tuple(files),
        components=tuple(components),
        edges=tuple(edges),
        routes=tuple(routes),
        dependencies=tuple(dependencies),
        capabilities=tuple(capabilities),
        registry_source_sha256=registry_digest,
        enumerated_paths=len(all_paths),
        policy_excluded_paths=excluded,
        unknowns=tuple(unknowns),
    )
    snapshot = SystemSnapshot.model_validate({**payload, "content_sha256": ""})
    digest = sha256_text(
        canonical_json(snapshot.model_dump(mode="json", exclude={"content_sha256"}))
    )
    return snapshot.model_copy(update={"content_sha256": digest})
