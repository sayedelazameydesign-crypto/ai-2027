"""Tool schema introspection, resilient retry/fallback, and atomic checkpoints.

Implements Rules 3, 4, and 5 of the 5-primitive Python runtime core:

* **Rule 3 — Tool Schema** (:func:`tool`, :func:`build_tool_schema`,
  :func:`to_llm_tool`): inspects Python signatures, docstrings, and PEP 563
  annotations (via safe ``ast.parse`` with zero ``eval()``) to produce both
  concise ``params`` maps and full JSON Schema descriptors.
* **Rule 4 — Resilient Decorator** (:func:`resilient`): sync and async retry
  plus fallback backed by ``kernel2027.RetryPolicy``, ``backoff_delay``, and
  ``redact`` so failures are logged with redacted context rather than swallowed.
* **Rule 5 — Checkpoint Context Manager** (:func:`checkpoint`,
  :func:`load_checkpoint`, :func:`checkpoint_digest`,
  :func:`write_checkpoint_atomic`): crash-safe state persistence using unique
  sibling temporary files and atomic ``os.replace``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import inspect
import json
import logging
import os
import time
import types
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import (
    Literal,
    ParamSpec,
    Protocol,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
    overload,
    runtime_checkable,
)

from .core import DecoratedTool, SkillValidationError, StateDict, ToolSchema, _ensure_kernel_on_path

_ensure_kernel_on_path()

from kernel2027 import RetryPolicy, backoff_delay, redact, sha256_text  # noqa: E402

LOG = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")

_AST_TYPE_MAP: dict[str, object] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "object": object,
    "Any": object,
    "list": list,
    "List": list,
    "dict": dict,
    "Dict": dict,
    "tuple": tuple,
    "Tuple": tuple,
    "set": set,
    "Set": set,
    "frozenset": frozenset,
    "None": type(None),
}


def _ast_node_to_type(node: ast.AST) -> object:
    """Safely convert a parsed PEP 563 annotation AST node into a runtime type."""
    if isinstance(node, ast.Name):
        return _AST_TYPE_MAP.get(node.id, str)
    if isinstance(node, ast.Constant):
        return type(None) if node.value is None else node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _ast_node_to_type(node.left)
        right = _ast_node_to_type(node.right)
        return Union[left, right]  # noqa: UP007
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        head = node.value.id
        elts = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        if head == "Literal":
            values = tuple(elt.value for elt in elts if isinstance(elt, ast.Constant))
            return Literal[values]
        if head == "Optional" and elts:
            inner = _ast_node_to_type(elts[0])
            return Union[inner, None]  # noqa: UP007
        if head == "Union" and elts:
            resolved_elts = tuple(_ast_node_to_type(elt) for elt in elts)
            return Union[resolved_elts]  # noqa: UP007
        if head in {"list", "List"} and elts:
            item_t = _ast_node_to_type(elts[0])
            return list[item_t]  # type: ignore[valid-type]
        if head in {"set", "Set"} and elts:
            item_t = _ast_node_to_type(elts[0])
            return set[item_t]  # type: ignore[valid-type]
        if head in {"tuple", "Tuple"} and elts:
            item_t = _ast_node_to_type(elts[0])
            return tuple[item_t, ...]  # type: ignore[valid-type]
        if head in {"dict", "Dict"}:
            return dict
    return str


def _resolve_annotation(annotation: object) -> object:
    """Resolve a PEP 563 string annotation via ``ast.parse`` without ``eval()``."""
    if not isinstance(annotation, str):
        return annotation
    try:
        parsed = ast.parse(annotation, mode="eval")
    except SyntaxError:
        return str
    return _ast_node_to_type(parsed.body)


def _type_label(annotation: object) -> str:
    """Return a concise Python type name for ``params`` metadata."""
    if annotation is inspect.Parameter.empty:
        return "any"
    if isinstance(annotation, type):
        return annotation.__name__
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, types.UnionType):
        non_none = [arg for arg in args if arg is not type(None)]
        if len(non_none) == 1 and len(args) == 2:
            return f"{_type_label(non_none[0])}?"
        return "|".join(_type_label(arg) for arg in args)
    if origin is Literal:
        return "literal"
    if origin is not None:
        origin_name = getattr(origin, "__name__", str(origin))
        return origin_name
    return str(annotation)


def _annotation_to_json_schema(annotation: object) -> dict[str, object]:
    """Translate a Python type annotation into a JSON Schema property descriptor."""
    if annotation is inspect.Parameter.empty or annotation is object:
        return {}
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Literal:
        return {"enum": list(args)}
    if origin in (Union, types.UnionType):
        non_none = [arg for arg in args if arg is not type(None)]
        has_none = len(non_none) != len(args)
        if len(non_none) == 1 and has_none:
            inner = dict(_annotation_to_json_schema(non_none[0]))
            if "type" in inner and isinstance(inner["type"], str):
                inner["type"] = [inner["type"], "null"]
            return inner
        return {"anyOf": [_annotation_to_json_schema(arg) for arg in args]}
    if origin in (list, tuple, set, frozenset):
        item_schema = _annotation_to_json_schema(args[0]) if args else {}
        return {"type": "array", "items": item_schema}
    if origin is dict or annotation is dict:
        return {"type": "object"}
    if annotation in (list, tuple, set, frozenset):
        return {"type": "array"}
    return {"type": "string"}


_ALLOWED_DOMAINS: frozenset[str] = frozenset({"nlp", "cv", "speech", "robotics", "data", "code"})
_ALLOWED_METHODS: frozenset[str] = frozenset({"rules", "ml", "dl", "rl"})


@runtime_checkable
class _CapabilitiesLike(Protocol):
    @property
    def domains(self) -> Sequence[str]: ...

    @property
    def methods(self) -> Sequence[str]: ...


def _normalize_tool_capabilities(
    raw: _CapabilitiesLike | Mapping[str, object],
    *,
    tool_id: str,
) -> dict[str, list[str]]:
    if isinstance(raw, Mapping):
        if "level" in raw:
            raise SkillValidationError(
                f"tool '{tool_id}' capabilities must not declare 'level'; every Tool is ANI"
            )
        extra = set(raw.keys()) - {"domains", "methods"}
        if extra:
            raise SkillValidationError(
                f"tool '{tool_id}' has unknown capability keys: {', '.join(sorted(extra))}"
            )
        raw_domains = raw.get("domains")
        raw_methods = raw.get("methods", ())
    else:
        raw_domains = raw.domains
        raw_methods = raw.methods

    if not isinstance(raw_domains, Sequence) or isinstance(raw_domains, (str, bytes)):
        raise SkillValidationError(f"tool '{tool_id}' capabilities.domains must be a sequence")
    domains: list[str] = []
    for item in raw_domains:
        if not isinstance(item, str) or item not in _ALLOWED_DOMAINS:
            raise SkillValidationError(f"tool '{tool_id}' has unknown domain '{item}'")
        if item not in domains:
            domains.append(item)
    if not domains:
        raise SkillValidationError(f"tool '{tool_id}' capabilities.domains must be non-empty")

    methods: list[str] = []
    if raw_methods is not None:
        if not isinstance(raw_methods, Sequence) or isinstance(raw_methods, (str, bytes)):
            raise SkillValidationError(f"tool '{tool_id}' capabilities.methods must be a sequence")
        for item in raw_methods:
            if not isinstance(item, str) or item not in _ALLOWED_METHODS:
                raise SkillValidationError(f"tool '{tool_id}' has unknown method '{item}'")
            if item not in methods:
                methods.append(item)
    return {"domains": domains, "methods": methods}


def build_tool_schema(
    fn: Callable[..., object],
    *,
    name: str | None = None,
    description: str | None = None,
    capabilities: _CapabilitiesLike | Mapping[str, object] | None = None,
) -> ToolSchema:
    """Inspect ``fn`` and build a JSON-serializable schema for LLM tool-calling."""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:  # noqa: BLE001 - local/unresolved forward refs fall back safely
        hints = {}

    params_short: dict[str, str] = {}
    properties: dict[str, object] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        if param_name in {"self", "cls"}:
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        resolved_ann = _resolve_annotation(hints.get(param_name, param.annotation))
        params_short[param_name] = _type_label(resolved_ann)
        prop_schema = _annotation_to_json_schema(resolved_ann)
        if param.default is inspect.Parameter.empty:
            required.append(param_name)
        elif isinstance(param.default, (str, int, float, bool)) or param.default is None:
            prop_schema = {**prop_schema, "default": param.default}
        properties[param_name] = prop_schema

    resolved_name = (name or fn.__name__).strip()
    if not resolved_name:
        raise SkillValidationError("Tool name must not be empty.")
    resolved_doc = description if description is not None else (inspect.getdoc(fn) or "")

    schema: ToolSchema = {
        "name": resolved_name,
        "description": resolved_doc,
        "params": params_short,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }
    if capabilities is not None:
        schema["capabilities"] = _normalize_tool_capabilities(capabilities, tool_id=resolved_name)
    return schema


@overload
def tool(  # noqa: UP047
    fn: Callable[_P, _R],
    *,
    name: str | None = None,
    description: str | None = None,
    capabilities: _CapabilitiesLike | Mapping[str, object] | None = None,
) -> DecoratedTool[_P, _R]: ...


@overload
def tool(
    fn: None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    capabilities: _CapabilitiesLike | Mapping[str, object] | None = None,
) -> Callable[[Callable[_P, _R]], DecoratedTool[_P, _R]]: ...


def tool(  # noqa: UP047
    fn: Callable[_P, _R] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    capabilities: _CapabilitiesLike | Mapping[str, object] | None = None,
) -> DecoratedTool[_P, _R] | Callable[[Callable[_P, _R]], DecoratedTool[_P, _R]]:
    """Attach an introspected ``.schema`` dictionary to a sync or async function."""

    def _decorate(target: Callable[_P, _R]) -> DecoratedTool[_P, _R]:
        target.schema = build_tool_schema(  # type: ignore[attr-defined]
            target,
            name=name,
            description=description,
            capabilities=capabilities,
        )
        return cast(DecoratedTool[_P, _R], target)

    if fn is not None:
        return _decorate(fn)
    return _decorate


def to_llm_tool(fn: Callable[..., object]) -> dict[str, object]:
    """Format a ``@tool`` callable (or plain function) as an OpenAI/MCP tool entry."""
    raw_schema = getattr(fn, "schema", None)
    schema = raw_schema if isinstance(raw_schema, dict) else build_tool_schema(fn)
    return {
        "type": "function",
        "function": {
            "name": schema["name"],
            "description": schema["description"],
            "parameters": schema["parameters"],
        },
    }


def _preserve_tool_schema(wrapper: Callable[..., object], source: Callable[..., object]) -> None:
    """Carry ``.schema`` across decorator stacking when present on ``source``."""
    existing = getattr(source, "schema", None)
    if isinstance(existing, dict):
        wrapper.schema = existing  # type: ignore[attr-defined]


def resilient(
    retries: int = 3,
    fallback: object = None,
    *,
    base_delay_s: float = 0.0,
    max_delay_s: float = 5.0,
    jitter: float = 0.5,
    retry_on: tuple[type[Exception], ...] = (Exception,),
    on_retry: Callable[[int, Exception], None] | None = None,
    reraise: bool = False,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Retry a sync or async function using ``kernel2027.RetryPolicy`` + fallback."""
    policy = RetryPolicy(
        max_attempts=retries,
        base_delay_s=base_delay_s,
        max_delay_s=max_delay_s,
        jitter=jitter,
    )

    def _decorator(fn: Callable[_P, _R]) -> Callable[_P, _R]:
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def _async_wrap(*args: _P.args, **kwargs: _P.kwargs) -> object:
                last_exc: Exception | None = None
                for attempt in range(1, policy.max_attempts + 1):
                    try:
                        return await fn(*args, **kwargs)
                    except retry_on as exc:
                        last_exc = exc
                        LOG.warning(
                            "resilient async attempt %d/%d failed in %s: %s",
                            attempt,
                            policy.max_attempts,
                            fn.__name__,
                            redact(str(exc)),
                        )
                        if on_retry is not None:
                            on_retry(attempt, exc)
                        if attempt < policy.max_attempts and policy.base_delay_s > 0.0:
                            delay = backoff_delay(attempt, policy)
                            await asyncio.sleep(delay)
                if fallback is not None:
                    result = fallback(*args, **kwargs) if callable(fallback) else fallback
                    if inspect.isawaitable(result):
                        return await result
                    return result
                if reraise and last_exc is not None:
                    raise last_exc
                return None

            _preserve_tool_schema(_async_wrap, fn)
            return cast(Callable[_P, _R], _async_wrap)

        @functools.wraps(fn)
        def _sync_wrap(*args: _P.args, **kwargs: _P.kwargs) -> object:
            last_exc: Exception | None = None
            for attempt in range(1, policy.max_attempts + 1):
                try:
                    return fn(*args, **kwargs)
                except retry_on as exc:
                    last_exc = exc
                    LOG.warning(
                        "resilient sync attempt %d/%d failed in %s: %s",
                        attempt,
                        policy.max_attempts,
                        fn.__name__,
                        redact(str(exc)),
                    )
                    if on_retry is not None:
                        on_retry(attempt, exc)
                    if attempt < policy.max_attempts and policy.base_delay_s > 0.0:
                        time.sleep(backoff_delay(attempt, policy))
            if fallback is not None:
                return fallback(*args, **kwargs) if callable(fallback) else fallback
            if reraise and last_exc is not None:
                raise last_exc
            return None

        _preserve_tool_schema(_sync_wrap, fn)
        return cast(Callable[_P, _R], _sync_wrap)

    return _decorator


