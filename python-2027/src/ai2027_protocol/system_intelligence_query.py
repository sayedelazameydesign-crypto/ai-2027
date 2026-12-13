"""Deterministic, evidence-linked self queries and conservative static impact analysis."""

from __future__ import annotations

from typing import Any

from kernel2027 import canonical_json, sha256_text

from .system_intelligence_models import SystemSnapshot


def check_snapshot_integrity(snapshot: SystemSnapshot) -> None:
    """Verify content integrity only, not producer identity, freshness or truth."""
    data = snapshot.model_dump(mode="json", exclude={"content_sha256"})
    if sha256_text(canonical_json(data)) != snapshot.content_sha256:
        raise ValueError("Snapshot content digest mismatch.")
    if len(snapshot.files) + snapshot.policy_excluded_paths != snapshot.enumerated_paths:
        raise ValueError("Inventory coverage accounting mismatch.")


def compare_system_snapshots(before: SystemSnapshot, after: SystemSnapshot) -> dict[str, Any]:
    """Compare observed fields; absent bytes are not evidence of unchanged content."""
    check_snapshot_integrity(before)
    check_snapshot_integrity(after)
    old = {item.path: item for item in before.files}
    new = {item.path: item for item in after.files}
    shared = old.keys() & new.keys()
    return {
        "before": before.content_sha256,
        "after": after.content_sha256,
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "unavailable_source_paths": sorted(p for p in new if new[p].issue == "source_missing"),
        "changed_observations": sorted(p for p in shared if old[p] != new[p]),
        "content_not_compared": sorted(
            p for p in shared if old[p].sha256 is None or new[p].sha256 is None
        ),
        "capabilities_changed": before.capabilities != after.capabilities,
        "edges_changed": before.edges != after.edges,
        "runtime_comparison": "NOT_CHECKED",
    }


def _module(path: str) -> str:
    parts = path.removesuffix(".py").split("/")
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    elif "-" in parts[0]:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def static_change_impact(snapshot: SystemSnapshot, component: str) -> dict[str, Any]:
    """Traverse uniquely resolved static imports; conditional imports remain potential impact."""
    check_snapshot_integrity(snapshot)
    members = {f.path: f.component for f in snapshot.files if f.analysis == "python_ast"}
    modules: dict[str, list[str]] = {}
    for path in members:
        modules.setdefault(_module(path), []).append(path)
    if component not in {c.component_id for c in snapshot.components}:
        raise ValueError("Component not observed in this snapshot.")
    links: list[tuple[str, str]] = []
    unresolved = 0
    for edge in snapshot.edges:
        name = edge.target
        if name.startswith("."):
            level = len(name) - len(name.lstrip("."))
            package = _module(edge.source).split(".")
            if not edge.source.endswith("/__init__.py"):
                package = package[:-1]
            name = ".".join(package[: len(package) - level + 1] + [name.lstrip(".")]).rstrip(".")
        matches = modules.get(name, [])
        if len(matches) == 1:
            links.append((edge.source, matches[0]))
        else:
            unresolved += 1
    affected = {path for path, owner in members.items() if owner == component}
    while True:
        expanded = affected | {source for source, target in links if target in affected}
        if expanded == affected:
            break
        affected = expanded
    components = {members[p] for p in affected}
    return {
        "component": component,
        "potentially_affected_python_paths": sorted(affected),
        "suggested_test_candidates": sorted(
            {test for c in snapshot.components if c.component_id in components for test in c.tests}
        ),
        "unresolved_or_external_imports": unresolved,
        "proof": "STATIC_DISCOVERED",
        "limits": (
            "Potential reachability, not confirmed breakage. Dynamic imports, calls, "
            "non-Python and sys.path aliases unresolved. Test candidates are not exhaustive."
        ),
    }


def snapshot_consistency_findings(snapshot: SystemSnapshot) -> list[dict[str, str]]:
    """Surface concrete observation conflicts without promoting reported capabilities."""
    check_snapshot_integrity(snapshot)
    findings: list[dict[str, str]] = []
    for capability in snapshot.capabilities:
        if capability.artifact_integrity in {"MISMATCH", "UNAVAILABLE"}:
            findings.append(
                {
                    "kind": "evidence_artifact_" + capability.artifact_integrity.lower(),
                    "capability_id": capability.capability_id,
                    "source": capability.evidence_path or "UNKNOWN",
                    "reported_claim": capability.reported_claim,
                    "current_runtime": "NOT_CHECKED",
                }
            )
    if snapshot.identity.capture_changed:
        findings.append({"kind": "capture_changed", "source": "local_git:status/HEAD"})
    if "registry_unavailable_or_invalid" in snapshot.unknowns:
        findings.append({"kind": "registry_unavailable_or_invalid", "source": "registry"})
    return findings


