#!/usr/bin/env python3
"""Validate AI-2027 Project Memory & Evidence Registry without running untrusted commands.

Stdlib + repo-local ``kernel2027`` only (compatible with Python 3.10+).
Security invariant: this validator NEVER executes shell commands or strings from JSON.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "kernel-2027") not in sys.path:
    sys.path.insert(0, str(ROOT / "kernel-2027"))

from kernel2027 import sha256_file  # noqa: E402

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
CAP_ID_RE = re.compile(r"^CAP-[A-Z0-9-]+-[0-9]{3}$")
RUN_ID_RE = re.compile(r"^[0-9]{6,20}$")
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

IMPLEMENTATION_STATUSES = frozenset(
    {"IMPLEMENTED", "PARTIAL", "SIMULATED_BACKEND", "DECLARED_ONLY", "ARCHIVED_MIRROR"}
)
PROOF_LEVELS = frozenset({"NONE", "STATIC", "UNIT", "INTEGRATION", "RUNTIME", "PRODUCTION"})
CLAIM_STATUSES = frozenset({"PROVEN", "DECLARED", "SIMULATED", "FAILED", "STALE"})
TEST_RESULTS = frozenset({"passed", "failed", "skipped", "not_run"})
FRESHNESS_MODES = frozenset(
    {"CODE_COUPLED", "RUNTIME_COUPLED", "LIVE_STATE_COUPLED", "STATIC_ARCHIVE"}
)
FORBIDDEN_EXEC_KEYS = frozenset({"command", "shell", "script", "exec", "argv", "bash"})

# Tri-state git diagnostics (P2): a missing object in a shallow clone is NOT
# proof of absence — the history is truncated, so the commit may simply not
# have been fetched. Only a full clone can honestly report ABSENT.
COMMIT_PRESENT = "PRESENT"
COMMIT_ABSENT = "ABSENT"
COMMIT_UNKNOWN = "UNKNOWN"

# Tri-state mainline reachability (P1): can we honestly say the verified
# commit reached the mainline branch?
REACHABLE = "REACHABLE"
UNREACHABLE = "UNREACHABLE"
REACH_UNKNOWN = "UNKNOWN"

TRUSTED_CHECK_IDS = frozenset(
    {
        "CHK-KERNEL-2027",
        "CHK-AGI-SYSTEM-CORE",
        "CHK-PY27-PROTOCOL-CI",
        "CHK-PY27-AUDITOR",
        "CHK-PY27-STUDIO-RUNTIME",
        "CHK-PY27-PCA",
        "CHK-PY27-CAUSAL-MEMORY",
        "CHK-PY27-RESEARCH-RADAR",
        "CHK-PY27-EXP-RUNNER",
        "CHK-PY27-SECURITY-SUITE",
        "CHK-PY27-RAG-LEXICAL",
        "CHK-PY27-OLLAMA-OFFLINE",
        "CHK-PY27-ACADEMY-MCP",
        "CHK-MEMORY-L1",
        "CHK-FLEET-2027",
        "CHK-CELIA-RUNTIME",
        "CHK-AGENT-SUBSTRATE-UNIT",
        "CHK-AGENT-SUBSTRATE-LIVE-K8S",
        "CHK-CONNECTORS-HUB-GATE",
        "CHK-CONNECTORS-HUB-MOCKS",
        "CHK-HUD-LIVE-AGENT",
        "CHK-WORKSPACE-UI-GATEWAY",
        "CHK-APPROVAL-WORKER-CRYPTO",
        "CHK-SUPABASE-EDGE-DENO",
        "CHK-APPROVAL-BOT-UNIT",
        "CHK-APPROVAL-BOT-SCHEDULED",
        "CHK-PAGES-BUILD",
        "CHK-PAGES-PUBLIC-HTTP",
        "CHK-SEC-INTEL-2027",
        "CHK-ARCHIVE-48-AUDIT",
    }
)

REQUIRED_MEMORY_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    ".github/copilot-instructions.md",
    ".github/instructions/evidence-and-governance.instructions.md",
    "docs/PROJECT_MEMORY.md",
    "docs/PROJECT_STATUS.md",
    "docs/ARCHITECTURE.md",
    "docs/ROADMAP.md",
    "docs/adr/README.md",
    "docs/adr/0007-capability-taxonomy.md",
    "docs/adr/0007-rdp-operator-access.md",
    "docs/adr/0009-proof-carrying-autonomy.md",
    "docs/evidence/README.md",
    "docs/evidence/registry.json",
    "docs/evidence/verification-history.md",
)

MAX_AGE_CEILINGS = {
    "LIVE_STATE_COUPLED": 7,
    "RUNTIME_COUPLED": 14,
    "CODE_COUPLED": 90,
    "STATIC_ARCHIVE": 180,
}


def _safe_rel_path(repo_root: Path, rel: str) -> Path | None:
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "-")):
        return None
    candidate = (repo_root / rel).resolve()
    root_resolved = repo_root.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        return None
    return candidate


def _scan_forbidden_keys(node: Any, trail: str, errors: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in FORBIDDEN_EXEC_KEYS:
                errors.append(f"{trail}.{k}: executable command keys are forbidden in registry JSON")
            _scan_forbidden_keys(v, f"{trail}.{k}", errors)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _scan_forbidden_keys(item, f"{trail}[{idx}]", errors)


def _git_is_shallow_repo(repo_root: Path) -> bool:
    proc = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _git_commit_presence(repo_root: Path, sha: str) -> str:
    """Tri-state commit presence: PRESENT, ABSENT, or UNKNOWN (history unavailable).

    A missing object in a shallow clone is NOT proof of absence: the history is
    truncated, so the commit may simply not have been fetched. Only a full clone
    can honestly report ABSENT; shallow clones report UNKNOWN instead.
    """
    if not SHA40_RE.match(sha):
        return COMMIT_UNKNOWN
    proc = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode == 0:
        return COMMIT_PRESENT
    if _git_is_shallow_repo(repo_root):
        return COMMIT_UNKNOWN
    return COMMIT_ABSENT


def _git_is_reachable_from_main(
    repo_root: Path, sha: str, main_refs: tuple[str, ...] = ("origin/main", "main")
) -> str:
    """Tri-state ancestry check: is `sha` an ancestor of the mainline branch?

    Returns REACHABLE, UNREACHABLE, or UNKNOWN when the answer cannot be
    determined honestly (unknown object, missing mainline ref, or a shallow
    clone whose truncated history lacks the commit).
    """
    if not SHA40_RE.match(sha):
        return REACH_UNKNOWN
    main_ref: str | None = None
    for candidate in main_refs:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", candidate],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            main_ref = candidate
            break
    if main_ref is None:
        return REACH_UNKNOWN
    proc = subprocess.run(
        ["git", "merge-base", "--is-ancestor", sha, main_ref],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode == 0:
        return REACHABLE
    if proc.returncode == 1:
        return UNREACHABLE
    return REACH_UNKNOWN


def _git_has_code_drift(
    repo_root: Path, anchor_sha: str, target_ref: str, watched_paths: list[str]
) -> bool:
    if not SHA40_RE.match(anchor_sha):
        return True
    if target_ref != "HEAD" and not SHA40_RE.match(target_ref):
        return True
    safe_paths: list[str] = []
    for rel in watched_paths:
        if _safe_rel_path(repo_root, rel) is None:
            return True
        safe_paths.append(rel)
    if not safe_paths:
        return False
    proc = subprocess.run(
        ["git", "diff", "--quiet", anchor_sha, target_ref, "--", *safe_paths],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return True
    if target_ref == "HEAD":
        wt_proc = subprocess.run(
            ["git", "status", "--porcelain", "--", *safe_paths],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if wt_proc.returncode != 0 or bool(wt_proc.stdout.strip()):
            return True
    return False


def evaluate_freshness(
    cap: dict[str, Any],
    *,
    repo_root: Path,
    as_of: dt.date,
    check_git: bool,
    target_ref: str,
) -> tuple[str, str]:
    """Return ('FRESH' | 'STALE', reason) using proof-type + code-drift rules."""
    ver = cap["verification"]
    pol = cap["freshness_policy"]
    max_age = int(pol["max_age_days"])
    verified_date = dt.date.fromisoformat(ver["verified_at"])
    age_days = (as_of - verified_date).days
    if age_days < 0:
        return ("STALE", f"future_verified_at({ver['verified_at']})")
    if age_days > max_age:
        return ("STALE", f"age_exceeded({age_days}d>{max_age}d)")

    if check_git and pol.get("requires_zero_code_drift", True):
        anchor = ver.get("run_head_sha") or ver.get("verified_commit_sha")
        if isinstance(anchor, str) and SHA40_RE.match(anchor):
            watched = list(cap["source"].get("watched_paths", []))
            if _git_has_code_drift(repo_root, anchor, target_ref, watched):
                return ("STALE", f"code_drift_since_{anchor[:7]}")
    return ("FRESH", "within_policy_and_zero_drift")


def _load_evidence_artifact_runs(
    art_file: Path, art_rel: str
) -> tuple[str, dict[str, tuple[str, str]], list[str]]:
    actual_digest = sha256_file(art_file)
    art_errors: list[str] = []
    try:
        parsed_art = json.loads(art_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return actual_digest, {}, [f"evidence artifact {art_rel!r} invalid JSON: {exc}"]
    if not isinstance(parsed_art, dict):
        return actual_digest, {}, [f"evidence artifact {art_rel!r} root must be a JSON object"]

    _scan_forbidden_keys(parsed_art, f"artifact({art_rel})", art_errors)
    # Ref-scoped runs (preferred): each entry names the git ref it ran on.
    # 'github_actions_runs_on_main' remains accepted for legacy artifacts whose
    # runs verifiably targeted main.
    legacy_runs = parsed_art.get("github_actions_runs_on_main")
    raw_runs = parsed_art.get("github_actions_runs_on_refs")
    if isinstance(raw_runs, list):
        runs_key = "github_actions_runs_on_refs"
    elif isinstance(legacy_runs, list):
        raw_runs = legacy_runs
        runs_key = "github_actions_runs_on_main"
    else:
        art_errors.append(
            f"evidence artifact {art_rel!r} must contain list 'github_actions_runs_on_refs' "
            "(or legacy 'github_actions_runs_on_main')"
        )
        return actual_digest, {}, art_errors

    # Each run entry carries WHERE it ran as well: (head_sha, conclusion,
    # head_ref, event). The ref/event pair is what the P1 mainline-reachability
    # policy needs to detect PROVEN claims built outside the mainline.
    run_map: dict[str, tuple[str, str, str, str]] = {}
    for r_idx, r in enumerate(raw_runs):
        if not isinstance(r, dict):
            art_errors.append(
                f"evidence artifact {art_rel!r} {runs_key}[{r_idx}] must be an object"
            )
            continue
        rid = str(r.get("run_id", ""))
        rsha = str(r.get("head_sha", ""))
        rconc = r.get("conclusion")
        entry_ok = (
            RUN_ID_RE.match(rid)
            and SHA40_RE.match(rsha)
            and isinstance(rconc, str)
            and bool(rconc.strip())
        )
        if runs_key == "github_actions_runs_on_refs":
            # Ref-scoped entries must honestly name where the run happened.
            head_ref = r.get("head_ref")
            event = r.get("event", "manual_or_other")
            entry_ok = (
                entry_ok
                and isinstance(head_ref, str)
                and bool(head_ref.strip())
                and isinstance(event, str)
                and bool(event.strip())
            )
        if not entry_ok:
            art_errors.append(
                f"evidence artifact {art_rel!r} {runs_key}[{r_idx}] missing valid "
                "run_id/head_sha/conclusion"
                + (" (plus head_ref/event)" if runs_key == "github_actions_runs_on_refs" else "")
            )
            continue
        if rid in run_map:
            art_errors.append(
                f"evidence artifact {art_rel!r} contains duplicate run_id {rid}"
            )
            continue
        if runs_key == "github_actions_runs_on_refs":
            run_map[rid] = (rsha, rconc, str(r.get("head_ref")), str(event))
        else:
            # Legacy key: documented semantics are runs that verifiably targeted
            # main, so the ref/event are implied rather than recorded per entry.
            run_map[rid] = (rsha, rconc, "main", "push")
    return actual_digest, run_map, art_errors


def _extract_roadmap_priorities(repo_root: Path) -> list[dict[str, Any]]:
    roadmap_path = repo_root / "docs" / "ROADMAP.md"
    if not roadmap_path.is_file():
        return []
    priorities: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw_line in roadmap_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("### Priority "):
            current = {"title": line.removeprefix("### ").strip(), "items": []}
            priorities.append(current)
        elif line.startswith("### ") or line.startswith("## "):
            current = None
        elif current is not None and re.match(r"^[0-9]+\.\s+", line):
            cleaned = re.sub(r"^[0-9]+\.\s+", "", line)
            current["items"].append(cleaned)
    return priorities


def validate_repository(
    repo_root: Path = ROOT,
    *,
    as_of: dt.date | None = None,
    check_git: bool = True,
    require_full_git: bool = False,
    target_ref: str = "HEAD",
) -> dict[str, Any]:
    """Validate required memory files, ADR rules, and capability evidence registry."""
    errors: list[str] = []
    warnings: list[str] = []
    # Honest git diagnostics (P2/P1): recorded for every checked SHA even when
    # the corresponding policy is gated off, so shallow clones report UNKNOWN
    # instead of pretending the history was inspected.
    presence_summary: dict[str, Any] = {}
    ref_date = as_of or dt.datetime.now(dt.timezone.utc).date()
    shallow_git = check_git and _git_is_shallow_repo(repo_root)
    if require_full_git and shallow_git:
        errors.append("shallow_git_clone_refused: full git history (fetch-depth: 0) is required")
    effective_check_git = check_git and not shallow_git

    for rel in REQUIRED_MEMORY_FILES:
        resolved = _safe_rel_path(repo_root, rel)
        if resolved is None or not resolved.is_file():
            errors.append(f"missing_required_file: {rel}")

    agents_path = repo_root / "AGENTS.md"
    if agents_path.is_file():
        agents_txt = agents_path.read_text(encoding="utf-8")
        for required_ref in (
            "docs/PROJECT_MEMORY.md",
            "docs/PROJECT_STATUS.md",
            "docs/ARCHITECTURE.md",
            "docs/ROADMAP.md",
            "docs/evidence/registry.json",
        ):
            if required_ref not in agents_txt:
                errors.append(f"AGENTS.md missing mandatory onboarding link: {required_ref}")

    adr_readme = repo_root / "docs" / "adr" / "README.md"
    if adr_readme.is_file():
        adr_txt = adr_readme.read_text(encoding="utf-8")
        for token in (
            "0007-capability-taxonomy.md",
            "0007-rdp-operator-access.md",
            "0010",
        ):
            if token not in adr_txt:
                errors.append(f"docs/adr/README.md missing required ADR governance token: {token}")

    reg_path = repo_root / "docs" / "evidence" / "registry.json"
    if not reg_path.is_file():
        return {"ok": False, "errors": errors, "warnings": warnings, "capability_count": 0}

    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        errors.append(f"registry_invalid_json: {exc}")
        return {"ok": False, "errors": errors, "warnings": warnings, "capability_count": 0}

    _scan_forbidden_keys(reg, "registry", errors)

    if reg.get("schema_version") != "2.0":
        errors.append(f"expected schema_version '2.0', got {reg.get('schema_version')!r}")
    repo_slug = reg.get("repository", "")
    baseline_sha = reg.get("baseline_commit_sha", "")
    if not SHA40_RE.match(str(baseline_sha)):
        errors.append("baseline_commit_sha must be a 40-char lowercase hex SHA")
    else:
        baseline_presence = _git_commit_presence(repo_root, baseline_sha)
        presence_summary["baseline_commit_sha"] = baseline_presence
        if effective_check_git and baseline_presence != COMMIT_PRESENT:
            errors.append(f"baseline_commit_sha not found in git history: {baseline_sha}")

    caps = reg.get("capabilities")
    if not isinstance(caps, list) or len(caps) < 20:
        errors.append("capabilities must be a capability-level list with at least 20 entries")
        return {"ok": False, "errors": errors, "warnings": warnings, "capability_count": 0}

    seen_ids: set[str] = set()
    artifact_cache: dict[str, tuple[str, dict[str, tuple[str, str, str, str]]]] = {}
    subsystem_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {k: 0 for k in CLAIM_STATUSES}

    for idx, cap in enumerate(caps):
        prefix = f"capabilities[{idx}]({cap.get('id', '?')})"
        cap_id = str(cap.get("id", ""))
        if not CAP_ID_RE.match(cap_id):
            errors.append(f"{prefix}: invalid capability id {cap_id!r}")
        if cap_id in seen_ids:
            errors.append(f"{prefix}: duplicate capability id {cap_id!r}")
        seen_ids.add(cap_id)

        sub = str(cap.get("subsystem", ""))
        subsystem_counts[sub] = subsystem_counts.get(sub, 0) + 1

        impl = cap.get("implementation_status")
        proof = cap.get("proof_level")
        claim = cap.get("claim_status")
        if impl not in IMPLEMENTATION_STATUSES:
            errors.append(f"{prefix}: invalid implementation_status {impl!r}")
        if proof not in PROOF_LEVELS:
            errors.append(f"{prefix}: invalid proof_level {proof!r}")
        if claim not in CLAIM_STATUSES:
            errors.append(f"{prefix}: invalid claim_status {claim!r}")
        else:
            status_counts[claim] += 1

        src = cap.get("source")
        if not isinstance(src, dict):
            errors.append(f"{prefix}: missing source object")
            continue
        for path_list_key in ("paths", "watched_paths"):
            plist = src.get(path_list_key)
            if not isinstance(plist, list) or not plist:
                errors.append(f"{prefix}: source.{path_list_key} must be a non-empty list")
                continue
            for rel in plist:
                resolved = _safe_rel_path(repo_root, rel)
                if resolved is None or not resolved.exists():
                    errors.append(f"{prefix}: source path does not exist: {rel!r}")

        ver = cap.get("verification")
        env = cap.get("test_environment")
        pol = cap.get("freshness_policy")
        lims = cap.get("limitations")
        if not isinstance(ver, dict) or not isinstance(env, dict) or not isinstance(pol, dict):
            errors.append(f"{prefix}: verification, test_environment, and freshness_policy required")
            continue
        if not isinstance(lims, list) or not lims:
            errors.append(f"{prefix}: limitations must be a non-empty list of honest bounds")

        chk_id = ver.get("verification_check_id")
        if chk_id not in TRUSTED_CHECK_IDS:
            errors.append(f"{prefix}: untrusted verification_check_id {chk_id!r}")

        v_sha = str(ver.get("verified_commit_sha", ""))
        if not SHA40_RE.match(v_sha):
            errors.append(f"{prefix}: verified_commit_sha must be 40-hex")
        else:
            v_presence = _git_commit_presence(repo_root, v_sha)
            presence_summary.setdefault("verified_commit_shas", {})[cap_id] = v_presence
            if effective_check_git and v_presence != COMMIT_PRESENT:
                errors.append(f"{prefix}: verified_commit_sha missing in git: {v_sha}")

        res = ver.get("result")
        if res not in TEST_RESULTS:
            errors.append(f"{prefix}: invalid verification.result {res!r}")

        v_at = str(ver.get("verified_at", ""))
        if not ISO_DATE_RE.match(v_at):
            errors.append(f"{prefix}: verified_at must be YYYY-MM-DD")

        art_rel = str(ver.get("evidence_artifact_path", ""))
        art_sha = str(ver.get("evidence_artifact_sha256", ""))
        art_file = _safe_rel_path(repo_root, art_rel)
        if not (art_rel.startswith("docs/evidence/reports/") and art_rel.endswith(".json")):
            errors.append(
                f"{prefix}: evidence_artifact_path must reside under docs/evidence/reports/*.json, got {art_rel!r}"
            )
        if art_file is None or not art_file.is_file():
            errors.append(f"{prefix}: missing evidence_artifact_path {art_rel!r}")
            runs_by_id: dict[str, tuple[str, str]] = {}
        else:
            if art_rel not in artifact_cache:
                actual_digest, run_map, art_errs = _load_evidence_artifact_runs(art_file, art_rel)
                errors.extend(art_errs)
                artifact_cache[art_rel] = (actual_digest, run_map)
            actual_digest, runs_by_id = artifact_cache[art_rel]
            if not SHA64_RE.match(art_sha) or actual_digest != art_sha:
                errors.append(
                    f"{prefix}: evidence_artifact_sha256 mismatch (expected {actual_digest}, got {art_sha})"
                )

        run_id = ver.get("workflow_run_id")
        run_url = ver.get("workflow_run_url")
        run_sha = ver.get("run_head_sha")
        if run_id is not None:
            run_id_str = str(run_id)
            if not RUN_ID_RE.match(run_id_str):
                errors.append(f"{prefix}: invalid workflow_run_id {run_id!r}")
            expected_url = f"https://github.com/{repo_slug}/actions/runs/{run_id_str}"
            if run_url != expected_url:
                errors.append(f"{prefix}: workflow_run_url must equal {expected_url!r}")
            run_sha_valid = isinstance(run_sha, str) and bool(SHA40_RE.match(run_sha))
            if not run_sha_valid:
                errors.append(f"{prefix}: run_head_sha must be 40-hex when workflow_run_id is set")
            elif run_sha != v_sha:
                errors.append(
                    f"{prefix}: run_head_sha ({run_sha}) must equal verified_commit_sha ({v_sha})"
                )
            if run_id_str not in runs_by_id:
                errors.append(
                    f"{prefix}: workflow_run_id {run_id_str} not present in evidence artifact {art_rel!r}"
                )
            else:
                recorded_sha, recorded_conclusion, recorded_head_ref, recorded_event = runs_by_id[run_id_str]
                if run_sha_valid and recorded_sha != run_sha:
                    errors.append(
                        f"{prefix}: run_head_sha {run_sha} disagrees with artifact run {run_id_str}"
                    )
                if res == "passed" and recorded_conclusion != "success":
                    errors.append(
                        f"{prefix}: result=='passed' contradicts workflow run {run_id_str} conclusion {recorded_conclusion!r}"
                    )
                if res == "failed" and recorded_conclusion == "success":
                    errors.append(
                        f"{prefix}: result=='failed' contradicts workflow run {run_id_str} conclusion 'success'"
                    )
        elif run_url is not None or run_sha is not None:
            errors.append(f"{prefix}: run_url/run_head_sha must be null when workflow_run_id is null")

        # P1 — mainline reachability: a PROVEN claim backed by a run that
        # executed on a non-main ref must rest on a commit that actually
        # reached the mainline. Fail-closed (error) in full-history
        # environments; the whole check is gated by effective_check_git, so
        # shallow clones skip it entirely instead of guessing.
        if (
            claim == "PROVEN"
            and run_id is not None
            and run_id_str in runs_by_id
            and SHA40_RE.match(v_sha)
            and effective_check_git
        ):
            if runs_by_id[run_id_str][2] != "main":
                reach = _git_is_reachable_from_main(repo_root, v_sha)
                presence_summary.setdefault("reachability_from_main", {})[cap_id] = reach
                if reach == UNREACHABLE:
                    errors.append(
                        f"{prefix}: PROVEN backed by workflow run {run_id_str} on non-main "
                        f"ref '{runs_by_id[run_id_str][2]}' (event {runs_by_id[run_id_str][3]!r}); "
                        f"verified_commit_sha {v_sha} is not reachable from main"
                    )

        mode = pol.get("mode")
        max_age = pol.get("max_age_days")
        if mode not in FRESHNESS_MODES or not isinstance(max_age, int) or max_age <= 0:
            errors.append(f"{prefix}: invalid freshness_policy {pol!r}")
            continue
        if max_age > MAX_AGE_CEILINGS[mode]:
            errors.append(
                f"{prefix}: max_age_days {max_age} exceeds policy ceiling {MAX_AGE_CEILINGS[mode]} for {mode}"
            )

        bind_addr = env.get("bind_address")
        net_scope = env.get("network_scope")
        if bind_addr == "0.0.0.0:8080" and proof == "PRODUCTION":
            errors.append(f"{prefix}: container bind 0.0.0.0:8080 must never be classified PRODUCTION")
        if proof == "PRODUCTION":
            if net_scope != "public_internet" or not (
                isinstance(bind_addr, str) and bind_addr.startswith("https://")
            ):
                errors.append(f"{prefix}: PRODUCTION proof requires https:// bind_address and public_internet")

        if ISO_DATE_RE.match(v_at):
            freshness, reason = evaluate_freshness(
                cap,
                repo_root=repo_root,
                as_of=ref_date,
                check_git=effective_check_git,
                target_ref=target_ref,
            )
        else:
            freshness, reason = ("STALE", "invalid_date")

        if claim == "PROVEN":
            if impl != "IMPLEMENTED":
                errors.append(f"{prefix}: PROVEN requires implementation_status=='IMPLEMENTED'")
            if proof not in {"UNIT", "INTEGRATION", "RUNTIME", "PRODUCTION"}:
                errors.append(f"{prefix}: PROVEN requires behavioral proof_level, got {proof!r}")
            if res != "passed" or int(ver.get("test_count", 0)) < 1:
                errors.append(f"{prefix}: PROVEN requires result=='passed' and test_count>=1")
            if run_id is None or not isinstance(run_sha, str) or not SHA40_RE.match(run_sha):
                errors.append(
                    f"{prefix}: PROVEN requires a verified CI workflow_run_id and 40-hex run_head_sha"
                )
            if freshness != "FRESH":
                errors.append(f"{prefix}: PROVEN entry is actually {freshness} ({reason})")
        elif claim == "SIMULATED":
            if impl != "SIMULATED_BACKEND":
                errors.append(f"{prefix}: SIMULATED requires implementation_status=='SIMULATED_BACKEND'")
        elif claim == "FAILED":
            if res != "failed":
                errors.append(f"{prefix}: FAILED requires verification.result=='failed'")
        elif claim == "STALE":
            if effective_check_git and freshness != "STALE":
                warnings.append(f"{prefix}: marked STALE though current check computed {freshness}")

    if subsystem_counts.get("python-2027", 0) < 8:
        errors.append("python-2027 must be decomposed into capability-level entries (>=8), not one monolith")

    return {
        "ok": not errors,
        "as_of": ref_date.isoformat(),
        "git_shallow_clone": shallow_git,
        "git_commit_presence": presence_summary,
        "baseline_commit_sha": baseline_sha,
        "capability_count": len(caps),
        "status_counts": status_counts,
        "errors": errors,
        "warnings": warnings,
    }


def capability_trust_tiers(
    repo_root: Path = ROOT, reg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Read-only trust-tier view of PROVEN capabilities (P3).

    Classifies every PROVEN capability by how its claim is backed, using only
    the registry and git — no data is read for enforcement and nothing is
    written. Tiers:

    - ``main_ci_backed``: the backing run executed on ``main``.
    - ``pr_run_backed_main_commit``: the backing run executed on a non-main
      ref, but the verified commit is reachable from the mainline (merged).
    - ``pr_run_backed_unreachable``: the backing run executed on a non-main
      ref and the verified commit never reached the mainline (flagged).
    - ``pr_run_backed_unverifiable``: non-main backing run whose reachability
      cannot be determined honestly (shallow clone / truncated history).
    - ``proven_without_ci_run``: PROVEN claim with no backing workflow run.
    """
    if reg is None:
        reg = json.loads(
            (repo_root / "docs" / "evidence" / "registry.json").read_text(encoding="utf-8")
        )
    effective = not _git_is_shallow_repo(repo_root)
    tiers: dict[str, list[str]] = {
        "main_ci_backed": [],
        "pr_run_backed_main_commit": [],
        "pr_run_backed_unreachable": [],
        "pr_run_backed_unverifiable": [],
        "proven_without_ci_run": [],
    }
    for cap in reg.get("capabilities", []):
        if cap.get("claim_status") != "PROVEN":
            continue
        cid = str(cap.get("id", "?"))
        ver = cap.get("verification", {})
        run_id = ver.get("workflow_run_id")
        v_sha = str(ver.get("verified_commit_sha", ""))
        if not run_id or not SHA40_RE.match(v_sha):
            tiers["proven_without_ci_run"].append(cid)
            continue
        art_rel = str(ver.get("evidence_artifact_path", ""))
        art_file = _safe_rel_path(repo_root, art_rel)
        runs_by_id: dict[str, tuple[str, str, str, str]] = {}
        if art_file is not None and art_file.is_file():
            _, run_map, _ = _load_evidence_artifact_runs(art_file, art_rel)
            runs_by_id = run_map
        entry = runs_by_id.get(str(run_id))
        if entry is None:
            tiers["proven_without_ci_run"].append(cid)
            continue
        head_ref = entry[2]
        if head_ref == "main":
            tiers["main_ci_backed"].append(cid)
        elif effective:
            reach = _git_is_reachable_from_main(repo_root, v_sha)
            if reach == REACHABLE:
                tiers["pr_run_backed_main_commit"].append(cid)
            elif reach == UNREACHABLE:
                tiers["pr_run_backed_unreachable"].append(cid)
            else:
                tiers["pr_run_backed_unverifiable"].append(cid)
        else:
            tiers["pr_run_backed_unverifiable"].append(cid)
    return {
        "git_history_available": effective,
        "tiers": tiers,
    }