def write_checkpoint_atomic(path: str | Path, state: StateDict) -> Path:
    """Serialize ``state`` to a unique sibling temp file and ``os.replace`` atomically."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    tmp_name = f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_path = target.parent / tmp_name
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise
    return target


def load_checkpoint(path: str | Path) -> StateDict:
    """Read and validate a JSON object checkpoint from ``path``."""
    target = Path(path)
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SkillValidationError(f"Checkpoint at {target} must be a JSON object.")
    return cast(StateDict, data)


def checkpoint_digest(path: str | Path) -> str:
    """Return the kernel SHA-256 hex digest of a persisted checkpoint file."""
    target = Path(path)
    return sha256_text(target.read_text(encoding="utf-8"))


@contextlib.contextmanager
def checkpoint(
    path: str | Path,
    state: StateDict | None = None,
    *,
    load_existing: bool = False,
) -> Iterator[StateDict]:
    """Yield mutable ``state`` and atomically persist it to ``path`` on exit or crash."""
    target = Path(path)
    if state is None:
        active_state: StateDict = load_checkpoint(target) if target.is_file() else {}
    else:
        active_state = state
        if load_existing and target.is_file():
            persisted = load_checkpoint(target)
            active_state.update(persisted)
    try:
        yield active_state
    finally:
        write_checkpoint_atomic(target, active_state)
