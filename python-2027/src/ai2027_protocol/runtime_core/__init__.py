"""Unified 5-primitive + async Python Agent Runtime Core package.

Combines the five foundational Python runtime primitives (auto-registering
``__init_subclass__`` skills, ``__or__`` composable steps, ``inspect``-driven
``@tool`` JSON schemas, ``kernel2027``-backed ``@resilient`` retry/fallback, and
atomic ``checkpoint`` context managers) with a full non-blocking ``async`` and
streaming layer (``AsyncSkill``, ``AsyncStep``, ``astream``, ``TaskGroup``
concurrency, and ``acheckpoint``).
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, ParamSpec, TypeVar, overload

if TYPE_CHECKING:
    from ..proof_contracts import GoalVerifierKind, ProofCarryingAction
    from ..proof_executor import ProofCarryingExecutor, ProofStepSpec

from .async_core import (
    AsyncSkill,
    AsyncSkillProtocol,
    AsyncSkillProxy,
    AsyncStep,
    acheckpoint,
    aresilient,
    fanout,
    isolated_async_skill_registry,
)
from .core import (
    DecoratedTool,
    DuplicateSkillError,
    PluginDiscoveryError,
    Skill,
    SkillProtocol,
    SkillProxy,
    SkillValidationError,
    StateDict,
    Step,
    StepProtocol,
    ToolProtocol,
    ToolSchema,
    ValidatedField,
    discover_plugins,
    isolated_skill_registry,
)
from .schema_resilience import (
    build_tool_schema,
    checkpoint,
    checkpoint_digest,
    load_checkpoint,
    resilient,
    to_llm_tool,
    tool,
    write_checkpoint_atomic,
)

_InT = TypeVar("_InT")
_OutT = TypeVar("_OutT")
_P = ParamSpec("_P")
_R = TypeVar("_R")

#: Canonical architectural manifest mapping the 5 core primitives + async layer.
RUNTIME_CORE_MANIFEST: dict[str, dict[str, str]] = {
    "core": {
        "discovery": "__init_subclass__ registry",
        "composition": "__or__ pipe",
        "interface": "tool decorator -> JSON schema",
        "reliability": "resilient + checkpoint",
        "contracts": "typing.Protocol",
        "async": "AsyncSkill + AsyncStep + astream + TaskGroup + acheckpoint",
    }
}


class AgentRuntimeCore:
    """Compact runtime facade composing discovery, pipes, tool schemas, and checkpoints."""

    def __init__(self, *, checkpoint_path: str | Path | None = None) -> None:
        """Initialize the runtime with dynamic skill proxies and an optional checkpoint file."""
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None
        self.skills = SkillProxy()
        self.async_skills = AsyncSkillProxy()
        self._tools: dict[str, Callable[..., object]] = {}

    def register_tool(  # noqa: UP047
        self,
        fn: Callable[_P, _R],
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> DecoratedTool[_P, _R]:
        """Decorate ``fn`` with ``@tool`` if needed and register it in this runtime."""
        decorated: DecoratedTool[_P, _R] = tool(fn, name=name, description=description)
        tool_name = str(decorated.schema.get("name", fn.__name__))
        self._tools[tool_name] = decorated
        return decorated

    def tool_schemas(self) -> list[ToolSchema]:
        """Return deterministic introspected schemas for all registered tools."""
        return [
            getattr(self._tools[key], "schema", build_tool_schema(self._tools[key]))
            for key in sorted(self._tools)
        ]

    def llm_tools(self) -> list[dict[str, object]]:
        """Return OpenAI/MCP-compatible ``type=function`` descriptors for registered tools."""
        return [to_llm_tool(self._tools[key]) for key in sorted(self._tools)]

    def call_tool(self, name: str, *args: object, **kwargs: object) -> object:
        """Invoke a registered synchronous tool by ``name``."""
        if name not in self._tools:
            raise KeyError(f"Unknown tool {name!r}; registered: {sorted(self._tools)}")
        return self._tools[name](*args, **kwargs)

    async def acall_tool(self, name: str, *args: object, **kwargs: object) -> object:
        """Invoke a registered sync or async tool by ``name`` and await if needed."""
        if name not in self._tools:
            raise KeyError(f"Unknown tool {name!r}; registered: {sorted(self._tools)}")
        fn = self._tools[name]
        outcome = fn(*args, **kwargs)
        if inspect.isawaitable(outcome):
            return await outcome
        return outcome

    def run_pipeline(
        self,
        pipeline: Step[_InT, _OutT] | Callable[[_InT], _OutT],
        payload: _InT,
        *,
        checkpoint_path: str | Path | None = None,
    ) -> _OutT:
        """Execute ``pipeline(payload)`` synchronously, persisting checkpoint evidence."""
        step = pipeline if isinstance(pipeline, Step) else Step(pipeline)
        target = Path(checkpoint_path) if checkpoint_path is not None else self.checkpoint_path
        if target is None:
            return step(payload)
        with checkpoint(target, load_existing=False) as state:
            runs = state.get("runs", 0)
            state["runs"] = (runs if isinstance(runs, int) else 0) + 1
            state["status"] = "failed"
            result = step(payload)
            state["status"] = "completed"
            state["last_output"] = result
            return result

    @overload
    async def arun_pipeline(  # noqa: UP047
        self,
        pipeline: AsyncStep[_InT, _OutT] | Callable[[_InT], Awaitable[_OutT]],
        payload: _InT,
        *,
        checkpoint_path: str | Path | None = None,
    ) -> _OutT: ...

    @overload
    async def arun_pipeline(  # noqa: UP047
        self,
        pipeline: Step[_InT, _OutT] | Callable[[_InT], _OutT],
        payload: _InT,
        *,
        checkpoint_path: str | Path | None = None,
    ) -> _OutT: ...

    async def arun_pipeline(  # noqa: UP047
        self,
        pipeline: (
            AsyncStep[_InT, _OutT]
            | Step[_InT, _OutT]
            | Callable[[_InT], Awaitable[_OutT]]
            | Callable[[_InT], _OutT]
        ),
        payload: _InT,
        *,
        checkpoint_path: str | Path | None = None,
    ) -> _OutT:
        """Execute ``pipeline(payload)`` asynchronously with atomic checkpointing."""
        step: AsyncStep[_InT, _OutT] = (
            pipeline if isinstance(pipeline, AsyncStep) else AsyncStep(pipeline)
        )
        target = Path(checkpoint_path) if checkpoint_path is not None else self.checkpoint_path
        if target is None:
            return await step(payload)
        async with acheckpoint(target, load_existing=False) as state:
            runs = state.get("runs", 0)
            state["runs"] = (runs if isinstance(runs, int) else 0) + 1
            state["status"] = "failed"
            result = await step(payload)
            state["status"] = "completed"
            state["last_output"] = result
            return result

    def run_proof_carrying(
        self,
        *,
        action_id: str,
        goal_id: str,
        user_instruction: str,
        initial_state: Mapping[str, object],
        steps: Sequence[ProofStepSpec],
        declared_mutated_keys: Sequence[str],
        granted_capabilities: Sequence[str],
        postconditions: Sequence[tuple[str, Callable[[Mapping[str, object]], bool]]],
        acceptance_oracles: Sequence[
            tuple[str, GoalVerifierKind, Callable[[Mapping[str, object], object], bool]]
        ],
        executor: ProofCarryingExecutor | None = None,
    ) -> ProofCarryingAction[object]:
        """Execute a capability-bounded plan via :class:`ProofCarryingExecutor` (ADR-0009)."""
        from ..proof_executor import ProofCarryingExecutor as _Executor

        runner = executor or _Executor()
        return runner.execute(
            action_id=action_id,
            goal_id=goal_id,
            user_instruction=user_instruction,
            initial_state=initial_state,
            steps=steps,
            declared_mutated_keys=declared_mutated_keys,
            granted_capabilities=granted_capabilities,
            postconditions=postconditions,
            acceptance_oracles=acceptance_oracles,
        )


__all__ = [
    "RUNTIME_CORE_MANIFEST",
    "AgentRuntimeCore",
    "AsyncSkill",
    "AsyncSkillProtocol",
    "AsyncSkillProxy",
    "AsyncStep",
    "DecoratedTool",
    "DuplicateSkillError",
    "PluginDiscoveryError",
    "Skill",
    "SkillProtocol",
    "SkillProxy",
    "SkillValidationError",
    "StateDict",
    "Step",
    "StepProtocol",
    "ToolProtocol",
    "ToolSchema",
    "ValidatedField",
    "acheckpoint",
    "aresilient",
    "build_tool_schema",
    "checkpoint",
    "checkpoint_digest",
    "discover_plugins",
    "fanout",
    "isolated_async_skill_registry",
    "isolated_skill_registry",
    "load_checkpoint",
    "resilient",
    "to_llm_tool",
    "tool",
    "write_checkpoint_atomic",
]
