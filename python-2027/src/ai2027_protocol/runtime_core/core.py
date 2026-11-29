"""Contracts, descriptors, plugin registry, and pipe composition for runtime_core.

The measured problem
--------------------
Agent runtimes repeatedly re-invent five glue mechanisms ad hoc:

1. manual ``dict`` tables to register skills (easy to forget an entry);
2. deeply nested function calls instead of composable step pipelines;
3. hand-written JSON tool schemas that drift from Python function signatures;
4. naive ``except Exception: pass`` retry loops that hide failures or duplicate
   backoff math across engines;
5. ``open(path, "w")`` state dumps that truncate existing checkpoints to zero
   bytes when a process crashes mid-write.

What this module provides
-------------------------
Rules 1 and 2 plus the structural ``typing.Protocol`` contracts and smart
descriptors (Rules 3, 4, and 5 live alongside in :mod:`.schema_resilience`):

* **Contracts** — runtime-checkable :class:`typing.Protocol` interfaces
  (:class:`SkillProtocol`, :class:`StepProtocol`, :class:`ToolProtocol`).
* **Descriptors** — :class:`ValidatedField` (``__set_name__``, ``__get__``,
  ``__set__``) enforcing fail-closed type and range invariants.
* **Discovery (Rule 1)** — :class:`Skill` (``__init_subclass__`` registry),
  :class:`SkillProxy` (``__getattr__`` dynamic dispatch), and
  :func:`discover_plugins` (``ast`` pre-check + ``importlib`` loader).
* **Composition (Rule 2)** — :class:`Step` (``__call__``, ``__or__``,
  ``__ror__``, and lazy generator streaming via :meth:`Step.stream`).
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import inspect
import sys
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Generic,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
    overload,
    runtime_checkable,
)

if TYPE_CHECKING:
    from .async_core import AsyncStep


def _ensure_kernel_on_path() -> None:
    """Make sibling ``kernel2027`` importable when running from a bare checkout."""
    if importlib.util.find_spec("kernel2027") is not None:
        return
    sibling = Path(__file__).resolve().parents[4] / "kernel-2027"  # pragma: no cover
    if (sibling / "kernel2027" / "__init__.py").is_file():  # pragma: no cover
        entry = str(sibling)
        if entry not in sys.path:
            sys.path.insert(0, entry)


_ensure_kernel_on_path()

from kernel2027 import sha256_text  # noqa: E402

StateDict = dict[str, object]
ToolSchema = dict[str, object]

_InT = TypeVar("_InT")
_OutT = TypeVar("_OutT")
_NextT = TypeVar("_NextT")
_ValT = TypeVar("_ValT")
_InContra = TypeVar("_InContra", contravariant=True)
_OutCo = TypeVar("_OutCo", covariant=True)
_P = ParamSpec("_P")


class _UnsetType:
    """Sentinel distinguishing an omitted default from ``None``."""


_UNSET = _UnsetType()


class SkillValidationError(ValueError):
    """Raised when a skill name or descriptor field fails validation."""


class DuplicateSkillError(SkillValidationError):
    """Raised when registering an already-existing skill with ``overwrite=False``."""


class PluginDiscoveryError(RuntimeError):
    """Raised when plugin discovery encounters a symlink, traversal, or bad syntax."""


# ── Layer 4: Structural Contracts (typing.Protocol) ──────────────────────────


@runtime_checkable
class SkillProtocol(Protocol[_InContra, _OutCo]):
    """Structural contract satisfied by any object implementing ``run(payload)``."""

    def run(self, payload: _InContra) -> _OutCo:
        """Execute the skill on ``payload`` and return its output."""


@runtime_checkable
class StepProtocol(Protocol[_InContra, _OutCo]):
    """Structural contract for callable pipeline steps exposing flattened ``steps``."""

    @property
    def steps(self) -> tuple[Callable[[object], object], ...]:
        """Return the underlying pipeline stages."""

    def __call__(self, value: _InContra) -> _OutCo:
        """Transform ``value``."""


@runtime_checkable
class ToolProtocol(Protocol):
    """Structural contract for ``@tool``-decorated functions carrying ``.schema``."""

    schema: ToolSchema
    __name__: str


class DecoratedTool(Protocol[_P, _OutCo]):
    """Typed ``@tool`` callable preserving exact parameter/return types plus ``.schema``."""

    schema: ToolSchema
    __name__: str

    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _OutCo:
        """Invoke the decorated tool function."""


# ── Layer 1f: Descriptors (__set_name__, __get__, __set__) ───────────────────


class ValidatedField(Generic[_ValT]):  # noqa: UP046 - Python 3.10/3.11 runtime compatibility
    """Smart data descriptor enforcing type and value invariants on assignment."""

    def __init__(
        self,
        expected_type: type[_ValT],
        *,
        default: _ValT | _UnsetType = _UNSET,
        non_empty: bool = False,
        min_value: float | None = None,
        max_value: float | None = None,
        validator: Callable[[_ValT], bool] | None = None,
    ) -> None:
        """Configure field validation rules."""
        self.expected_type = expected_type
        self._default = default
        self.non_empty = non_empty
        self.min_value = min_value
        self.max_value = max_value
        self.validator = validator
        self.name = ""
        self._storage_key = ""

    def __set_name__(self, owner: type[object], name: str) -> None:
        """Bind the attribute name declared on ``owner``."""
        self.name = name
        self._storage_key = f"_vf_{name}"

    @overload
    def __get__(self, instance: None, owner: type[object]) -> ValidatedField[_ValT]: ...

    @overload
    def __get__(self, instance: object, owner: type[object] | None = None) -> _ValT: ...

    def __get__(
        self, instance: object | None, owner: type[object] | None = None
    ) -> ValidatedField[_ValT] | _ValT:
        """Return the descriptor on class access or the stored value on instances."""
        if instance is None:
            return self
        store = instance.__dict__
        if self._storage_key in store:
            return cast(_ValT, store[self._storage_key])
        if not isinstance(self._default, _UnsetType):
            return self._default
        raise AttributeError(f"Field {self.name!r} has not been set.")

    def __set__(self, instance: object, value: _ValT) -> None:
        """Validate ``value`` fail-closed before storing it on ``instance``."""
        if self.expected_type is int and isinstance(value, bool):
            raise SkillValidationError(f"Field {self.name!r} expected int, got bool.")
        if not isinstance(value, self.expected_type):
            raise SkillValidationError(
                f"Field {self.name!r} expected {self.expected_type.__name__}, "
                f"got {type(value).__name__}."
            )
        if self.non_empty and isinstance(value, (str, list, tuple, dict, set)) and len(value) == 0:
            raise SkillValidationError(f"Field {self.name!r} must not be empty.")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.min_value is not None and value < self.min_value:
                raise SkillValidationError(
                    f"Field {self.name!r}={value} is below minimum {self.min_value}."
                )
            if self.max_value is not None and value > self.max_value:
                raise SkillValidationError(
                    f"Field {self.name!r}={value} exceeds maximum {self.max_value}."
                )
        if self.validator is not None and not self.validator(value):
            raise SkillValidationError(f"Field {self.name!r} rejected custom validation.")
        instance.__dict__[self._storage_key] = value


# ── Rule 1: Plugin Registry (__init_subclass__ + __getattr__ + ast/importlib) ─


class Skill:
    """Base skill class that auto-registers concrete subclasses in ``Skill.registry``."""

    registry: ClassVar[dict[str, type[Skill]]] = {}
    skill_name: ClassVar[str] = ""

    def __init_subclass__(
        cls,
        name: str | None = None,
        *,
        abstract: bool = False,
        overwrite: bool = True,
        **kwargs: object,
    ) -> None:
        """Register every non-abstract subclass under its normalized skill name."""
        super().__init_subclass__(**kwargs)
        if abstract:
            cls.skill_name = ""
            return
        resolved = (name if name is not None else cls.__name__.lower()).strip()
        if not resolved:
            raise SkillValidationError(f"Skill {cls.__name__} resolved to an empty name.")
        if not overwrite and resolved in Skill.registry and Skill.registry[resolved] is not cls:
            raise DuplicateSkillError(f"Skill {resolved!r} is already registered.")
        cls.skill_name = resolved
        Skill.registry[resolved] = cls

    def run(self, payload: object) -> object:
        """Execute the skill; subclasses override this method."""
        raise NotImplementedError(f"{type(self).__name__}.run() is not implemented.")

    def __call__(self, payload: object) -> object:
        """Allow a skill instance to behave directly as a callable."""
        return self.run(payload)

    def __or__(self, other: Callable[[object], _NextT]) -> Step[object, _NextT]:  # noqa: UP047
        """Pipe this skill's output directly into ``other``."""
        return Step(self) | other

    @classmethod
    def get(cls, name: str) -> type[Skill]:
        """Look up a registered skill class by ``name`` or raise ``KeyError``."""
        if name not in cls.registry:
            available = ", ".join(sorted(cls.registry)) or "<none>"
            raise KeyError(f"Unknown skill {name!r}; registered: {available}")
        return cls.registry[name]

    @classmethod
    def create(cls, name: str, *args: object, **kwargs: object) -> Skill:
        """Instantiate a registered skill by ``name``."""
        skill_cls = cls.get(name)
        return skill_cls(*args, **kwargs)

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """Return sorted names of all currently registered synchronous skills."""
        return tuple(sorted(cls.registry))


