"""Three-axis Capability Taxonomy, ToolCapabilityRegistry, and deterministic ranking.

Implements ADR-0007 (*Capability taxonomy for Tools*) for the primary AI-2027
Python protocol (`ai2027_protocol`), keeping the three AI taxonomy axes strictly
independent:

1. **Level** (``ani | agi | asi``): exported solely as reference metadata
   (:data:`LEVELS`) with ``executable=True`` exclusively on ``ani``. ``Level``
   is never a field on :class:`ToolCapabilities`, :class:`CapabilityTool`,
   :class:`ToolSpec`, claims, targets, or Evidence.
2. **Method** (``rules | ml | dl | rl``): how a tool works, with explicit parent
   subsumption ``dl -> ml`` and ``rl -> ml`` (:data:`METHOD_PARENT`).
3. **Domain** (``nlp | cv | speech | robotics | data | code``): what application
   domain the tool operates on.

Boundary contract:
    * :class:`ToolCapabilityRegistry` indexes and filters tools; it never chooses
      on an Agent's behalf and never executes a tool.
    * :func:`rank_candidates` computes pure deterministic specificity scores
      (``wanted / declared``) and breaks ties lexicographically by ``tool.id`` so
      shortlists can be recorded reproducibly in A27P Evidence via
      :func:`build_shortlist_evidence`.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import Any, Final, Literal, TypeGuard, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

Domain = Literal["nlp", "cv", "speech", "robotics", "data", "code"]
Method = Literal["rules", "ml", "dl", "rl"]
Level = Literal["ani", "agi", "asi"]

DOMAINS: Final[tuple[Domain, ...]] = (
    "nlp",
    "cv",
    "speech",
    "robotics",
    "data",
    "code",
)

METHODS: Final[tuple[Method, ...]] = ("rules", "ml", "dl", "rl")

METHOD_PARENT: Final[Mapping[Method, Method | None]] = MappingProxyType(
    {
        "rules": None,
        "ml": None,
        "dl": "ml",
        "rl": "ml",
    }
)


@dataclass(frozen=True, slots=True)
class LevelInfo:
    """Reference-only AI capability level descriptor (never attached to a Tool)."""

    label: str
    executable: bool
    note: str


LEVELS: Final[Mapping[Level, LevelInfo]] = MappingProxyType(
    {
        "ani": LevelInfo(
            label="Artificial Narrow Intelligence",
            executable=True,
            note="Bounded task competence. Every registered Tool in AI-2027 is ANI.",
        ),
        "agi": LevelInfo(
            label="Artificial General Intelligence",
            executable=False,
            note=(
                "Cross-domain transfer without retraining. Approximated at system "
                "level by Orchestrator + Agent + Memory under human Approval, "
                "never claimed by a single Tool."
            ),
        ),
        "asi": LevelInfo(
            label="Artificial Superintelligence",
            executable=False,
            note=(
                "Governance motivation for Approval, Verification, and A27P "
                "Evidence; never a capability claim."
            ),
        ),
    }
)


class DuplicateToolError(ValueError):
    """Raised when registering a tool whose trimmed ``id`` is already registered."""

    def __init__(self, tool_id: str) -> None:
        super().__init__(f"Tool already registered: {tool_id}")
        self.tool_id = tool_id


class InvalidToolError(ValueError):
    """Raised when a tool or capability annotation violates ADR-0007 invariants."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Invalid tool definition: {reason}")
        self.reason = reason


def is_domain(value: str) -> TypeGuard[Domain]:
    """Return ``True`` when ``value`` is one of the canonical :data:`DOMAINS`."""
    return value in DOMAINS


def is_method(value: str) -> TypeGuard[Method]:
    """Return ``True`` when ``value`` is one of the canonical :data:`METHODS`."""
    return value in METHODS


