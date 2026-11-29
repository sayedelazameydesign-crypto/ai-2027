"""Tests and Hypothesis properties for ai2027_protocol.runtime_core (sync + async)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ai2027_protocol import (
    RUNTIME_CORE_MANIFEST,
    AgentRuntimeCore,
    AsyncSkill,
    AsyncSkillProtocol,
    AsyncSkillProxy,
    AsyncStep,
    DuplicateSkillError,
    PluginDiscoveryError,
    Skill,
    SkillProtocol,
    SkillProxy,
    SkillValidationError,
    Step,
    StepProtocol,
    ToolProtocol,
    ValidatedField,
    acheckpoint,
    aresilient,
    build_tool_schema,
    checkpoint,
    checkpoint_digest,
    discover_plugins,
    fanout,
    isolated_async_skill_registry,
    isolated_skill_registry,
    load_checkpoint,
    resilient,
    to_llm_tool,
    tool,
)

# ── Rule 1: Skill Registry, Descriptors, Proxy & AST/Importlib Discovery ─────


def test_skill_auto_registration_and_protocols() -> None:
    with isolated_skill_registry(clear=True):

        class BaseTextSkill(Skill, abstract=True):
            pass

        class Summarize(BaseTextSkill, name="summarize"):
            max_chars = ValidatedField(int, default=10, min_value=1, max_value=500)

            def run(self, payload: object) -> object:
                return str(payload)[: self.max_chars]

        class Normalize(Skill):
            def run(self, payload: object) -> object:
                return str(payload).strip().lower()

        assert "basetextskill" not in Skill.registry
        assert Skill.registry["summarize"] is Summarize
        assert Skill.get("normalize") is Normalize
        assert Skill.names() == ("normalize", "summarize")

        instance = Skill.create("summarize")
        assert isinstance(instance, SkillProtocol)
        assert instance("Hello Python Runtime Core!") == "Hello Pyth"

        piped = Normalize() | Summarize()
        assert piped("   ABCDEFGHIJKLMNOP   ") == "abcdefghij"


def test_skill_validation_and_duplicate_guard() -> None:
    with isolated_skill_registry(clear=True):

        class First(Skill, name="alpha"):
            def run(self, payload: object) -> object:
                return payload

        with pytest.raises(DuplicateSkillError):

            class Second(Skill, name="alpha", overwrite=False):
                def run(self, payload: object) -> object:
                    return payload

        with pytest.raises(SkillValidationError):

            class Blank(Skill, name="   "):
                pass

        with pytest.raises(KeyError, match="Unknown skill"):
            Skill.get("missing")

        with pytest.raises(NotImplementedError):
            Skill().run("x")


def test_validated_field_descriptor_enforces_invariants() -> None:
    class Config:
        tag = ValidatedField(str, non_empty=True)
        limit = ValidatedField(int, default=5, min_value=1, max_value=10)
        even = ValidatedField(int, default=2, validator=lambda n: n % 2 == 0)

    assert isinstance(Config.tag, ValidatedField)
    cfg = Config()
    assert cfg.limit == 5
    with pytest.raises(AttributeError, match="tag"):
        _ = cfg.tag

    cfg.tag = "core"
    assert cfg.tag == "core"

    with pytest.raises(SkillValidationError, match="bool"):
        cfg.limit = True
    with pytest.raises(SkillValidationError, match="expected int"):
        cfg.limit = "5"  # type: ignore[assignment]
    with pytest.raises(SkillValidationError, match="empty"):
        cfg.tag = ""
    with pytest.raises(SkillValidationError, match="below minimum"):
        cfg.limit = 0
    with pytest.raises(SkillValidationError, match="exceeds maximum"):
        cfg.limit = 99
    with pytest.raises(SkillValidationError, match="custom validation"):
        cfg.even = 3


def test_skill_proxy_dynamic_getattr_and_sdk_delegation() -> None:
    class DummySdk:
        version = "2027.1"

        def ping(self, host: str) -> str:
            return f"pong:{host}"

    with isolated_skill_registry(clear=True):

        class Upper(Skill, name="upper"):
            def run(self, payload: object) -> object:
                return str(payload).upper()

        proxy = SkillProxy(target=DummySdk())
        assert proxy.upper("magic") == "MAGIC"
        assert proxy.ping("edge") == "pong:edge"
        assert proxy.version() == "2027.1"

        with pytest.raises(AttributeError):
            _ = proxy._private
        with pytest.raises(AttributeError, match="unknown_skill"):
            _ = proxy.unknown_skill


def test_discover_plugins_via_ast_and_importlib(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "_ignored.py").write_text(
        "from ai2027_protocol.runtime_core import Skill\nclass Hidden(Skill): pass\n",
        encoding="utf-8",
    )
    (plugin_dir / "constants_only.py").write_text("X = 42\n", encoding="utf-8")
    (plugin_dir / "reverse_skill.py").write_text(
        "from ai2027_protocol.runtime_core import Skill\n"
        "class Reverse(Skill, name='reverse_text'):\n"
        "    def run(self, payload: object) -> str:\n"
        "        return str(payload)[::-1]\n",
        encoding="utf-8",
    )

    with isolated_skill_registry(clear=True):
        loaded = discover_plugins(plugin_dir)
        assert loaded == ("reverse_text",)
        assert Skill.create("reverse_text")("abc") == "cba"

    bad_dir = tmp_path / "bad_plugins"
    bad_dir.mkdir()
    (bad_dir / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(PluginDiscoveryError, match="Invalid syntax"):
        discover_plugins(bad_dir)

    with pytest.raises(PluginDiscoveryError, match="does not exist"):
        discover_plugins(tmp_path / "nope")

    link_dir = tmp_path / "symlink_dir"
    link_dir.symlink_to(plugin_dir)
    with pytest.raises(PluginDiscoveryError, match="symlinked plugin directory"):
        discover_plugins(link_dir)

    file_link_dir = tmp_path / "file_link_dir"
    file_link_dir.mkdir()
    (file_link_dir / "linked.py").symlink_to(plugin_dir / "reverse_skill.py")
    with pytest.raises(PluginDiscoveryError, match="symlinked plugin file"):
        discover_plugins(file_link_dir)


# ── Rule 2: Step Pipe Protocol & Streaming Generators ────────────────────────


def test_step_pipe_composition_and_streaming() -> None:
    clean = Step(str.strip) | Step(str.lower) | Step(str.split)
    assert isinstance(clean, StepProtocol)
    assert len(clean.steps) == 3
    assert "Step(" in repr(clean)
    assert clean("  Hello World ") == ["hello", "world"]

    left_piped = str.strip | Step(str.upper)
    assert left_piped("  hi ") == "HI"

    nested = Step(clean)
    assert len(nested.steps) == 3

    def _source() -> list[str]:
        return ["  One Two ", " Three Four  "]

    streamed = clean.stream(iter(_source()))
    assert next(streamed) == ["one", "two"]
    assert next(streamed) == ["three", "four"]

    bad_callable: object = 123
    with pytest.raises(TypeError):
        Step(bad_callable)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        _ = Step(str.strip) | bad_callable  # type: ignore[operator]
    with pytest.raises(TypeError):
        _ = bad_callable | Step(str.strip)  # type: ignore[operator]


@given(st.integers(min_value=-10_000, max_value=10_000))
def test_step_pipe_associativity_law(value: int) -> None:
    f: Step[int, int] = Step(lambda x: x + 3)
    g: Step[int, int] = Step(lambda x: x * 2)
    h: Step[int, int] = Step(lambda x: x - 5)
    assert ((f | g) | h)(value) == (f | (g | h))(value) == ((value + 3) * 2) - 5


# ── Rule 3: @tool Introspection -> JSON Schema ───────────────────────────────


def test_tool_schema_introspection_and_llm_descriptor() -> None:
    from typing import Literal

    @tool
    def search(query: str, limit: int) -> str:
        """Search the web."""
        return f"{query}:{limit}"

    assert isinstance(search, ToolProtocol)
    assert search.schema["name"] == "search"
    assert search.schema["description"] == "Search the web."
    assert search.schema["params"] == {"query": "str", "limit": "int"}
    assert search.schema["parameters"] == {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
        },
        "required": ["query", "limit"],
        "additionalProperties": False,
    }
    assert search("python", 3) == "python:3"

    @tool(name="catalog.filter", description="Filter records.")
    def filter_items(
        tags: list[str],
        meta: dict[str, str],
        mode: Literal["fast", "deep"] = "fast",
        score: float = 0.5,
        active: bool = True,
        cursor: str | None = None,
        raw_tuple: tuple[int, ...] = (),
        generic_obj: object = None,
        *args: object,
        **kwargs: object,
    ) -> int:
        return len(tags)

    params = filter_items.schema["parameters"]
    assert isinstance(params, dict)
    assert params["required"] == ["tags", "meta"]
    props = params["properties"]
    assert isinstance(props, dict)
    assert props["tags"] == {"type": "array", "items": {"type": "string"}}
    assert props["meta"] == {"type": "object"}
    assert props["mode"] == {"enum": ["fast", "deep"], "default": "fast"}
    assert props["score"] == {"type": "number", "default": 0.5}
    assert props["active"] == {"type": "boolean", "default": True}
    assert props["cursor"] == {"type": ["string", "null"], "default": None}
    assert props["raw_tuple"] == {"type": "array", "items": {"type": "integer"}}
    assert props["generic_obj"] == {"default": None}

    llm_entry = to_llm_tool(search)
    assert llm_entry["type"] == "function"
    plain_entry = to_llm_tool(lambda x: x)
    assert plain_entry["type"] == "function"

    from typing import Optional, Union

    class _BoundToolHost:
        def action(
            self,
            token: int | str,
            unique_ids: set[str],
            legacy_opt: Optional[int] = None,  # noqa: UP045
            legacy_union: Union[int, float] = 1,  # noqa: UP007
            plain_list: tuple[str, ...] = (),
        ) -> str:
            return str(token)

    method_schema = build_tool_schema(_BoundToolHost.action)
    method_params = method_schema["parameters"]
    assert isinstance(method_params, dict)
    assert "self" not in method_schema["params"]  # type: ignore[operator]
    mprops = method_params["properties"]
    assert isinstance(mprops, dict)
    assert mprops["token"] == {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    assert mprops["unique_ids"] == {"type": "array", "items": {"type": "string"}}
    assert mprops["legacy_opt"] == {"type": ["integer", "null"], "default": None}
    assert mprops["legacy_union"] == {
        "anyOf": [{"type": "integer"}, {"type": "number"}],
        "default": 1,
    }
    assert mprops["plain_list"] == {"type": "array", "items": {"type": "string"}}

    with pytest.raises(SkillValidationError):
        build_tool_schema(search, name="   ")


# ── Rule 4: @resilient Sync Retry, Backoff & Fallback ────────────────────────


def test_resilient_sync_retries_fallback_and_reraise() -> None:
    attempts: list[int] = []

    @resilient(retries=3, on_retry=lambda n, _e: attempts.append(n))
    @tool
    def flaky(value: int) -> int:
        """Compute double."""
        if len(attempts) < 2:
            raise RuntimeError("temporary glitch")
        return value * 2

    assert flaky(21) == 42
    assert attempts == [1, 2]
    assert flaky.schema["name"] == "flaky"  # type: ignore[attr-defined]

    @resilient(retries=2, fallback=lambda x: f"fallback:{x}", base_delay_s=0.001, max_delay_s=0.002)
    def always_bad(x: str) -> str:
        raise ValueError("boom")

    assert always_bad("ok") == "fallback:ok"

    @resilient(retries=2, fallback="static-default")
    def static_bad() -> str:
        raise ValueError("boom")

    assert static_bad() == "static-default"

    @resilient(retries=1)
    def none_bad() -> str | None:
        raise ValueError("boom")

    assert none_bad() is None

    @resilient(retries=2, reraise=True)
    def must_raise() -> None:
        raise LookupError("fatal missing key")

    with pytest.raises(LookupError, match="fatal missing key"):
        must_raise()

    from kernel2027 import KernelError

    with pytest.raises(KernelError):
        resilient(retries=0)


# ── Rule 5: Atomic Checkpoint Context Manager ────────────────────────────────


def test_checkpoint_persists_on_success_and_crash_atomically(tmp_path: Path) -> None:
    ckpt_file = tmp_path / "nested" / "session.json"

    with pytest.raises(RuntimeError, match="session crashed"):
        with checkpoint(ckpt_file, {"step": 1, "items": ["a"]}) as state:
            state["step"] = 2
            state["items"] = ["a", "b"]
            raise RuntimeError("session crashed")

    recovered = load_checkpoint(ckpt_file)
    assert recovered == {"items": ["a", "b"], "step": 2}
    assert len(checkpoint_digest(ckpt_file)) == 64

    with checkpoint(ckpt_file) as auto_loaded:
        assert auto_loaded["step"] == 2
        auto_loaded["step"] = 3

    with checkpoint(ckpt_file, {"default_key": True, "step": 0}, load_existing=True) as merged:
        assert merged == {"default_key": True, "items": ["a", "b"], "step": 3}

    # Non-serializable state must NOT corrupt the existing checkpoint or leave .tmp files.
    before_digest = checkpoint_digest(ckpt_file)
    with pytest.raises(TypeError):
        with checkpoint(ckpt_file, {"bad": object()}):
            pass
    assert checkpoint_digest(ckpt_file) == before_digest
    assert list(ckpt_file.parent.glob("*.tmp")) == []

    bad_json = tmp_path / "array.json"
    bad_json.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(SkillValidationError, match="JSON object"):
        load_checkpoint(bad_json)


# ── Async Layer: AsyncSkill, AsyncStep, TaskGroup, aresilient, acheckpoint ───


async def test_async_skill_registry_and_proxy() -> None:
    with isolated_skill_registry(clear=True), isolated_async_skill_registry(clear=True):

        class AbstractAsync(AsyncSkill, abstract=True):
            pass

        class AsyncEcho(AbstractAsync, name="aecho"):
            async def run(self, payload: object) -> object:
                await asyncio.sleep(0)
                return f"async:{payload}"

        class SyncTrim(Skill, name="trim"):
            def run(self, payload: object) -> object:
                return str(payload).strip()

        assert "abstractasync" not in AsyncSkill.registry
        assert AsyncSkill.names() == ("aecho",)
        inst = AsyncSkill.create("aecho")
        assert isinstance(inst, AsyncSkillProtocol)
        assert await inst("ok") == "async:ok"

        proxy = AsyncSkillProxy()
        assert await proxy.aecho("hi") == "async:hi"
        assert await proxy.trim("  padded ") == "padded"

        with pytest.raises(AttributeError):
            _ = proxy._hidden
        with pytest.raises(AttributeError, match="missing"):
            _ = proxy.missing

        with pytest.raises(DuplicateSkillError):

            class Dup(AsyncSkill, name="aecho", overwrite=False):
                pass

        with pytest.raises(SkillValidationError):

            class EmptyAsync(AsyncSkill, name=""):
                pass

        with pytest.raises(KeyError):
            AsyncSkill.get("absent")

        with pytest.raises(NotImplementedError):
            await AsyncSkill().run("x")


async def test_async_step_composition_streaming_taskgroup_and_fanout() -> None:
    async def async_exclaim(words: list[str]) -> list[str]:
        await asyncio.sleep(0)
        return [f"{w}!" for w in words]

    # Step | async_fn and Step | AsyncStep both promote cleanly to AsyncStep!
    promoted = Step(str.strip) | Step(str.lower) | Step(str.split) | async_exclaim
    assert isinstance(promoted, AsyncStep)
    assert "AsyncStep(" in repr(promoted)
    assert await promoted("  Hello Async ") == ["hello!", "async!"]

    with isolated_async_skill_registry(clear=True):

        class TagSkill(AsyncSkill, name="tag"):
            async def run(self, payload: object) -> object:
                await asyncio.sleep(0)
                return f"[{payload}]"

        skill_pipe = Step(str.strip) | TagSkill() | (lambda v: str(v).upper())
        assert await skill_pipe("  core ") == "[CORE]"
        left_async = str.strip | AsyncStep(TagSkill())
        assert await left_async("  left ") == "[left]"

    async def _async_gen() -> AsyncIterator[str]:
        for chunk in ("  first ", " second  "):
            await asyncio.sleep(0)
            yield chunk

    from_async = [item async for item in promoted.astream(_async_gen())]
    assert from_async == [["first!"], ["second!"]]
    from_sync = [item async for item in promoted.astream(["  third "])]
    assert from_sync == [["third!"]]

    active = 0
    peak = 0

    async def _bounded_worker(x: int) -> int:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.005)
        active -= 1
        return x * 10

    step_num = AsyncStep(_bounded_worker)
    batch = await step_num.map_concurrent([1, 2, 3, 4, 5, 6], concurrency=2)
    assert batch == [10, 20, 30, 40, 50, 60]
    assert 1 <= peak <= 2
    assert await step_num.map_concurrent([]) == []

    with pytest.raises(ValueError, match="concurrency"):
        await step_num.map_concurrent([1], concurrency=0)

    def _str_len(s: str) -> int:
        return len(s)

    parallel = fanout(str.lower, str.upper, AsyncStep(_str_len))
    assert await parallel("AbC") == ("abc", "ABC", 3)

    bad_async: object = 123
    with pytest.raises(ValueError, match="at least one"):
        fanout()
    with pytest.raises(TypeError):
        fanout(bad_async)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        AsyncStep(bad_async)  # type: ignore[call-overload]
    with pytest.raises(TypeError):
        _ = AsyncStep(str.strip) | bad_async  # type: ignore[operator]
    with pytest.raises(TypeError):
        _ = bad_async | AsyncStep(str.strip)  # type: ignore[operator]


async def test_aresilient_and_acheckpoint_and_runtime_facade(tmp_path: Path) -> None:
    tries = 0

    async def _async_fallback(x: int) -> int:
        await asyncio.sleep(0)
        return -x

    @aresilient(retries=2, fallback=_async_fallback, base_delay_s=0.001, max_delay_s=0.002)
    async def unstable(x: int) -> int:
        nonlocal tries
        tries += 1
        raise TimeoutError("upstream timeout")

    assert await unstable(7) == -7
    assert tries == 2

    @aresilient(retries=1, fallback="async-static")
    async def unstable_static() -> str:
        raise TimeoutError("down")

    assert await unstable_static() == "async-static"

    @aresilient(retries=1)
    async def unstable_none() -> str | None:
        raise TimeoutError("down")

    assert await unstable_none() is None

    @aresilient(retries=1, reraise=True)
    async def unstable_reraise() -> str:
        raise KeyError("fatal-async")

    with pytest.raises(KeyError, match="fatal-async"):
        await unstable_reraise()

    ckpt = tmp_path / "async_ckpt.json"
    with pytest.raises(RuntimeError, match="boom"):
        async with acheckpoint(ckpt, {"phase": "init"}) as st:
            st["phase"] = "streamed"
            raise RuntimeError("boom")

    async with acheckpoint(ckpt) as recovered:
        assert recovered["phase"] == "streamed"
        recovered["phase"] = "done"

    async with acheckpoint(ckpt, {"seed": 1}, load_existing=True) as merged:
        assert merged == {"phase": "done", "seed": 1}

    # End-to-end AgentRuntimeCore facade
    assert set(RUNTIME_CORE_MANIFEST["core"]) == {
        "discovery",
        "composition",
        "interface",
        "reliability",
        "contracts",
        "async",
    }

    runtime_ckpt = tmp_path / "runtime.json"
    rt = AgentRuntimeCore(checkpoint_path=runtime_ckpt)

    def add_one(n: int) -> int:
        """Increment integer."""
        return n + 1

    async def mul_two(n: int) -> int:
        """Multiply integer by two."""
        await asyncio.sleep(0)
        return n * 2

    rt.register_tool(add_one)
    rt.register_tool(mul_two)
    assert [s["name"] for s in rt.tool_schemas()] == ["add_one", "mul_two"]
    assert len(rt.llm_tools()) == 2
    assert rt.call_tool("add_one", 4) == 5
    assert await rt.acall_tool("add_one", 4) == 5
    assert await rt.acall_tool("mul_two", 4) == 8

    with pytest.raises(KeyError):
        rt.call_tool("missing")
    with pytest.raises(KeyError):
        await rt.acall_tool("missing")

    assert rt.run_pipeline(add_one, 9) == 10
    assert load_checkpoint(runtime_ckpt)["last_output"] == 10
    assert await rt.arun_pipeline(Step(add_one) | mul_two, 9) == 20
    assert load_checkpoint(runtime_ckpt)["last_output"] == 20

    stateless_rt = AgentRuntimeCore()
    assert stateless_rt.run_pipeline(add_one, 1) == 2
    assert await stateless_rt.arun_pipeline(mul_two, 3) == 6