@contextlib.contextmanager
def isolated_skill_registry(*, clear: bool = False) -> Iterator[dict[str, type[Skill]]]:
    """Snapshot and restore ``Skill.registry`` around a test or dynamic plugin load."""
    snapshot = dict(Skill.registry)
    if clear:
        Skill.registry.clear()
    try:
        yield Skill.registry
    finally:
        Skill.registry.clear()
        Skill.registry.update(snapshot)


class SkillProxy:
    """Dynamic attribute proxy (``__getattr__``) dispatching to registered skills or an SDK."""

    def __init__(
        self,
        registry: Mapping[str, type[Skill]] | None = None,
        *,
        target: object | None = None,
    ) -> None:
        """Wrap ``registry`` (defaults to ``Skill.registry``) and optional ``target``."""
        self._registry = registry if registry is not None else Skill.registry
        self._target = target

    def __getattr__(self, attr: str) -> Callable[..., object]:
        """Resolve ``attr`` dynamically as a skill runner or delegated target attribute."""
        if attr.startswith("_"):
            raise AttributeError(attr)
        if attr in self._registry:
            skill_instance = self._registry[attr]()
            return skill_instance
        if self._target is not None and hasattr(self._target, attr):
            resolved = getattr(self._target, attr)
            if callable(resolved):
                return cast(Callable[..., object], resolved)
            return lambda: resolved
        available = ", ".join(sorted(self._registry)) or "<none>"
        raise AttributeError(f"SkillProxy has no skill or attribute {attr!r} (known: {available}).")