def expand_methods(methods: Iterable[Method]) -> frozenset[Method]:
    """Expand ``methods`` to include implied parent methods (``dl -> ml``, ``rl -> ml``)."""
    out: set[Method] = set()
    for method in methods:
        cur: Method | None = method
        while cur is not None and cur not in out:
            out.add(cur)
            cur = METHOD_PARENT[cur]
    return frozenset(out)


def validate_capability_dict(
    raw: Mapping[str, object],
    *,
    tool_id: str = "<anonymous>",
) -> ToolCapabilities:
    """Validate an untrusted capability mapping and return :class:`ToolCapabilities`."""
    if "level" in raw:
        raise InvalidToolError(
            f"tool '{tool_id}' capabilities must not declare 'level'; every Tool is ANI"
        )
    unknown_keys = set(raw.keys()) - {"domains", "methods"}
    if unknown_keys:
        joined = ", ".join(sorted(unknown_keys))
        raise InvalidToolError(f"tool '{tool_id}' has unknown capability keys: {joined}")
    raw_domains = raw.get("domains")
    if not isinstance(raw_domains, Sequence) or isinstance(raw_domains, (str, bytes)):
        raise InvalidToolError(
            f"tool '{tool_id}' capabilities.domains must be a non-empty sequence"
        )
    if len(raw_domains) == 0:
        raise InvalidToolError(f"tool '{tool_id}' capabilities.domains must be non-empty")
    domains: list[Domain] = []
    for item in raw_domains:
        if not isinstance(item, str) or not is_domain(item):
            raise InvalidToolError(f"tool '{tool_id}' has unknown domain '{item}'")
        if item not in domains:
            domains.append(item)

    raw_methods = raw.get("methods")
    methods: list[Method] = []
    if raw_methods is not None:
        if not isinstance(raw_methods, Sequence) or isinstance(raw_methods, (str, bytes)):
            raise InvalidToolError(f"tool '{tool_id}' capabilities.methods must be a sequence")
        for item in raw_methods:
            if not isinstance(item, str) or not is_method(item):
                raise InvalidToolError(f"tool '{tool_id}' has unknown method '{item}'")
            if item not in methods:
                methods.append(item)
    return ToolCapabilities(domains=tuple(domains), methods=tuple(methods))


