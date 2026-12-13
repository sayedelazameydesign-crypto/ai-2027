#!/usr/bin/env python3
"""Read-only GitHub metadata inventory; unknown permissions never mean disabled.

Uses existing gh authentication, never reads secrets, workflow bodies, alerts,
logs, payment methods or credentials. Public-repository snapshots only: refuses
publication if the visible owner inventory contains private repositories.
No mutations, workflow dispatches, billing activation or automatic remediation.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

FIELDS = (
    "nameWithOwner,isPrivate,isArchived,isFork,isEmpty,defaultBranchRef,"
    "viewerPermission,pushedAt,url,hasIssuesEnabled,hasProjectsEnabled,"
    "hasWikiEnabled,hasDiscussionsEnabled,licenseInfo"
)
GOVERNANCE = frozenset({
    "CODEOWNERS", "SECURITY.md", "dependabot.yml", "dependabot.yaml",
    "PULL_REQUEST_TEMPLATE.md", "ISSUE_TEMPLATE", "workflows",
})
MANIFESTS = frozenset({
    "pyproject.toml", "requirements.txt", "package.json", "package-lock.json",
    "pnpm-lock.yaml", "yarn.lock", "Cargo.toml", "go.mod", "Gemfile",
    "Dockerfile", "LICENSE", "LICENSE.md", "SECURITY.md", "AGENTS.md",
    "README.md", "catalog.json",
})


def run_gh(args: list[str]) -> dict[str, Any]:
    """Capture JSON or a sanitized failure; never persist raw errors or headers."""
    try:
        proc = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=40, check=False
        )
    except subprocess.TimeoutExpired:
        return {"state": "unknown", "reason": "timeout"}
    if proc.returncode:
        match = re.search(r"HTTP (\d{3})", proc.stderr)
        status = int(match.group(1)) if match else None
        return {"state": "unknown", "http_status": status,
                "reason": "api_denied_or_unavailable"}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"state": "unknown", "reason": "invalid_json"}
    return {"state": "observed", "data": data}


def get(endpoint: str) -> dict[str, Any]:
    """Use fixed read-only API method; endpoint construction stays in this module."""
    return run_gh(["api", "--method", "GET", endpoint])


def names_at(result: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    """Retain allowlisted filenames only, never file/download URLs or bytes."""
    if result["state"] != "observed":
        return result
    data = result["data"]
    if not isinstance(data, list):
        return {"state": "unknown", "reason": "unexpected_directory_shape"}
    return {"state": "observed", "names": sorted(
        row["name"] for row in data
        if isinstance(row, dict) and row.get("name") in allowed
    ), "scope": "single bounded directory listing; nested files not inspected"}


def audit_repo(repo: dict[str, Any]) -> dict[str, Any]:
    """Inspect workflow metadata, rules, branch flag and governance file presence."""
    name = repo["nameWithOwner"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name):
        raise ValueError("Unexpected repository identity")
    prefix = f"repos/{name}"
    record = {"repository": repo}
    # Empty repositories still have settings: do not infer 'no rules' from no files.
    rules = get(f"{prefix}/rulesets?per_page=100&includes_parents=true")
    if rules["state"] == "observed" and isinstance(rules["data"], list):
        data = rules["data"]
        rules = {"state": "observed", "rulesets": [
            {k: row.get(k) for k in ("id", "name", "enforcement", "target")}
            for row in data
        ], "possibly_truncated": len(data) == 100,
            "scope": "list only; conditions/rules/bypass actors not implied"}
    elif rules["state"] == "observed":
        rules = {"state": "unknown", "reason": "unexpected_ruleset_shape"}
    record["rulesets"] = rules
    workflows = get(f"{prefix}/actions/workflows?per_page=100")
    if workflows["state"] == "observed" and isinstance(workflows["data"], dict):
        data = workflows["data"]
        workflows = {"state": "observed", "total_count": data.get("total_count"),
                     "workflows": [{k: row.get(k) for k in ("id", "name", "path", "state")}
                                   for row in data.get("workflows", [])],
                     "possibly_truncated": data.get("total_count", 0) > 100,
                     "scope": "metadata, not recent success or safe runner/cost proof"}
    elif workflows["state"] == "observed":
        workflows = {"state": "unknown", "reason": "unexpected_workflows_shape"}
    record["workflows"] = workflows
    branch = (repo.get("defaultBranchRef") or {}).get("name")
    if repo["isEmpty"] or not branch:
        record["default_branch"] = {"state": "not_applicable", "reason": "empty_no_ref"}
        record["github_files"] = {"state": "not_applicable", "reason": "empty_no_ref"}
        record["root_manifests"] = {"state": "not_applicable", "reason": "empty_no_ref"}
        return record
    result = get(f"{prefix}/branches/{quote(branch, safe='')}")
    if result["state"] == "observed":
        data = result["data"]
        result = {"state": "observed", "name": data.get("name"),
                  "protected": data.get("protected"),
                  "head_sha": data.get("commit", {}).get("sha"),
                  "scope": "provider flag only; effective review/check/bypass policy unknown"}
    record["default_branch"] = result
    ref = quote(branch, safe="")
    record["github_files"] = names_at(
        get(f"{prefix}/contents/.github?ref={ref}"), GOVERNANCE
    )
    record["root_manifests"] = names_at(
        get(f"{prefix}/contents?ref={ref}"), MANIFESTS
    )
    return record


def summarize(records: list[dict[str, Any]]) -> dict[str, int]:
    """Count observations only, keeping failed probes separate from negative results."""
    return {
        "visible_owned_repositories": len(records),
        "public": sum(not r["repository"]["isPrivate"] for r in records),
        "private": sum(r["repository"]["isPrivate"] for r in records),
        "empty": sum(r["repository"]["isEmpty"] for r in records),
        "archived": sum(r["repository"]["isArchived"] for r in records),
        "viewer_admin": sum(r["repository"]["viewerPermission"] == "ADMIN" for r in records),
        "license_detected": sum(r["repository"].get("licenseInfo") is not None for r in records),
        "workflow_metadata_observed": sum(r["workflows"]["state"] == "observed" for r in records),
        "repositories_with_workflows": sum(
            r["workflows"].get("total_count", 0) > 0 for r in records
        ),
        "workflow_lists_truncated": sum(r["workflows"].get("possibly_truncated", False)
                                        for r in records),
        "ruleset_lists_observed": sum(r["rulesets"]["state"] == "observed" for r in records),
        "repositories_with_active_ruleset": sum(any(
            x.get("enforcement") == "active" for x in r["rulesets"].get("rulesets", [])
        ) for r in records),
        "protected_default_branch_true": sum(r["default_branch"].get("protected") is True
                                             for r in records),
        "protected_default_branch_false": sum(r["default_branch"].get("protected") is False
                                              for r in records),
        "default_branch_unknown": sum(r["default_branch"]["state"] == "unknown" for r in records),
        "dependabot_config_observed": sum(any(
            n in {"dependabot.yml", "dependabot.yaml"}
            for n in r["github_files"].get("names", [])
        ) for r in records),
    }


def collect(owner: str) -> dict[str, Any]:
    """Collect a bounded visible-owner inventory; refuse incomplete listing or secrets."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner):
        raise ValueError("Invalid owner")
    inventory = run_gh(["repo", "list", owner, "--limit", "1000", "--json", FIELDS])
    if inventory["state"] != "observed" or not isinstance(inventory["data"], list):
        raise RuntimeError("Repository listing unavailable; no audit published")
    repos = inventory["data"]
    if len(repos) >= 1000:
        raise RuntimeError("Inventory bound reached; no completeness claim allowed")
    if any(r["isPrivate"] for r in repos):
        raise RuntimeError("Private inventory visible; refusing to write it into a public checkout")
    if any(r["nameWithOwner"].split("/")[0].lower() != owner.lower() for r in repos):
        raise RuntimeError("Unexpected repository owner")
    account = get("user")
    if account["state"] == "observed":
        data = account["data"]
        account = {"state": "observed", "login": data.get("login"), "type": data.get("type"),
                   "plan_name": (data.get("plan") or {}).get("name"),
                   "two_factor_authentication": data.get("two_factor_authentication"),
                   "scope": "null means unavailable, not Free or 2FA disabled"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(audit_repo, sorted(repos, key=lambda r: r["nameWithOwner"].lower())))
    return {
        "schema_version": "1.0", "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        "owner": owner, "account": account, "summary": summarize(records),
        "scope": "All owner repositories visible to this credential, not proof of account-wide private visibility. Metadata only, bounded endpoints; no mutations or workflow runs.",
        "not_inspected": ["Payment methods, billing/usage/budgets, recovery codes, passkeys",
                          "Token/App grants, collaborators, security alert contents, secret values",
                          "Nested dependency trees, live apps, production persistence or runtime health"],
        "repositories": records,
    }


def main() -> None:
    """Write a new explicit snapshot; never overwrite historical evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output exists; choose a new snapshot path")
    report = collect(args.owner)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