def discover_plugins(directory: str | Path, *, prefix: str = "_ai2027_plugin_") -> tuple[str, ...]:
    """Inspect ``directory`` via AST and dynamically import safe Python plugin modules."""
    root = Path(directory)
    if root.is_symlink():
        raise PluginDiscoveryError(f"Refusing symlinked plugin directory: {root}")
    if not root.is_dir():
        raise PluginDiscoveryError(f"Plugin directory does not exist: {root}")

    resolved_root = root.resolve()
    before = set(Skill.registry)
    for candidate in sorted(root.glob("*.py")):
        if candidate.name.startswith("_"):
            continue
        if candidate.is_symlink():
            raise PluginDiscoveryError(f"Refusing symlinked plugin file: {candidate.name}")
        resolved_file = candidate.resolve()
        if (
            resolved_root not in resolved_file.parents
        ):  # pragma: no cover - defensive after symlink check
            raise PluginDiscoveryError(f"Plugin path escapes root: {candidate.name}")
        source = resolved_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(resolved_file))
        except SyntaxError as exc:
            raise PluginDiscoveryError(f"Invalid syntax in plugin {candidate.name}: {exc}") from exc
        has_definitions = any(
            isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            for node in tree.body
        )
        if not has_definitions:
            continue
        module_name = f"{prefix}{candidate.stem}_{sha256_text(str(resolved_file))[:8]}"
        spec = importlib.util.spec_from_file_location(module_name, resolved_file)
        if spec is None or spec.loader is None:  # pragma: no cover - defensive
            raise PluginDiscoveryError(f"Cannot build import spec for {candidate.name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    return tuple(sorted(set(Skill.registry) - before))


# ── Rule 2: Pipe Protocol (__call__ + __or__ + streaming generator) ──────────


class Step(Generic[_InT, _OutT]):  # noqa: UP046 - Python 3.10/3.11 runtime compatibility
    """Composable synchronous transformation step supporting ``a | b | c`` and streaming."""

    def __init__(
        self,
        fn: Callable[[_InT], _OutT],
        *,
        _chain: tuple[Callable[[object], object], ...] | None = None,
    ) -> None:
        """Wrap ``fn`` (or an internal flattened chain of callables) as a step."""
        if not callable(fn):
            raise TypeError(f"Step expected a callable, got {type(fn).__name__}.")
        self.fn = fn
        if _chain is not None:
            self._steps = _chain
        elif isinstance(fn, Step):
            self._steps = fn._steps
        else:
            self._steps = (cast(Callable[[object], object], fn),)

    @property
    def steps(self) -> tuple[Callable[[object], object], ...]:
        """Return the flattened sequence of callables executed by this pipeline."""
        return self._steps

    def __call__(self, value: _InT) -> _OutT:
        """Pass ``value`` sequentially through every composed callable."""
        current: object = value
        for stage in self._steps:
            current = stage(current)
        return cast(_OutT, current)

    @overload
    def __or__(  # type: ignore[overload-overlap]  # noqa: UP047
        self,
        other: AsyncStep[_OutT, _NextT] | Callable[[_OutT], Awaitable[_NextT]],
    ) -> AsyncStep[_InT, _NextT]: ...

    @overload
    def __or__(  # noqa: UP047
        self,
        other: Step[_OutT, _NextT] | Callable[[_OutT], _NextT],
    ) -> Step[_InT, _NextT]: ...

    def __or__(  # noqa: UP047
        self,
        other: (
            AsyncStep[_OutT, _NextT]
            | Step[_OutT, _NextT]
            | Callable[[_OutT], Awaitable[_NextT]]
            | Callable[[_OutT], _NextT]
        ),
    ) -> Step[_InT, _NextT] | AsyncStep[_InT, _NextT]:
        """Compose this step with ``other`` so ``(self | other)(x) == other(self(x))``."""
        if getattr(other, "_is_async_step", False):
            return NotImplemented
        if not callable(other):
            raise TypeError(f"Cannot pipe Step into non-callable {type(other).__name__}.")
        if inspect.iscoroutinefunction(other):
            from .async_core import AsyncStep

            async_other = cast(Callable[[_OutT], Awaitable[_NextT]], other)
            return AsyncStep(self) | async_other
        next_steps = (
            other._steps if isinstance(other, Step) else (cast(Callable[[object], object], other),)
        )
        merged = (*self._steps, *next_steps)

        def _composed(item: _InT) -> _NextT:
            acc: object = item
            for stage in merged:
                acc = stage(acc)
            return cast(_NextT, acc)

        return Step(_composed, _chain=merged)

    def __ror__(self, other: Callable[[_NextT], _InT]) -> Step[_NextT, _OutT]:  # noqa: UP047
        """Allow ``plain_callable | Step(...)`` composition from the left."""
        candidate: object = other
        if not callable(candidate):
            return NotImplemented
        return Step(other) | self

    def stream(self, items: Iterable[_InT]) -> Iterator[_OutT]:
        """Lazily yield ``self(item)`` across ``items`` as a streaming generator."""
        for item in items:
            yield self(item)

    def __repr__(self) -> str:
        """Return a readable summary of the composed stage names."""
        labels = [getattr(stage, "__name__", type(stage).__name__) for stage in self._steps]
        return f"Step({' | '.join(labels)})"