QUESTIONS = (
    "ما Commit الذي تعمل عليه؟",
    "ما المكونات النشطة؟",
    "ما المشاريع المؤرشفة؟",
    "ما علاقة Agent Studio بالـKernel؟",
    "ما الوظائف التي تم اختبارها فعليًا؟",
    "ما الوظائف المعلنة غير المثبتة؟",
    "ما الخدمات التي تعمل الآن؟",
    "ما الخدمات التي لم يتم فحصها؟",
    "ما الموصلات التي اجتازت اتصالًا حيًا؟",
    "ما النماذج المتاحة فعليًا؟",
    "ما النماذج المتقاعدة؟",
    "ما ملفات النظام المتأثرة بتغيير Kernel؟",
    "ما الاختبارات التي يجب إعادتها؟",
    "ما موانع إطلاق المنتج؟",
    "ما قرارات التصميم التي تحكم هذا المكون؟",
    "ما صلاحيات الوكيل الحالي؟",
    "ما أسباب آخر فشل؟",
    "ما الأدلة التي أصبحت قديمة؟",
    "ما الذي لا يستطيع النظام معرفته حاليًا؟",
    "ما أقل تغيير مطلوب لإغلاق فجوة محددة؟",
)


def answer_system_question(snapshot: SystemSnapshot, number: int) -> dict[str, Any]:
    """Answer the twenty agreed questions, including explicit unknown/not-checked answers."""
    check_snapshot_integrity(snapshot)
    if not 1 <= number <= len(QUESTIONS):
        raise ValueError("Question must be between 1 and 20.")
    evidence: list[str] = []
    answer: Any = None
    proof = "UNKNOWN"
    if number == 1:
        answer = snapshot.identity.model_dump(mode="json")
        evidence, proof = ["local_git:rev-parse/status"], "OBSERVED"
    elif number in {2, 3}:
        answer = [
            c.model_dump(mode="json")
            for c in snapshot.components
            if (c.status == "ARCHIVED") == (number == 3)
        ]
        proof = "STATIC_DISCOVERED"
        evidence = ["local_git:ls-files"]
        if number == 2:
            answer = {"discovered_non_archive_components": answer, "active_runtime": "NOT_CHECKED"}
    elif number == 4:
        answer = [
            e.model_dump()
            for e in snapshot.edges
            if e.source.startswith("python-2027/") and e.target.startswith("kernel2027")
        ]
        evidence, proof = sorted({e["evidence_path"] for e in answer}), "STATIC_DISCOVERED"
    elif number in {5, 6}:
        answer = [
            c.model_dump()
            for c in snapshot.capabilities
            if (c.reported_claim == "PROVEN") == (number == 5)
        ]
        evidence, proof = ["docs/evidence/registry.json"], "REPORTED_NOT_REEXECUTED"
    elif number == 8:
        answer = {"components_not_runtime_probed": [c.component_id for c in snapshot.components]}
        evidence, proof = ["collector_scope:static_only"], "OBSERVED_COVERAGE"
    elif number in {12, 13}:
        if any(f.component == "kernel-2027" and f.analysis == "python_ast" for f in snapshot.files):
            answer = static_change_impact(snapshot, "kernel-2027")
            evidence, proof = ["snapshot:edges/files"], "STATIC_POTENTIAL_IMPACT"
    elif number == 15:
        answer = {
            "adr_paths": [f.path for f in snapshot.files if f.path.startswith("docs/adr/")],
            "component_decision_mapping": "NOT_RESOLVED",
        }
        evidence, proof = ["local_git:ls-files"], "STATIC_DISCOVERED"
    elif number == 18:
        answer = {
            "freshness": "VALIDATOR_REQUIRED",
            "command_reference": "python3 scripts/verify_project_evidence.py --strict",
        }
        evidence = ["docs/evidence/registry.json"]
    elif number == 19:
        answer = list(snapshot.unknowns)
        evidence, proof = ["collector_scope:static_only"], "OBSERVED_COVERAGE"
    reasons = {
        7: "No live service probes performed.",
        9: "No authorized live connector probes performed.",
        10: "Provider configuration was deliberately not inspected or probed.",
        11: "No current provider lifecycle source verified.",
        14: "Readiness documents are not a fresh production gate; revalidate scoped blockers.",
        16: "No permission introspection performed; capability discovery grants no rights.",
        17: "No incident traces inspected; root cause cannot be inferred from imports.",
        20: "A specific gap, constraints and independent acceptance oracle are required.",
    }
    return {
        "question_id": number,
        "question": QUESTIONS[number - 1],
        "answer": answer,
        "proof": proof,
        "sources": evidence,
        "observed_at": snapshot.observed_at,
        "snapshot_sha256": snapshot.content_sha256,
        "limitation": reasons.get(number, "Snapshot scope only; no live verification implied."),
    }