def build_onboarding_brief(repo_root: Path = ROOT) -> dict[str, Any]:
    """Assemble a zero-chat-context Project Onboarding report solely from repo files + git."""
    validation = validate_repository(repo_root=repo_root, check_git=True)
    reg = json.loads((repo_root / "docs" / "evidence" / "registry.json").read_text(encoding="utf-8"))
    caps: list[dict[str, Any]] = reg["capabilities"]

    head_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, check=False
    )
    branch_proc = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    origin_main_proc = subprocess.run(
        ["git", "rev-parse", "origin/main"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    wt_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    by_claim: dict[str, list[str]] = {k: [] for k in sorted(CLAIM_STATUSES)}
    local_runtime: list[str] = []
    prod_verified: list[str] = []
    for c in caps:
        cid = f"{c['id']} ({c['name']})"
        by_claim[c["claim_status"]].append(cid)
        if c["proof_level"] == "RUNTIME" and c["claim_status"] == "PROVEN":
            local_runtime.append(f"{c['id']} [{c['test_environment']['bind_address'] or 'cli'}]")
        if c["proof_level"] == "PRODUCTION" and c["claim_status"] == "PROVEN":
            prod_verified.append(cid)

    return {
        "onboarding_source": "repository_files_and_git_only",
        "evidence_registry_valid": validation["ok"],
        "current_branch": branch_proc.stdout.strip(),
        "current_head_sha": head_proc.stdout.strip(),
        "origin_main_sha": origin_main_proc.stdout.strip() if origin_main_proc.returncode == 0 else None,
        "working_tree_clean": wt_proc.returncode == 0 and not wt_proc.stdout.strip(),
        "verified_main_baseline_sha": reg["baseline_commit_sha"],
        "counts_by_claim_status": {k: len(v) for k, v in by_claim.items()},
        "capability_trust_tiers": capability_trust_tiers(repo_root, reg),
        "proven_capabilities": by_claim["PROVEN"],
        "declared_capabilities": by_claim["DECLARED"],
        "simulated_capabilities": by_claim["SIMULATED"],
        "failed_capabilities": by_claim["FAILED"],
        "stale_capabilities": by_claim["STALE"],
        "local_or_container_runtime_proven": local_runtime,
        "public_production_proven_now": prod_verified,
        "roadmap_priorities": _extract_roadmap_priorities(repo_root),
        "protected_invariants": [
            "MAX_SPEND_USD = 0.0 (BudgetGuard zero-spend default)",
            "Never modify main directly or merge PRs without explicit owner approval",
            "projects/* is a frozen 48-repo archive (1 PROVEN [agi-system], 40 DECLARED, 6 SIMULATED, 1 FAILED)",
            "Preserve docs/adr/ filenames including both 0007-* files; number new ADRs from 0010+",
            "Stdlib-only kernel/runtime layers (ci_guard.py imports) + single primitives in kernel-2027 (kernel_guard.py)",
            "Never execute shell commands read from registry.json or untrusted data files",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--as-of", default=None, help="ISO date YYYY-MM-DD override.")
    parser.add_argument("--no-git", action="store_true", help="Skip git commit/diff checks.")
    parser.add_argument(
        "--require-full-git",
        action="store_true",
        help="Fail if repository is a shallow clone instead of full git history.",
    )
    parser.add_argument("--strict", action="store_true", help="Fail on any validation error.")
    parser.add_argument("--onboarding-brief", action="store_true", help="Emit cold-start onboarding JSON.")
    args = parser.parse_args(argv)

    if args.onboarding_brief:
        brief = build_onboarding_brief(args.root.resolve())
        print(json.dumps(brief, indent=2, ensure_ascii=False))
        return 0 if brief["evidence_registry_valid"] else 1

    as_of_date = dt.date.fromisoformat(args.as_of) if args.as_of else None
    report = validate_repository(
        args.root.resolve(),
        as_of=as_of_date,
        check_git=not args.no_git,
        require_full_git=args.require_full_git,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not report["ok"] or (args.strict and report["warnings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
