"""CELIA.SH 2027 subsystem mapping, research classification, errors, and topic config."""

from __future__ import annotations

import re
import tomllib
from enum import StrEnum
from pathlib import Path

from pydantic import Field, field_validator

from .contracts import StrictModel

_TOPIC_ID = re.compile(r"^[a-z][a-z0-9-]{1,48}$")
_TOPIC_KEYWORD = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 ._+\-]{0,79}$")
_CATEGORY = re.compile(r"^[a-z]{2,8}\.[A-Z]{2,4}$")


class ResearchError(RuntimeError):
    """Base class for expected, sanitized research-radar refusals."""


class ResearchInputError(ResearchError):
    """An identifier, topic, or request is outside the supported contract."""


class ResearchSourceUnavailableError(ResearchError):
    """A fixed upstream source did not return a bounded, valid response."""


class ResearchSourceNotFoundError(ResearchError):
    """A valid identifier was not present in its selected academic source."""


class ResearchConfigurationError(ResearchError):
    """Research topics configuration is missing or invalid."""


class PeerReviewStatus(StrEnum):
    """Source-evidenced peer-review state; preprints never default to peer-reviewed."""

    PEER_REVIEWED = "peer_reviewed"
    PREPRINT = "preprint"
    UNVERIFIED = "unverified"


class ResearchClassification(StrEnum):
    """Primary engineering taxonomy separating designs, algorithms, and benchmarks."""

    ARCHITECTURE = "Architecture"
    ALGORITHM = "Algorithm"
    BENCHMARK = "Benchmark"
    SECURITY = "Security"
    MEMORY = "Memory"


class CeliaComponent(StrEnum):
    """Target CELIA.SH 2027 / AI-2027 subsystem served by a verified paper."""

    COGNITIVE_CORE = "CELIA Cognitive Core"
    BROWSER_RUNTIME = "Browser Runtime"
    COMPUTER_RUNTIME = "Computer Runtime"
    CODING_ENGINE = "Coding Engine"
    MEMORY_OS = "Memory OS"
    SKILL_EVOLUTION = "Skill Evolution"
    SECURITY_GATEWAY = "Security Gateway"
    SCIENTIFIC_INTELLIGENCE = "Scientific Intelligence"
    EVALUATION_ENGINE = "Evaluation Engine"


class IntakeWave(StrEnum):
    """Phased intake wave ordering foundational, follow-on, and 2026 PCA research."""

    CORE_12 = "core_12"
    NEXT_WAVE = "next_wave"
    PCA_2026 = "pca_2026"


class ResearchCuration(StrictModel):
    """Local CELIA.SH subsystem mapping and classification kept separate from source facts."""

    short_name: str = Field(min_length=2, max_length=80)
    classification: ResearchClassification
    celia_components: tuple[CeliaComponent, ...] = Field(min_length=1, max_length=9)
    intake_wave: IntakeWave = IntakeWave.CORE_12
    priority_rank: int | None = Field(default=None, ge=1, le=500)

    @field_validator("short_name")
    @classmethod
    def normalize_short_name(cls, value: str) -> str:
        """Normalize display label whitespace and reject blank names."""
        clean = " ".join(value.split())
        if len(clean) < 2:
            raise ValueError("short_name must contain at least two visible characters.")
        return clean

    @field_validator("celia_components")
    @classmethod
    def deduplicate_components(
        cls, values: tuple[CeliaComponent, ...]
    ) -> tuple[CeliaComponent, ...]:
        """Preserve caller order while removing duplicate subsystem links."""
        unique = tuple(dict.fromkeys(values))
        if not unique:
            raise ValueError("At least one CELIA.SH component is required.")
        return unique


class ResearchTopic(StrictModel):
    """Allow-listed project interest used to constrain search relevance."""

    id: str = Field(min_length=2, max_length=49)
    name: str = Field(min_length=2, max_length=100)
    priority: int = Field(ge=1, le=5)
    categories: tuple[str, ...] = Field(min_length=1, max_length=12)
    keywords: tuple[str, ...] = Field(min_length=1, max_length=12)
    relevance_note: str = Field(min_length=8, max_length=500)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Restrict topic IDs to URL/config-safe slugs."""
        if not _TOPIC_ID.fullmatch(value):
            raise ValueError("Topic ID must be a lower-case slug.")
        return value

    @field_validator("categories")
    @classmethod
    def validate_categories(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Allow only arXiv category tokens, not query-language fragments."""
        clean = tuple(dict.fromkeys(item.strip() for item in values))
        if not clean or any(not _CATEGORY.fullmatch(item) for item in clean):
            raise ValueError("Categories must be arXiv category codes such as cs.AI.")
        return clean

    @field_validator("keywords")
    @classmethod
    def validate_keywords(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        """Keep terms safe for quoted arXiv search expressions."""
        clean = tuple(dict.fromkeys(" ".join(item.split()) for item in values))
        if not clean or any(not _TOPIC_KEYWORD.fullmatch(item) for item in values):
            raise ValueError("Keywords contain unsupported search syntax.")
        return clean


def load_research_topics(path: Path) -> tuple[ResearchTopic, ...]:
    """Load and strictly validate the local TOML topic allow-list."""
    try:
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ResearchConfigurationError("Research topics configuration is unavailable.") from exc
    if set(parsed) != {"topic"} or not isinstance(parsed.get("topic"), list):
        raise ResearchConfigurationError(
            "Research topics TOML must contain only [[topic]] entries."
        )
    try:
        topics = tuple(ResearchTopic.model_validate(item) for item in parsed["topic"])
    except (TypeError, ValueError) as exc:
        raise ResearchConfigurationError(
            "Research topics configuration failed validation."
        ) from exc
    ids = [topic.id for topic in topics]
    if not topics or len(ids) != len(set(ids)):
        raise ResearchConfigurationError("Research topics must be non-empty and have unique IDs.")
    return tuple(sorted(topics, key=lambda topic: (topic.priority, topic.id)))


def build_arxiv_query(topic: ResearchTopic) -> str:
    """Build a bounded arXiv query using only validated local topic terms."""
    keyword_query = " OR ".join(f'all:"{keyword}"' for keyword in topic.keywords)
    category_query = " OR ".join(f"cat:{category}" for category in topic.categories)
    return f"({keyword_query}) AND ({category_query})"
