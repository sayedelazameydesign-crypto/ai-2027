"""Asynchronous and streaming layer for the 5-primitive Python runtime core.

The measured problem
--------------------
Synchronous pipelines block an event loop as soon as one stage awaits an LLM
call, an HTTP connector, or disk persistence. Copy-pasting a separate async
framework drifts from the synchronous contracts, while calling ``time.sleep``
or synchronous ``open(...)`` inside ``async def`` stalls concurrent tasks.

What this module provides
-------------------------
* :class:`AsyncSkillProtocol` — structural ``typing.Protocol`` for async skills.
* :class:`AsyncSkill` & :class:`AsyncSkillProxy` — ``__init_subclass__`` async
  skill registry and ``__getattr__`` dynamic async dispatcher.
* :class:`AsyncStep` — ``async __call__`` + ``__or__`` pipeline accepting both
  sync and async callables, plus :meth:`AsyncStep.astream` (streaming async
  generator) and :meth:`AsyncStep.map_concurrent` (bounded ``asyncio.TaskGroup``
  concurrency with a Python 3.10 fallback).
* :func:`fanout` — concurrent multi-branch step execution via ``TaskGroup``.
* :func:`aresilient` — typed alias over :func:`resilient` for coroutine callables.
* :func:`acheckpoint` — non-blocking ``@asynccontextmanager`` persisting state
  atomically via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from pathlib import Path
from typing import (
    ClassVar,
    Generic,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
    overload,
    runtime_checkable,
)

from .core import (
    DuplicateSkillError,
    Skill,
    SkillValidationError,
    StateDict,
    Step,
)
from .schema_resilience import (
    load_checkpoint,
    resilient,
    write_checkpoint_atomic,
)

_InT = TypeVar("_InT")
_OutT = TypeVar("_OutT")
_NextT = TypeVar("_NextT")
_InContra = TypeVar("_InContra", contravariant=True)
_OutCo = TypeVar("_OutCo", covariant=True)
_P = ParamSpec("_P")
_R = TypeVar("_R")


@runtime_checkable
class AsyncSkillProtocol(Protocol[_InContra, _OutCo]):
    """Structural contract satisfied by any object with ``async def run(payload)``."""

    async def run(self, payload: _InContra) -> _OutCo:
        """Asynchronously transform ``payload``."""


class AsyncSkill:
    """Base async skill class auto-registering subclasses in ``AsyncSkill.registry``."""

    _is_async_step: ClassVar[bool] = True
    registry: ClassVar[dict[str, type[AsyncSkill]]] = {}
    skill_name: ClassVar[str] = ""

    def __init_subclass__(
        cls,
        name: str | None = None,
        *,
        abstract: bool = False,
        overwrite: bool = True,
        **kwargs: object,
    ) -> None:
        """Register every concrete async skill subclass by name."""
        super().__init_subclass__(**kwargs)
        if abstract:
            cls.skill_name = ""
            return
        resolved = (name if name is not None else cls.__name__.lower()).strip()
        if not resolved:
            raise SkillValidationError(f"AsyncSkill {cls.__name__} resolved to an empty name.")
        if (
            not overwrite
            and resolved in AsyncSkill.registry
            and AsyncSkill.registry[resolved] is not cls
        ):
            raise DuplicateSkillError(f"AsyncSkill {resolved!r} is already registered.")
        cls.skill_name = resolved
        AsyncSkill.registry[resolved] = cls

    async def run(self, payload: object) -> object:
        """Execute the async skill; subclasses override this coroutine method."""
        raise NotImplementedError(f"{type(self).__name__}.run() is not implemented.")

    async def __call__(self, payload: object) -> object:
        """Allow an ``AsyncSkill`` instance to be called and awaited directly."""
        return await self.run(payload)

    @overload
    def __or__(  # noqa: UP047
        self, other: AsyncStep[object, _NextT] | Callable[[object], Awaitable[_NextT]]
    ) -> AsyncStep[object, _NextT]: ...

    @overload
    def __or__(  # noqa: UP047
        self, other: Step[object, _NextT] | Callable[[object], _NextT]
    ) -> AsyncStep[object, _NextT]: ...

    def __or__(  # noqa: UP047
        self,
        other: (
            AsyncStep[object, _NextT]
            | Step[object, _NextT]
            | Callable[[object], Awaitable[_NextT]]
            | Callable[[object], _NextT]
        ),
    ) -> AsyncStep[object, _NextT]:
        """Compose this async skill into an :class:`AsyncStep` pipeline."""
        base = AsyncStep[object, object](self)
        return cast(AsyncStep[object, _NextT], base | cast(Callable[[object], object], other))

    def __ror__(  # noqa: UP047
        self, other: Callable[[_NextT], Awaitable[object] | object]
    ) -> AsyncStep[_NextT, object]:
        """Allow ``Step(...) | AsyncSkill()`` to promote cleanly to :class:`AsyncStep`."""
        candidate: object = other
        if not callable(candidate):
            return NotImplemented
        return AsyncStep(other) | AsyncStep[object, object](self)

    @classmethod
    def get(cls, name: str) -> type[AsyncSkill]:
        """Look up a registered async skill class by ``name`` or raise ``KeyError``."""
        if name not in cls.registry:
            available = ", ".join(sorted(cls.registry)) or "<none>"
            raise KeyError(f"Unknown async skill {name!r}; registered: {available}")
        return cls.registry[name]

    @classmethod
    def create(cls, name: str, *args: object, **kwargs: object) -> AsyncSkill:
        """Instantiate a registered async skill by ``name``."""
        skill_cls = cls.get(name)
        return skill_cls(*args, **kwargs)

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """Return sorted names of all currently registered async skills."""
        return tuple(sorted(cls.registry))


@contextlib.contextmanager
def isolated_async_skill_registry(*, clear: bool = False) -> Iterator[dict[str, type[AsyncSkill]]]:
    """Snapshot and restore ``AsyncSkill.registry`` around a test or dynamic scope."""
    snapshot = dict(AsyncSkill.registry)
    if clear:
        AsyncSkill.registry.clear()
    try:
        yield AsyncSkill.registry
    finally:
        AsyncSkill.registry.clear()
        AsyncSkill.registry.update(snapshot)


class AsyncSkillProxy:
    """Dynamic ``__getattr__`` dispatcher over ``AsyncSkill`` and sync ``Skill`` registries."""

    def __init__(
        self,
        async_registry: Mapping[str, type[AsyncSkill]] | None = None,
        *,
        sync_registry: Mapping[str, type[Skill]] | None = None,
    ) -> None:
        """Bind async and optional sync fallback registries."""
        self._async_registry = async_registry if async_registry is not None else AsyncSkill.registry
        self._sync_registry = sync_registry if sync_registry is not None else Skill.registry

    def __getattr__(self, attr: str) -> Callable[[object], Awaitable[object]]:
        """Resolve ``attr`` to an awaitable runner backed by async or sync skills."""
        if attr.startswith("_"):
            raise AttributeError(attr)
        if attr in self._async_registry:
            async_instance = self._async_registry[attr]()
            return async_instance
        if attr in self._sync_registry:
            sync_instance = self._sync_registry[attr]()

            async def _lifted(payload: object) -> object:
                return sync_instance(payload)

            return _lifted
        known = sorted({*self._async_registry, *self._sync_registry})
        available = ", ".join(known) or "<none>"
        raise AttributeError(f"AsyncSkillProxy has no skill {attr!r} (known: {available}).")


async def _invoke_stage(stage: Callable[[object], object], value: object) -> object:
    """Call ``stage(value)`` and await the result when it is awaitable."""
    outcome = stage(value)
    if inspect.isawaitable(outcome):
        return await outcome
    return outcome


def _extract_stages(fn: Callable[..., object]) -> tuple[Callable[[object], object], ...]:
    """Flatten nested :class:`Step` or :class:`AsyncStep` stages."""
    if isinstance(fn, AsyncStep):
        return fn.steps
    if isinstance(fn, Step):
        return fn.steps
    return (cast(Callable[[object], object], fn),)


class AsyncStep(Generic[_InT, _OutT]):  # noqa: UP046 - Python 3.10/3.11 runtime compatibility
    """Composable async pipeline step supporting sync/async stages, streaming, and TaskGroup."""

    _is_async_step: ClassVar[bool] = True

    @overload
    def __init__(
        self,
        fn: AsyncStep[_InT, _OutT] | Callable[[_InT], Awaitable[_OutT]],
        *,
        _chain: tuple[Callable[[object], object], ...] | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        fn: Step[_InT, _OutT] | Callable[[_InT], _OutT],
        *,
        _chain: tuple[Callable[[object], object], ...] | None = None,
    ) -> None: ...

    def __init__(
        self,
        fn: (
            AsyncStep[_InT, _OutT]
            | Step[_InT, _OutT]
            | Callable[[_InT], Awaitable[_OutT]]
            | Callable[[_InT], _OutT]
        ),
        *,
        _chain: tuple[Callable[[object], object], ...] | None = None,
    ) -> None:
        """Wrap a sync or async callable (or flattened stage chain) into an ``AsyncStep``."""
        if not callable(fn):
            raise TypeError(f"AsyncStep expected a callable, got {type(fn).__name__}.")
        self.fn = fn
        self._steps = _chain if _chain is not None else _extract_stages(fn)

    @property
    def steps(self) -> tuple[Callable[[object], object], ...]:
        """Return the flattened sequence of sync/async stages in this pipeline."""
        return self._steps

    async def __call__(self, value: _InT) -> _OutT:
        """Pass ``value`` sequentially through all sync and async stages."""
        current: object = value
        for stage in self._steps:
            current = await _invoke_stage(stage, current)
        return cast(_OutT, current)

    @overload
    def __or__(  # noqa: UP047
        self,
        other: AsyncStep[_OutT, _NextT] | Callable[[_OutT], Awaitable[_NextT]],
    ) -> AsyncStep[_InT, _NextT]: ...

    @overload
    def __or__(  # noqa: UP047
        self,
        other: Step[_OutT, _NextT] | Callable[[_OutT], _NextT],
    ) -> AsyncStep[_InT, _NextT]: ...

    def __or__(  # noqa: UP047
        self,
        other: (
            AsyncStep[_OutT, _NextT]
            | Step[_OutT, _NextT]
            | Callable[[_OutT], Awaitable[_NextT]]
            | Callable[[_OutT], _NextT]
        ),
    ) -> AsyncStep[_InT, _NextT]:
        """Append a sync or async callable to this pipeline via ``|``."""
        if not callable(other):
            raise TypeError(f"Cannot pipe AsyncStep into non-callable {type(other).__name__}.")
        merged = (*self._steps, *_extract_stages(other))

        async def _composed(item: _InT) -> _NextT:
            acc: object = item
            for stage in merged:
                acc = await _invoke_stage(stage, acc)
            return cast(_NextT, acc)

        return AsyncStep(_composed, _chain=merged)

    @overload
    def __ror__(  # noqa: UP047
        self,
        other: AsyncStep[_NextT, _InT] | Callable[[_NextT], Awaitable[_InT]],
    ) -> AsyncStep[_NextT, _OutT]: ...

    @overload
    def __ror__(  # noqa: UP047
        self,
        other: Step[_NextT, _InT] | Callable[[_NextT], _InT],
    ) -> AsyncStep[_NextT, _OutT]: ...

    def __ror__(  # noqa: UP047
        self,
        other: (
            AsyncStep[_NextT, _InT]
            | Step[_NextT, _InT]
            | Callable[[_NextT], Awaitable[_InT]]
            | Callable[[_NextT], _InT]
        ),
    ) -> AsyncStep[_NextT, _OutT]:
        """Prepend a sync or async callable on the left side of ``|``."""
        candidate: object = other
        if not callable(candidate):
            return NotImplemented
        async_left: AsyncStep[_NextT, _InT] = (
            other if isinstance(other, AsyncStep) else AsyncStep(other)
        )
        return async_left | self

    async def astream(self, items: Iterable[_InT] | AsyncIterable[_InT]) -> AsyncIterator[_OutT]:
        """Stream items lazily through the async pipeline from a sync or async iterable."""
        if isinstance(items, AsyncIterable):
            async for item in items:
                yield await self(item)
        else:
            for item in items:
                yield await self(item)

    async def map_concurrent(
        self,
        items: Sequence[_InT],
        *,
        concurrency: int = 8,
    ) -> list[_OutT]:
        """Execute this pipeline across ``items`` concurrently using ``asyncio.TaskGroup``."""
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1.")
        if not items:
            return []
        semaphore = asyncio.Semaphore(concurrency)
        results: list[object] = [None] * len(items)

        async def _run_indexed(index: int, payload: _InT) -> None:
            async with semaphore:
                results[index] = await self(payload)

        task_group_cls = getattr(asyncio, "TaskGroup", None)
        if task_group_cls is not None:
            async with asyncio.TaskGroup() as tg:
                for idx, element in enumerate(items):
                    tg.create_task(_run_indexed(idx, element))
        else:  # pragma: no cover - Python 3.10 stdlib compatibility path
            await asyncio.gather(*(_run_indexed(idx, el) for idx, el in enumerate(items)))

        return [cast(_OutT, entry) for entry in results]

    def __repr__(self) -> str:
        """Return a readable summary of the composed async pipeline stages."""
        labels = [getattr(stage, "__name__", type(stage).__name__) for stage in self._steps]
        return f"AsyncStep({' | '.join(labels)})"


def fanout(  # noqa: UP047 - Python 3.10/3.11 runtime compatibility
    *branches: Callable[[_InT], object],
) -> AsyncStep[_InT, tuple[object, ...]]:
    """Run multiple sync/async branches concurrently on one input via ``TaskGroup``."""
    if not branches:
        raise ValueError("fanout() requires at least one callable branch.")
    for branch in branches:
        if not callable(branch):
            raise TypeError(f"fanout() branch must be callable, got {type(branch).__name__}.")

    async def _run_branches(value: _InT) -> tuple[object, ...]:
        outputs: list[object] = [None] * len(branches)

        async def _one(index: int, fn: Callable[[_InT], object]) -> None:
            outputs[index] = await _invoke_stage(cast(Callable[[object], object], fn), value)

        task_group_cls = getattr(asyncio, "TaskGroup", None)
        if task_group_cls is not None:
            async with asyncio.TaskGroup() as tg:
                for idx, fn in enumerate(branches):
                    tg.create_task(_one(idx, fn))
        else:  # pragma: no cover - Python 3.10 stdlib compatibility path
            await asyncio.gather(*(_one(idx, fn) for idx, fn in enumerate(branches)))
        return tuple(outputs)

    return AsyncStep(_run_branches)


def aresilient(
    retries: int = 3,
    fallback: object = None,
    *,
    base_delay_s: float = 0.0,
    max_delay_s: float = 5.0,
    jitter: float = 0.5,
    retry_on: tuple[type[Exception], ...] = (Exception,),
    on_retry: Callable[[int, Exception], None] | None = None,
    reraise: bool = False,
) -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]:
    """Typed async retry + fallback decorator backed by ``kernel2027.RetryPolicy``."""
    return resilient(
        retries=retries,
        fallback=fallback,
        base_delay_s=base_delay_s,
        max_delay_s=max_delay_s,
        jitter=jitter,
        retry_on=retry_on,
        on_retry=on_retry,
        reraise=reraise,
    )


def _prepare_checkpoint_sync(
    target: Path,
    state: StateDict | None,
    *,
    load_existing: bool,
) -> StateDict:
    """Load or merge checkpoint state synchronously inside a worker thread."""
    if state is None:
        return load_checkpoint(target) if target.is_file() else {}
    if load_existing and target.is_file():
        persisted = load_checkpoint(target)
        state.update(persisted)
    return state


@contextlib.asynccontextmanager
async def acheckpoint(
    path: str | Path,
    state: StateDict | None = None,
    *,
    load_existing: bool = False,
) -> AsyncIterator[StateDict]:
    """Non-blocking async checkpoint context manager with atomic crash-safe persistence."""
    target = Path(path)
    active_state = await asyncio.to_thread(
        _prepare_checkpoint_sync,
        target,
        state,
        load_existing=load_existing,
    )
    try:
        yield active_state
    finally:
        # Shield the atomic write so cancellation still flushes the state snapshot cleanly.
        await asyncio.shield(asyncio.to_thread(write_checkpoint_atomic, target, active_state))
