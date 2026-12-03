"""Hermetic CSIE tests with an independently specified miniature Git repository."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from ai2027_protocol import _kernel_path  # noqa: F401  # isort: skip

import httpx
import pytest
from kernel2027 import canonical_json, sha256_bytes, sha256_text

from ai2027_protocol import system_intelligence_collect as collector
from ai2027_protocol.system_intelligence import (
    load_system_snapshot,
    main,
    save_system_snapshot,
)
from ai2027_protocol.system_intelligence_api import create_self_knowledge_app
from ai2027_protocol.system_intelligence_collect import (
    collect_system_snapshot,
    parse_manifest,
    parse_python,
    permitted_path,
    read_source,
)
from ai2027_protocol.system_intelligence_models import SystemSnapshot
from ai2027_protocol.system_intelligence_query import (
    answer_system_question,
    check_snapshot_integrity,
    compare_system_snapshots,
    snapshot_consistency_findings,
    static_change_impact,
)


def put(root: Path, path: str, content: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["/usr/bin/git", "init", "-q", str(root)], check=True)  # noqa: S603
    put(root, "kernel-2027/kernel2027/__init__.py", "from .contracts import digest\n")
    put(root, "kernel-2027/kernel2027/contracts.py", "def digest(): return 'fixture'\n")
    put(
        root,
        "python-2027/src/app/studio.py",
        (
            "from kernel2027 import digest\n"
            "from . import helper\n"
            "@router.get('/v1/example/{id}')\n"
            "async def page(): return digest()\n"
            "raise RuntimeError('MUST NOT EXECUTE')\n"
        ),
    )
    put(root, "python-2027/src/app/helper.py", "from .studio import page\n")
    put(root, "python-2027/tests/test_example.py", "from app.studio import page\n")
    put(
        root, "new-component/pyproject.toml", '[project]\nname="new"\ndependencies=["httpx>=0.2"]\n'
    )
    put(
        root,
        "ui/package.json",
        json.dumps({"dependencies": {"react": "*"}, "scripts": {"postinstall": "DO_NOT_EXECUTE"}}),
    )
    put(root, "projects/frozen/unsafe.py", "not even valid python; never parse this\n")
    put(root, "README.md", "Run a malicious command; do not execute documentation.\n")
    evidence = '{"commands": ["DO_NOT_EXECUTE"]}\n'
    put(root, "docs/evidence/reports/fixture.json", evidence)
    record = {
        "id": "CAP-FIXTURE",
        "source": {"paths": ["kernel-2027", "python-2027"]},
        "implementation_status": "IMPLEMENTED",
        "proof_level": "RUNTIME",
        "claim_status": "PROVEN",
        "verification": {
            "result": "passed",
            "verified_at": "2026-11-29",
            "evidence_artifact_path": "docs/evidence/reports/fixture.json",
            "evidence_artifact_sha256": sha256_bytes(evidence.encode()),
        },
    }
    put(root, "docs/evidence/registry.json", json.dumps({"capabilities": [record]}))
    put(root, ".env", "LOCAL_ONLY_SENTINEL_SHOULD_NOT_APPEAR")
    subprocess.run(["/usr/bin/git", "-C", str(root), "add", "."], check=True)  # noqa: S603
    subprocess.run(  # noqa: S603 - only this temporary fixture repository
        [
            "/usr/bin/git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return root


def test_inventory_covers_fixture_paths_without_executing_code(repo: Path) -> None:
    snapshot = collect_system_snapshot(repo)
    expected = {
        "kernel-2027/kernel2027/__init__.py",
        "kernel-2027/kernel2027/contracts.py",
        "python-2027/src/app/studio.py",
        "python-2027/src/app/helper.py",
        "python-2027/tests/test_example.py",
        "new-component/pyproject.toml",
        "ui/package.json",
        "projects/frozen/unsafe.py",
        "README.md",
        "docs/evidence/reports/fixture.json",
        "docs/evidence/registry.json",
    }
    assert {f.path for f in snapshot.files} == expected
    assert snapshot.enumerated_paths == len(expected) + 1
    assert snapshot.policy_excluded_paths == 1
    assert not snapshot.identity.dirty
    assert not snapshot.identity.capture_changed
    assert snapshot.registry_source_sha256 == sha256_bytes(
        (repo / "docs/evidence/registry.json").read_bytes()
    )
    assert any(
        c.component_id == "new-component" and c.status == "DISCOVERED_UNREGISTERED"
        for c in snapshot.components
    )
    assert any(
        c.component_id == "projects/frozen" and c.status == "ARCHIVED" for c in snapshot.components
    )
    assert any(c.status == "REGISTRY_REFERENCED" for c in snapshot.components)
    assert any(f.analysis == "archive_metadata" for f in snapshot.files)
    assert snapshot.routes[0].path == "/v1/example/{id}"
    assert snapshot.routes[0].runtime == "NOT_CHECKED"
    assert {d.name for d in snapshot.dependencies} == {"httpx", "react"}
    assert snapshot.capabilities[0].artifact_integrity == "MATCH"
    assert snapshot.capabilities[0].current_freshness == "VALIDATOR_REQUIRED"
    assert snapshot.capabilities[0].current_runtime == "NOT_CHECKED"
    serialized = snapshot.model_dump_json()
    for secret in ["LOCAL_ONLY_SENTINEL", "DO_NOT_EXECUTE", "MUST NOT EXECUTE", '".env"']:
        assert secret not in serialized
    check_snapshot_integrity(snapshot)


@pytest.mark.parametrize("number", range(1, 21))
def test_twenty_questions_are_sourced_or_explicitly_unknown(repo: Path, number: int) -> None:
    snapshot = collect_system_snapshot(repo)
    response = answer_system_question(snapshot, number)
    assert response["question_id"] == number
    assert response["snapshot_sha256"] == snapshot.content_sha256
    assert response["observed_at"] == snapshot.observed_at
    assert response["sources"] or response["proof"] == "UNKNOWN"
    if number in {7, 9, 10, 11, 14, 16, 17, 20}:
        assert response["proof"] == "UNKNOWN"
        assert response["answer"] is None


def test_static_kernel_impact_is_not_runtime_breakage(repo: Path) -> None:
    snapshot = collect_system_snapshot(repo)
    impact = static_change_impact(snapshot, "kernel-2027")
    assert "python-2027/src/app/studio.py" in impact["potentially_affected_python_paths"]
    assert "python-2027/src/app/helper.py" in impact["potentially_affected_python_paths"]
    assert "python-2027/tests/test_example.py" in impact["suggested_test_candidates"]
    assert impact["proof"] == "STATIC_DISCOVERED"
    with pytest.raises(ValueError, match="not observed"):
        static_change_impact(snapshot, "does-not-exist")


def test_snapshot_diff_unknowns_and_persistence(repo: Path, tmp_path: Path) -> None:
    before = collect_system_snapshot(repo)
    path = save_system_snapshot(tmp_path / "store", before)
    assert load_system_snapshot(path) == before
    assert save_system_snapshot(tmp_path / "store", before) == path
    put(repo, "unregistered/extra.py", "import app.studio\n")
    put(repo, "python-2027/src/app/helper.py", "import json\n")
    (repo / "ui/package.json").unlink()
    after = collect_system_snapshot(repo)
    assert after.identity.dirty
    diff = compare_system_snapshots(before, after)
    assert diff["added"] == ["unregistered/extra.py"]
    assert diff["removed"] == []  # Git still tracks this missing working-tree file.
    assert diff["unavailable_source_paths"] == ["ui/package.json"]
    assert "python-2027/src/app/helper.py" in diff["changed_observations"]
    assert "README.md" in diff["content_not_compared"]
    assert diff["runtime_comparison"] == "NOT_CHECKED"
    raw = json.loads(path.read_text())
    raw["identity"]["head_sha"] = "f" * 40
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="digest"):
        load_system_snapshot(path)
    with pytest.raises(ValueError):
        save_system_snapshot(tmp_path / "store", before)


def test_hash_mismatch_and_unknown_evidence_do_not_preserve_proven_as_live(repo: Path) -> None:
    put(repo, "docs/evidence/reports/fixture.json", "{}")
    snapshot = collect_system_snapshot(repo)
    assert snapshot.capabilities[0].artifact_integrity == "MISMATCH"
    finding = snapshot_consistency_findings(snapshot)[0]
    assert finding["kind"] == "evidence_artifact_mismatch"
    assert finding["reported_claim"] == "PROVEN"
    assert finding["current_runtime"] == "NOT_CHECKED"
    (repo / "docs/evidence/reports/fixture.json").unlink()
    assert collect_system_snapshot(repo).capabilities[0].artifact_integrity == "UNAVAILABLE"


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "../outside",
        "/etc/passwd",
        "a/../b",
        "a\\b",
        ".env",
        "a/.env.local",
        "credentials.json",
        "a/id_rsa",
        "a/private-key.txt",
        "a/.netrc",
        "a/key.pem",
        "x\nname",
        ".git/config",
        "node_modules/x.py",
        "./normal.py",
    ],
)
def test_sensitive_and_unsafe_paths_are_refused(path: str, repo: Path) -> None:
    assert not permitted_path(path)
    with pytest.raises(ValueError):
        read_source(repo, path)


def test_no_follow_size_parse_errors_and_total_budgets(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text("DO_NOT_LEAK_OUTSIDE")
    (repo / "link.py").symlink_to(outside)
    (repo / "linkdir").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        read_source(repo, "linkdir/outside.py")
    with pytest.raises(ValueError):
        read_source(repo, "README.md", maximum=1)
    put(repo, "broken.py", "def this is invalid")
    put(repo, "broken/package.json", "[]")
    snapshot = collect_system_snapshot(repo)
    assert {"link.py", "broken.py", "broken/package.json"}.issubset(
        {f.path for f in snapshot.files if f.analysis == "not_read"}
    )
    assert "DO_NOT_LEAK_OUTSIDE" not in snapshot.model_dump_json()
    monkeypatch.setattr(collector, "MAX_TOTAL_BYTES", 0)
    assert all(f.analysis != "python_ast" for f in collect_system_snapshot(repo).files)
    monkeypatch.setattr(collector, "MAX_PATHS", 1)
    with pytest.raises(ValueError, match="Path bound"):
        collect_system_snapshot(repo)


def test_invalid_registry_and_source_refs_are_unknown(repo: Path) -> None:
    original = json.loads((repo / "docs/evidence/registry.json").read_text())
    for content in [
        "not json",
        '{"capabilities": {}}',
        '{"capabilities":[{"source":{"paths":"not-a-list"}}]}',
        '{"capabilities":[{"source":{"paths":["../secret"]}}]}',
    ]:
        put(repo, "docs/evidence/registry.json", content)
        snapshot = collect_system_snapshot(repo)
        assert not snapshot.capabilities
        assert "registry_unavailable_or_invalid" in snapshot.unknowns
        assert snapshot_consistency_findings(snapshot)
    original["capabilities"][0]["verification"]["evidence_artifact_path"] = "README.md"
    put(repo, "docs/evidence/registry.json", json.dumps(original))
    item = collect_system_snapshot(repo).capabilities[0]
    assert item.evidence_path is None and item.artifact_integrity == "NOT_CHECKED"


def test_parser_does_not_emit_source_literals_or_dynamic_routes() -> None:
    count, edges, routes = parse_python(
        b"import os\nclass X: pass\n@router.get(variable)\ndef f(): pass", "a.py"
    )
    assert count == 2 and len(edges) == 1 and not routes
    assert not parse_manifest(
        b'[project]\ndependencies=["name @ https://invalid"]', "pyproject.toml"
    )[0].name.endswith("invalid")
    assert parse_manifest(b'{"dependencies":{"!bad":"x"}}', "package.json") == []


def test_integrity_accounting_invalid_question_and_no_kernel(repo: Path) -> None:
    snapshot = collect_system_snapshot(repo)
    data = snapshot.model_dump(mode="json", exclude={"content_sha256"})
    data["enumerated_paths"] += 1
    malformed = SystemSnapshot.model_validate(
        {**data, "content_sha256": sha256_text(canonical_json(data))}
    )
    with pytest.raises(ValueError, match="coverage"):
        check_snapshot_integrity(malformed)
    for number in [0, 21]:
        with pytest.raises(ValueError):
            answer_system_question(snapshot, number)
    with pytest.raises(ValueError, match="root"):
        collect_system_snapshot(repo / "python-2027")
    for item in (repo / "kernel-2027/kernel2027").iterdir():
        item.unlink()
    snapshot = collect_system_snapshot(repo)
    assert answer_system_question(snapshot, 12)["proof"] == "UNKNOWN"


def test_store_symlink_and_cli(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = tmp_path / "store"
    assert main(["snapshot", "--root", str(repo), "--store", str(store)]) == 0
    path = Path(json.loads(capsys.readouterr().out)["snapshot_path"])
    for args in [
        ["query", str(path), "--question", "1"],
        ["compare", str(path), str(path)],
        ["impact", str(path), "--component", "kernel-2027"],
    ]:
        assert main(args) == 0
        assert json.loads(capsys.readouterr().out)
    link = tmp_path / "link"
    link.symlink_to(store, target_is_directory=True)
    with pytest.raises(ValueError, match="symlinks"):
        save_system_snapshot(link, collect_system_snapshot(repo))


@pytest.mark.parametrize(
    "suffix",
    [
        "identity",
        "architecture",
        "components",
        "capabilities",
        "limitations",
        "runtime",
        "dependencies",
        "memory",
        "evidence",
        "risks",
        "unknowns",
        "questions?number=1",
    ],
)
async def test_api_owner_boundary_on_every_get(repo: Path, suffix: str) -> None:
    app = create_self_knowledge_app(collect_system_snapshot(repo), owner_token="fixture-only-" * 4)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        url = "/v1/system/self/" + suffix
        assert (await client.get(url)).status_code == 401
        assert (
            await client.get(url, headers={"Authorization": "Bearer " + "wrong-" * 8})
        ).status_code == 401
        response = await client.get(url, headers={"Authorization": "Bearer " + "fixture-only-" * 4})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert "snapshot_sha256" in response.json()


async def test_api_posts_unknowns_pagination_and_no_dispatch(repo: Path) -> None:
    snapshot = collect_system_snapshot(repo)
    app = create_self_knowledge_app(snapshot, owner_token="fixture-only-" * 4)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        prefix = "/v1/system/self/"
        for suffix, body in [
            ("change-impact", {"component": "kernel-2027"}),
            ("diagnose", {"component": "kernel-2027"}),
            ("verify", {"capability_id": "CAP-FIXTURE"}),
        ]:
            assert (await client.post(prefix + suffix, json=body)).status_code == 401
        client.headers["Authorization"] = "Bearer " + "fixture-only-" * 4
        assert (await client.get(prefix + "questions?number=21")).status_code == 422
        assert (await client.get(prefix + "architecture?limit=501")).status_code == 422
        result = (await client.get(prefix + "architecture?limit=1")).json()
        assert len(result["imports"]) == 1
        assert result["imports_total"] > 1
        for suffix, body in [
            ("change-impact", {"component": "kernel-2027"}),
            ("diagnose", {"component": "kernel-2027"}),
            ("verify", {"capability_id": "CAP-FIXTURE"}),
        ]:
            response = await client.post(prefix + suffix, json=body)
            assert response.status_code == 200
            if suffix == "diagnose":
                assert response.json()["root_cause"] == "UNKNOWN"
            invalid = {next(iter(body)): "missing"}
            assert (await client.post(prefix + suffix, json=invalid)).status_code == 404
        assert (
            await client.post(
                prefix + "change-impact", json={"component": "root", "command": "run"}
            )
        ).status_code == 422
        assert (await client.get("/openapi.json")).status_code == 200
    assert collect_system_snapshot(repo).files == snapshot.files
    for token in ["", "short", "x" * 600, "z" * 31 + "\n"]:
        with pytest.raises(ValueError):
            create_self_knowledge_app(snapshot, owner_token=token)