class _TaxonomyStrictModel(BaseModel):
    """Frozen strict base model forbidding extra fields such as ``level``."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ToolCapabilities(_TaxonomyStrictModel):
    """Narrow ANI capability declaration for a single Tool (no ``level`` field)."""

    domains: tuple[Domain, ...] = Field(min_length=1)
    methods: tuple[Method, ...] = ()

    @field_validator("domains")
    @classmethod
    def _deduplicate_domains(cls, value: tuple[Domain, ...]) -> tuple[Domain, ...]:
        deduped = tuple(dict.fromkeys(value))
        if not deduped:  # pragma: no cover - guarded by min_length=1
            raise ValueError("capabilities.domains must be non-empty")
        return deduped

    @field_validator("methods")
    @classmethod
    def _deduplicate_methods(cls, value: tuple[Method, ...]) -> tuple[Method, ...]:
        return tuple(dict.fromkeys(value))


class CapabilityQuery(_TaxonomyStrictModel):
    """Structured domain + method query evaluated against registered tools."""

    domains: tuple[Domain, ...] = ()
    methods: tuple[Method, ...] = ()


@dataclass(frozen=True, slots=True)
class CapabilityTool:
    """Vendor-neutral executable ANI Tool descriptor for :class:`ToolCapabilityRegistry`."""

    id: str
    description: str
    execute: Callable[..., Any]
    input_schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object"})
    capabilities: ToolCapabilities | None = None

    @classmethod
    def from_decorated(
        cls,
        fn: Callable[..., Any],
        *,
        capabilities: ToolCapabilities | Mapping[str, object] | None = None,
    ) -> CapabilityTool:
        """Build a :class:`CapabilityTool` from a ``runtime_core.@tool`` function."""
        raw_schema = getattr(fn, "schema", None)
        if not isinstance(raw_schema, Mapping):
            raise InvalidToolError("callable does not carry a runtime_core @tool .schema")
        tool_id = str(raw_schema.get("name", "")).strip()
        description = str(raw_schema.get("description", "")).strip()
        parameters = raw_schema.get("parameters")
        input_schema: Mapping[str, Any] = (
            cast(Mapping[str, Any], parameters)
            if isinstance(parameters, Mapping)
            else {"type": "object"}
        )
        resolved_caps: ToolCapabilities | None = None
        schema_caps = capabilities if capabilities is not None else raw_schema.get("capabilities")
        if isinstance(schema_caps, ToolCapabilities):
            resolved_caps = schema_caps
        elif isinstance(schema_caps, Mapping):
            resolved_caps = validate_capability_dict(schema_caps, tool_id=tool_id or "<tool>")
        return cls(
            id=tool_id,
            description=description,
            input_schema=input_schema,
            execute=fn,
            capabilities=resolved_caps,
        )


def matches_capability_query(tool: CapabilityTool, query: CapabilityQuery) -> bool:
    """Return ``True`` when ``tool`` covers all requested domains and expanded methods."""
    if not query.domains and not query.methods:
        return True
    caps = tool.capabilities
    if caps is None:
        return False
    for domain in query.domains:
        if domain not in caps.domains:
            return False
    if query.methods:
        expanded = expand_methods(caps.methods)
        for method in query.methods:
            if method not in expanded:
                return False
    return True


class ToolCapabilityRegistry:
    """In-memory Tool registry with capability indexing.

    Boundary invariant: the registry answers *"which tools fit this query?"*;
    it never chooses on the Agent's behalf and never executes any tool.
    """

    def __init__(self) -> None:
        self._tools: dict[str, CapabilityTool] = {}

    def register(self, tool: CapabilityTool) -> None:
        """Validate ``tool`` fail-closed and index it under its trimmed ``id``."""
        tool_id = tool.id.strip()
        if not tool_id:
            raise InvalidToolError("tool.id is required")
        if not tool.description.strip():
            raise InvalidToolError(f"tool '{tool_id}' requires a description")
        if not callable(tool.execute):
            raise InvalidToolError(f"tool '{tool_id}' requires a callable execute function")
        raw_caps: object = tool.capabilities
        resolved_caps: ToolCapabilities | None
        if raw_caps is None or isinstance(raw_caps, ToolCapabilities):
            resolved_caps = raw_caps
        elif isinstance(raw_caps, Mapping):
            resolved_caps = validate_capability_dict(raw_caps, tool_id=tool_id)
        else:
            raise InvalidToolError(
                f"tool '{tool_id}' capabilities must be ToolCapabilities or mapping"
            )
        if tool_id in self._tools:
            raise DuplicateToolError(tool_id)
        normalized = (
            tool
            if (tool.id == tool_id and tool.capabilities is resolved_caps)
            else CapabilityTool(
                id=tool_id,
                description=tool.description,
                input_schema=tool.input_schema,
                execute=tool.execute,
                capabilities=resolved_caps,
            )
        )
        self._tools[tool_id] = normalized

    def get(self, tool_id: str) -> CapabilityTool | None:
        """Look up a registered tool by exact ``id``."""
        return self._tools.get(tool_id)

    def list(self) -> builtins.list[CapabilityTool]:
        """Return all registered tools in registration order."""
        return builtins.list(self._tools.values())

    def find(
        self,
        query: CapabilityQuery | Mapping[str, Sequence[str]] | None = None,
    ) -> builtins.list[CapabilityTool]:
        """Return all registered tools satisfying ``query``."""
        resolved = _coerce_query(query)
        if not resolved.domains and not resolved.methods:
            return self.list()
        return [t for t in self._tools.values() if matches_capability_query(t, resolved)]


def _coerce_query(
    query: CapabilityQuery | Mapping[str, Sequence[str]] | None,
) -> CapabilityQuery:
    if query is None:
        return CapabilityQuery()
    if isinstance(query, CapabilityQuery):
        return query
    try:
        return CapabilityQuery.model_validate(dict(query))
    except ValidationError as exc:
        raise InvalidToolError(f"invalid capability query: {exc}") from exc


def derive_candidate_score(wanted: int, declared: int) -> float:
    """Derive float specificity ratio from exact integer counts (`0.0` when zero)."""
    if wanted == 0 or declared == 0:
        return 0.0
    return wanted / declared


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """Scored candidate returned by :func:`rank_candidates`."""

    tool: CapabilityTool
    score: float
    wanted: int = 0
    declared: int = 0


def rank_candidates(
    registry: ToolCapabilityRegistry,
    query: CapabilityQuery | Mapping[str, Sequence[str]] | None = None,
) -> list[RankedCandidate]:
    """Pure, deterministic specificity ranking for an Agent's ``decide()`` step.

    Compares exact rational specificity ``Fraction(wanted, declared)`` so
    ordering never depends on IEEE-754 rounding, breaking ties lexicographically
    by ``tool.id``.
    """
    resolved = _coerce_query(query)
    wanted = len(resolved.domains) + len(resolved.methods)
    candidates: list[RankedCandidate] = []
    for tool in registry.find(resolved):
        caps = tool.capabilities
        if wanted == 0 or caps is None:
            cand_wanted = 0
            declared = 0
            score = 0.0
        else:
            cand_wanted = wanted
            declared = len(caps.domains) + len(expand_methods(caps.methods))
            score = derive_candidate_score(cand_wanted, declared)
        candidates.append(
            RankedCandidate(
                tool=tool,
                score=score,
                wanted=cand_wanted,
                declared=declared,
            )
        )
    candidates.sort(
        key=lambda c: (
            -Fraction(c.wanted, c.declared) if (c.wanted and c.declared) else Fraction(0, 1),
            c.tool.id,
        )
    )
    return candidates


class ShortlistCandidateEvidence(_TaxonomyStrictModel):
    """Integer-only A27P Evidence entry (zero serialized floats for hash-chains)."""

    tool_id: str = Field(min_length=1)
    wanted: int = Field(ge=0)
    declared: int = Field(ge=0)
    domains: tuple[Domain, ...] = ()
    methods: tuple[Method, ...] = ()

    @property
    def score(self) -> float:
        """Derive floating-point specificity on demand without serializing floats."""
        return derive_candidate_score(self.wanted, self.declared)


class CapabilityShortlistEvidence(_TaxonomyStrictModel):
    """Serializable A27P Evidence record capturing query + integer-backed shortlist."""

    query: CapabilityQuery
    candidates: tuple[ShortlistCandidateEvidence, ...]


def build_shortlist_evidence(
    registry: ToolCapabilityRegistry,
    query: CapabilityQuery | Mapping[str, Sequence[str]] | None = None,
) -> CapabilityShortlistEvidence:
    """Capture a deterministic capability query and integer-scored shortlist for A27P."""
    resolved = _coerce_query(query)
    ranked = rank_candidates(registry, resolved)
    entries = tuple(
        ShortlistCandidateEvidence(
            tool_id=item.tool.id,
            wanted=item.wanted,
            declared=item.declared,
            domains=item.tool.capabilities.domains if item.tool.capabilities else (),
            methods=item.tool.capabilities.methods if item.tool.capabilities else (),
        )
        for item in ranked
    )
    return CapabilityShortlistEvidence(query=resolved, candidates=entries)


def canonical_shortlist_json(evidence: CapabilityShortlistEvidence) -> str:
    """Serialize shortlist Evidence as canonical JSON matching TypeScript byte-for-byte."""
    return json.dumps(
        evidence.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
