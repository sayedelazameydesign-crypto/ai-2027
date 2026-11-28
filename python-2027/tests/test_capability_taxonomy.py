"""Tests for ADR-0007 three-axis Capability Taxonomy, Registry, and Ranking."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from ai2027_protocol import (
    DOMAINS,
    LEVELS,
    METHOD_PARENT,
    METHODS,
    CapabilityQuery,
    CapabilityTool,
    Domain,
    DuplicateToolError,
    InvalidToolError,
    Method,
    ToolCapabilities,
    ToolCapabilityRegistry,
    build_builtin_capability_registry,
    build_shortlist_evidence,
    canonical_shortlist_json,
    derive_candidate_score,
    expand_methods,
    is_domain,
    is_method,
    matches_capability_query,
    rank_candidates,
    tool,
)
from ai2027_protocol.capability_taxonomy import validate_capability_dict


def _make_tool(
    tool_id: str,
    domains: tuple[Domain, ...] | None = None,
    methods: tuple[Method, ...] = (),
) -> CapabilityTool:
    caps = ToolCapabilities(domains=domains, methods=methods) if domains is not None else None
    return CapabilityTool(
        id=tool_id,
        description=f"tool {tool_id}",
        input_schema={"type": "object"},
        capabilities=caps,
        execute=lambda payload=None: payload,
    )


def test_taxonomy_axes_and_ani_only_executability() -> None:
    assert DOMAINS == ("nlp", "cv", "speech", "robotics", "data", "code")
    assert METHODS == ("rules", "ml", "dl", "rl")
    assert dict(METHOD_PARENT) == {
        "rules": None,
        "ml": None,
        "dl": "ml",
        "rl": "ml",
    }
    assert LEVELS["ani"].executable is True
    assert LEVELS["agi"].executable is False
    assert LEVELS["asi"].executable is False
    assert is_domain("nlp") is True
    assert is_domain("quantum") is False
    assert is_method("dl") is True
    assert is_method("magic") is False
    assert expand_methods(("dl",)) == frozenset({"dl", "ml"})
    assert expand_methods(("rl", "rules")) == frozenset({"rl", "ml", "rules"})
    assert expand_methods(("ml",)) == frozenset({"ml"})


def test_registry_registers_retrieves_and_rejects_duplicates() -> None:
    registry = ToolCapabilityRegistry()
    registry.register(_make_tool("  a  ", ("nlp",), ("dl",)))
    fetched = registry.get("a")
    assert fetched is not None
    assert fetched.id == "a"
    assert registry.get("missing") is None

    with pytest.raises(DuplicateToolError):
        registry.register(_make_tool("a", ("cv",)))


def test_registry_and_validator_enforce_fail_closed_invariants() -> None:
    registry = ToolCapabilityRegistry()

    with pytest.raises(InvalidToolError, match=r"tool\.id is required"):
        registry.register(_make_tool("   ", ("nlp",)))

    with pytest.raises(InvalidToolError, match="requires a description"):
        registry.register(
            CapabilityTool(
                id="bad-desc",
                description="   ",
                execute=lambda: None,
                capabilities=ToolCapabilities(domains=("nlp",)),
            )
        )

    with pytest.raises(InvalidToolError, match="callable execute"):
        registry.register(
            CapabilityTool(
                id="bad-exec",
                description="desc",
                execute=cast(object, "not-callable"),  # type: ignore[arg-type]
                capabilities=ToolCapabilities(domains=("nlp",)),
            )
        )

    with pytest.raises(ValidationError):
        ToolCapabilities(domains=())

    with pytest.raises(ValidationError):
        ToolCapabilities.model_validate({"domains": ["nlp"], "level": "agi"})

    with pytest.raises(InvalidToolError, match="must not declare 'level'"):
        validate_capability_dict({"domains": ["nlp"], "level": "agi"}, tool_id="x")

    with pytest.raises(InvalidToolError, match="unknown capability keys"):
        validate_capability_dict({"domains": ["nlp"], "extra": 1}, tool_id="x")

    with pytest.raises(InvalidToolError, match="non-empty sequence"):
        validate_capability_dict({"domains": "nlp"}, tool_id="x")

    with pytest.raises(InvalidToolError, match="must be non-empty"):
        validate_capability_dict({"domains": []}, tool_id="x")

    with pytest.raises(InvalidToolError, match="unknown domain"):
        validate_capability_dict({"domains": ["quantum"]}, tool_id="x")

    with pytest.raises(InvalidToolError, match="methods must be a sequence"):
        validate_capability_dict(
            {"domains": ["nlp"], "methods": "dl"},
            tool_id="x",
        )

    with pytest.raises(InvalidToolError, match="unknown method"):
        validate_capability_dict(
            {"domains": ["nlp"], "methods": ["magic"]},
            tool_id="x",
        )

    # Raw mapping capabilities accepted when valid; non-mapping rejected
    registry.register(
        CapabilityTool(
            id="raw-map",
            description="valid raw mapping",
            execute=lambda: "ok",
            capabilities=cast(
                ToolCapabilities,
                {"domains": ["nlp", "nlp"], "methods": ["dl", "dl"]},
            ),
        )
    )
    stored = registry.get("raw-map")
    assert stored is not None and stored.capabilities is not None
    assert stored.capabilities.domains == ("nlp",)
    assert stored.capabilities.methods == ("dl",)

    with pytest.raises(InvalidToolError, match="ToolCapabilities or mapping"):
        registry.register(
            CapabilityTool(
                id="bad-caps-type",
                description="invalid caps",
                execute=lambda: None,
                capabilities=cast(ToolCapabilities, 42),
            )
        )


def test_unannotated_tools_match_only_empty_query() -> None:
    registry = ToolCapabilityRegistry()
    legacy = _make_tool("legacy")
    registry.register(legacy)

    assert registry.find() == [legacy]
    assert registry.find({}) == [legacy]
    assert registry.find(CapabilityQuery(domains=("nlp",))) == []
    assert matches_capability_query(legacy, CapabilityQuery()) is True
    assert matches_capability_query(legacy, CapabilityQuery(methods=("rules",))) is False


def test_filtering_and_method_hierarchy_expansion() -> None:
    registry = ToolCapabilityRegistry()
    registry.register(_make_tool("asr", ("speech",), ("dl",)))
    registry.register(_make_tool("vlm", ("cv", "nlp"), ("dl",)))
    registry.register(_make_tool("gbm", ("data",), ("ml",)))
    registry.register(_make_tool("linter", ("code",), ("rules",)))
    registry.register(_make_tool("policy", ("robotics",), ("rl",)))

    assert [t.id for t in registry.find({"domains": ["speech"]})] == ["asr"]
    assert sorted(t.id for t in registry.find({"methods": ["ml"]})) == [
        "asr",
        "gbm",
        "policy",
        "vlm",
    ]
    assert sorted(t.id for t in registry.find({"methods": ["dl"]})) == ["asr", "vlm"]
    assert [t.id for t in registry.find({"domains": ["cv", "nlp"]})] == ["vlm"]
    assert registry.find({"domains": ["speech"], "methods": ["rules"]}) == []

    with pytest.raises(InvalidToolError, match="invalid capability query"):
        registry.find({"domains": ["not-a-domain"]})


def test_rank_candidates_specificity_tie_breaking_and_evidence() -> None:
    registry = ToolCapabilityRegistry()
    registry.register(_make_tool("general", ("nlp", "cv", "speech"), ("dl",)))
    registry.register(_make_tool("focused-b", ("nlp",), ("rules",)))
    registry.register(_make_tool("focused-a", ("nlp",), ("rules",)))
    registry.register(_make_tool("legacy"))

    ranked = rank_candidates(registry, CapabilityQuery(domains=("nlp",)))
    assert [c.tool.id for c in ranked] == ["focused-a", "focused-b", "general"]
    assert ranked[0].wanted == 1 and ranked[0].declared == 2
    assert ranked[2].wanted == 1 and ranked[2].declared == 5
    assert ranked[0].score == pytest.approx(0.5)
    assert ranked[2].score == pytest.approx(0.2)

    empty_ranked = rank_candidates(registry)
    assert all(c.score == 0.0 for c in empty_ranked)
    assert derive_candidate_score(0, 3) == 0.0
    assert derive_candidate_score(2, 0) == 0.0

    evidence = build_shortlist_evidence(registry, {"domains": ["nlp"]})
    dumped = evidence.model_dump()
    assert "level" not in dumped
    assert [entry["tool_id"] for entry in dumped["candidates"]] == [
        "focused-a",
        "focused-b",
        "general",
    ]
    for entry in dumped["candidates"]:
        assert "score" not in entry
        assert isinstance(entry["wanted"], int)
        assert isinstance(entry["declared"], int)

    # Cross-language byte-for-byte canonical JSON parity with TypeScript
    speech_reg = ToolCapabilityRegistry()
    speech_reg.register(_make_tool("asr-dl", ("speech",), ("dl",)))
    speech_reg.register(_make_tool("asr-rules", ("speech",), ("rules",)))
    speech_evidence = build_shortlist_evidence(speech_reg, {"domains": ["speech"]})
    assert speech_evidence.candidates[0].score == pytest.approx(0.5)
    assert speech_evidence.candidates[1].score == pytest.approx(1 / 3)
    assert canonical_shortlist_json(speech_evidence) == (
        '{"candidates":['
        '{"declared":2,"domains":["speech"],"methods":["rules"],"tool_id":"asr-rules","wanted":1},'
        '{"declared":3,"domains":["speech"],"methods":["dl"],"tool_id":"asr-dl","wanted":1}'
        '],"query":{"domains":["speech"],"methods":[]}}'
    )

    # Non-ASCII Arabic + Emoji + supplementary plane vs U+FF01 code-point parity with TS
    unicode_reg = ToolCapabilityRegistry()
    unicode_reg.register(_make_tool("محلل-نصوص-🧪", ("nlp",), ("dl",)))
    unicode_reg.register(_make_tool("أداة-تلخيص-🤖", ("nlp",), ("rules",)))
    unicode_reg.register(_make_tool("！-bmp-high", ("nlp",), ("rules",)))
    unicode_reg.register(_make_tool("🤖-bot", ("nlp",), ("rules",)))
    unicode_evidence = build_shortlist_evidence(unicode_reg, {"domains": ["nlp"]})
    unicode_json = canonical_shortlist_json(unicode_evidence)
    assert "\\u" not in unicode_json
    assert unicode_json == (
        '{"candidates":['
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"أداة-تلخيص-🤖","wanted":1},'
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"！-bmp-high","wanted":1},'
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"🤖-bot","wanted":1},'
        '{"declared":3,"domains":["nlp"],"methods":["dl"],"tool_id":"محلل-نصوص-🧪","wanted":1}'
        '],"query":{"domains":["nlp"],"methods":[]}}'
    )


def test_single_source_conformance_and_canonical_docs() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    spec = json.loads(
        (repo_root / "protocol" / "capability-taxonomy.json").read_text(encoding="utf-8")
    )
    assert spec["schema_version"] == "1.0.0"
    assert list(DOMAINS) == spec["domains"]
    assert list(METHODS) == spec["methods"]
    assert dict(METHOD_PARENT) == spec["method_parent"]
    assert {k: asdict(v) for k, v in LEVELS.items()} == spec["levels"]

    adr_path = repo_root / spec["adr"]
    ref_path = repo_root / spec["reference_doc"]
    assert adr_path.is_file()
    assert ref_path.is_file()
    assert "- **Status:** Proposed" in adr_path.read_text(encoding="utf-8")
    assert not (repo_root / "projects/ai.2027/docs/0007-capability-taxonomy.md").exists()
    assert not (repo_root / "projects/ai.2027/docs/ai-taxonomy.md").exists()


def test_runtime_core_tool_decorator_and_builtin_catalog_integration() -> None:
    @tool(capabilities={"domains": ["code", "nlp"], "methods": ["rules"]})
    def summarize_diff(diff_text: str) -> str:
        """Summarize a unified git diff deterministically."""
        return diff_text.splitlines()[0] if diff_text else ""

    assert summarize_diff.schema["capabilities"] == {
        "domains": ["code", "nlp"],
        "methods": ["rules"],
    }

    cap_tool = CapabilityTool.from_decorated(summarize_diff)
    registry = ToolCapabilityRegistry()
    registry.register(cap_tool)
    ranked = rank_candidates(registry, {"domains": ["code"], "methods": ["rules"]})
    assert len(ranked) == 1
    assert ranked[0].tool.id == "summarize_diff"
    assert ranked[0].score == pytest.approx(2 / 3)
    assert ranked[0].tool.execute("line1\nline2") == "line1"

    @tool
    def plain_tool(x: int) -> int:
        """Plain tool with override capabilities at registration."""
        return x + 1

    overridden = CapabilityTool.from_decorated(
        plain_tool,
        capabilities=ToolCapabilities(domains=("data",), methods=("rules",)),
    )
    assert overridden.capabilities is not None
    assert overridden.capabilities.domains == ("data",)

    with pytest.raises(InvalidToolError, match="does not carry"):
        CapabilityTool.from_decorated(lambda x: x)

    with pytest.raises(ValueError, match="must not declare 'level'"):

        @tool(capabilities={"domains": ["nlp"], "level": "agi"})
        def illegal_agi_tool(text: str) -> str:
            """Should fail closed."""
            return text

    @tool(capabilities=ToolCapabilities(domains=("speech",), methods=("dl",)))
    def transcribe_clip(path: str) -> str:
        """Transcribe an audio clip."""
        return path

    assert transcribe_clip.schema["capabilities"] == {
        "domains": ["speech"],
        "methods": ["dl"],
    }

    bad_cases: tuple[dict[str, object], ...] = (
        {"domains": ["nlp"], "extra": True},
        {"domains": "nlp"},
        {"domains": []},
        {"domains": ["quantum"]},
        {"domains": ["nlp"], "methods": "dl"},
        {"domains": ["nlp"], "methods": ["magic"]},
    )
    for bad_caps in bad_cases:
        with pytest.raises(ValueError):
            tool(lambda x: x, name="tmp", capabilities=bad_caps)

    builtin_registry = build_builtin_capability_registry()
    assert len(builtin_registry.list()) >= 18
    code_ranked = rank_candidates(
        builtin_registry,
        CapabilityQuery(domains=("code",), methods=("rules",)),
    )
    assert code_ranked[0].tool.id in {
        "repo.audit",
        "sandbox.edit_file",
        "sandbox.run_tests",
        "workspace.git_diff",
    }
    assert code_ranked[0].score == pytest.approx(1.0)
    with pytest.raises(RuntimeError, match="Orchestrator / SandboxToolRuntime"):
        code_ranked[0].tool.execute()
