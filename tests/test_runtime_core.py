#!/usr/bin/env python3
"""Dependency-free stdlib tests for the 5-primitive + async Python runtime core.

Runs with the Python standard library only (``python -m unittest``) across the
3.10+ CI matrix without installing ``python-2027``'s third-party dependencies.
Imports ``runtime_core`` directly as a standalone package so ``ai2027_protocol``'s
FastAPI/Pydantic root ``__init__.py`` is never triggered.
"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_PARENT = ROOT / "python-2027" / "src" / "ai2027_protocol"
if str(PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_PARENT))

import runtime_core as rc  # noqa: E402


class RuntimeCoreAstGateTests(unittest.TestCase):
    """Prove via AST that runtime_core imports stdlib + kernel2027 only."""

    def test_zero_third_party_imports_in_runtime_core(self) -> None:
        stdlib = set(sys.stdlib_module_names)
        allowed = stdlib | {"kernel2027"}
        pkg_dir = PACKAGE_PARENT / "runtime_core"
        scanned = sorted(pkg_dir.glob("*.py"))
        self.assertGreaterEqual(len(scanned), 4)
        for path in scanned:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(top, allowed, f"{path.name} imports {top}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    self.assertIn(top, allowed, f"{path.name} imports {top}")


class SyncPrimitivesTests(unittest.TestCase):
    """Verify the 5 synchronous runtime core primitives end-to-end."""

    def test_rule1_plugin_registry_descriptor_and_proxy(self) -> None:
        with rc.isolated_skill_registry(clear=True):

            class Summarize(rc.Skill, name="summarize"):
                limit = rc.ValidatedField(int, default=100, min_value=1)

                def run(self, x: object) -> str:
                    return str(x)[: self.limit]

            self.assertIs(rc.Skill.registry["summarize"], Summarize)
            skill = Summarize()
            self.assertIsInstance(skill, rc.SkillProtocol)
            self.assertEqual(skill("hello" * 30), ("hello" * 30)[:100])

            proxy = rc.SkillProxy()
            self.assertEqual(proxy.summarize("abcdef"), "abcdef")

            with self.assertRaises(rc.SkillValidationError):
                skill.limit = 0

    def test_rule2_step_pipe_and_generator_stream(self) -> None:
        clean = rc.Step(str.strip) | rc.Step(str.lower) | rc.Step(str.split)
        self.assertEqual(clean("  Hello World "), ["hello", "world"])
        items = list(clean.stream(["  One Two ", " Three  "]))
        self.assertEqual(items, [["one", "two"], ["three"]])

    def test_rule3_tool_schema_from_signature(self) -> None:
        @rc.tool
        def search(query: str, limit: int) -> str:
            """Search the web"""
            return f"{query}:{limit}"

        self.assertEqual(
            search.schema["params"],
            {"query": "str", "limit": "int"},
        )
        self.assertEqual(search.schema["name"], "search")
        self.assertEqual(search.schema["description"], "Search the web")
        params = search.schema["parameters"]
        assert isinstance(params, dict)
        self.assertEqual(params["required"], ["query", "limit"])

    def test_rule4_resilient_retry_and_fallback(self) -> None:
        calls = 0

        @rc.resilient(retries=3, fallback=lambda *a, **k: "fallback")
        def flaky(val: str) -> str:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise RuntimeError("transient")
            return f"ok:{val}"

        self.assertEqual(flaky("1"), "ok:1")
        self.assertEqual(calls, 3)

        @rc.resilient(retries=2, fallback=lambda x: f"recovered:{x}")
        def broken(x: str) -> str:
            raise ValueError("down")

        self.assertEqual(broken("job"), "recovered:job")

    def test_rule5_checkpoint_persists_across_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ckpt = Path(tmp) / "state.json"
            with self.assertRaises(RuntimeError):
                with rc.checkpoint(ckpt, {"cursor": 0}) as state:
                    state["cursor"] = 7
                    raise RuntimeError("boom")
            self.assertEqual(rc.load_checkpoint(ckpt), {"cursor": 7})


class AsyncLayerTests(unittest.TestCase):
    """Verify the non-blocking async layer (AsyncSkill, AsyncStep, acheckpoint)."""

    def test_async_pipeline_streaming_fanout_and_checkpoint(self) -> None:
        async def _scenario() -> None:
            with rc.isolated_async_skill_registry(clear=True):

                class Tag(rc.AsyncSkill, name="tag"):
                    async def run(self, payload: object) -> str:
                        await asyncio.sleep(0)
                        return f"<{payload}>"

                pipeline = rc.Step(str.strip) | rc.Step(str.lower) | Tag()
                self.assertEqual(await pipeline("  Agent "), "<agent>")

                streamed = [x async for x in pipeline.astream(["  A ", " B  "])]
                self.assertEqual(streamed, ["<a>", "<b>"])

                batch = await pipeline.map_concurrent([" X ", " Y ", " Z "], concurrency=2)
                self.assertEqual(batch, ["<x>", "<y>", "<z>"])

                branches = rc.fanout(str.lower, str.upper)
                self.assertEqual(await branches("Py"), ("py", "PY"))

            with tempfile.TemporaryDirectory() as tmp:
                ckpt = Path(tmp) / "async_state.json"
                rt = rc.AgentRuntimeCore(checkpoint_path=ckpt)
                result = await rt.arun_pipeline(
                    rc.AsyncStep(str.strip) | str.upper,
                    "  ready ",
                )
                self.assertEqual(result, "READY")
                self.assertEqual(rc.load_checkpoint(ckpt)["last_output"], "READY")

        asyncio.run(_scenario())

    def test_rule3b_tool_capability_taxonomy_ani_only(self) -> None:
        spec = json.loads(
            (ROOT / "protocol" / "capability-taxonomy.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            set(spec["domains"]),
            {"nlp", "cv", "speech", "robotics", "data", "code"},
        )
        self.assertEqual(set(spec["methods"]), {"rules", "ml", "dl", "rl"})
        self.assertTrue(spec["levels"]["ani"]["executable"])
        self.assertFalse(spec["levels"]["agi"]["executable"])
        self.assertFalse(spec["levels"]["asi"]["executable"])

        @rc.tool(capabilities={"domains": ["nlp", "code"], "methods": ["rules"]})
        def parse_header(line: str) -> str:
            """Extract markdown heading text."""
            return line.lstrip("# ").strip()

        self.assertEqual(
            parse_header.schema["capabilities"],
            {"domains": ["nlp", "code"], "methods": ["rules"]},
        )
        with self.assertRaises(rc.SkillValidationError):
            rc.tool(
                lambda s: s,
                name="illegal_agi",
                capabilities={"domains": ["nlp"], "level": "agi"},
            )


if __name__ == "__main__":
    unittest.main()
