"""Quarantined Hub metadata and admission-gap reports, never runtime approval."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self

from kernel2027 import canonical_json, sha256_bytes, sha256_text
from pydantic import Field, field_validator, model_validator

from .contracts import StrictModel
from .security import redact_secrets

HubRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
ContentDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,95}\Z")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+/-]{0,159}\Z")


def validate_hub_repository(value: str) -> str:
    """Accept a strict owner/name subset, never URLs, refs, traversal or credentials."""
    if (
        not _REPOSITORY.fullmatch(value)
        or ".." in value
        or "--" in value
        or redact_secrets(value) != value
    ):
        raise ValueError("Invalid public Hub repository identifier.")
    return value


class DiscoveredHubModel(StrictModel):
    """Untrusted search observation, not a pinned or approved model."""

    repository_id: str
    reported_revision: HubRevision | None = None

    _valid_repository = field_validator("repository_id")(validate_hub_repository)


class HubModelCandidate(StrictModel):
    """Metadata-only observation pinned to an API-reported revision; files not downloaded."""

    schema_version: Literal[1] = 1
    repository_id: str
    revision: HubRevision
    observed_at: datetime
    source_response_sha256: ContentDigest
    reported_license: str | None = Field(default=None, max_length=96)
    reported_tags: tuple[str, ...] = Field(default=(), max_length=64)
    reported_files: tuple[str, ...] = Field(default=(), max_length=256)
    disposition: Literal["QUARANTINED"] = "QUARANTINED"
    publisher_identity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"
    license_review: Literal["NOT_REVIEWED"] = "NOT_REVIEWED"
    file_hashes: Literal["NOT_DOWNLOADED_OR_VERIFIED"] = "NOT_DOWNLOADED_OR_VERIFIED"
    routing_eligible: Literal[False] = False

    _valid_repository = field_validator("repository_id")(validate_hub_repository)

    @field_validator("observed_at")
    @classmethod
    def _timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Observation time requires an explicit timezone.")
        return value.astimezone(UTC)

    @field_validator("reported_license")
    @classmethod
    def _license_label(cls, value: str | None) -> str | None:
        if value is not None and (not _LABEL.fullmatch(value) or redact_secrets(value) != value):
            raise ValueError("Invalid license label; raw license text is not accepted here.")
        return value

    @field_validator("reported_tags")
    @classmethod
    def _tag_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not _TAG.fullmatch(v) or redact_secrets(v) != v for v in values):
            raise ValueError("Invalid metadata tag.")
        return values

    @field_validator("reported_files")
    @classmethod
    def _file_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            path = PurePosixPath(value)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
                or path.as_posix() != value
                or "\\" in value
                or len(value) > 256
                or any(ord(c) < 32 for c in value)
                or redact_secrets(value) != value
                or any(
                    p.lower().startswith(".env") or "credential" in p.lower() for p in path.parts
                )
            ):
                raise ValueError("Unsafe metadata file name.")
        if len(values) != len(set(values)):
            raise ValueError("Duplicate file names.")
        return values

    @model_validator(mode="after")
    def _unique_tags(self) -> Self:
        if len(self.reported_tags) != len(set(self.reported_tags)):
            raise ValueError("Duplicate metadata tags.")
        return self

    @property
    def source_url(self) -> str:
        """Return a derived fixed-host metadata reference, never a supplied URL."""
        return f"https://huggingface.co/api/models/{self.repository_id}/revision/{self.revision}"

    @property
    def observation_digest(self) -> str:
        """Reuse the shared digest to bind this observation, not certify model contents."""
        return sha256_text(canonical_json(self.model_dump(mode="json")))


def candidate_from_hub_json(
    payload: dict[str, Any],
    *,
    repository_id: str,
    revision: str,
    response_bytes: bytes,
    observed_at: datetime,
) -> HubModelCandidate:
    """Project public metadata only; all other response content is untrusted and discarded."""
    validate_hub_repository(repository_id)
    if payload.get("id") != repository_id or payload.get("sha") != revision:
        raise ValueError("Hub metadata identity/revision does not match the requested pin.")
    if payload.get("private") is not False or (
        payload.get("gated") is not False and payload.get("gated") is not None
    ):
        raise ValueError("Private, gated or ambiguously public repositories are unsupported.")
    card = payload.get("cardData", {})
    if card is None:
        card = {}
    siblings = payload.get("siblings", [])
    tags = payload.get("tags", [])
    if not isinstance(card, dict) or not isinstance(siblings, list) or not isinstance(tags, list):
        raise ValueError("Unsupported metadata structure.")
    return HubModelCandidate(
        repository_id=repository_id,
        revision=revision,
        observed_at=observed_at,
        source_response_sha256=sha256_bytes(response_bytes),
        reported_license=card.get("license"),
        reported_tags=tuple(tags),
        reported_files=tuple(item["rfilename"] for item in siblings),
    )


class ModelAdmissionGapReport(StrictModel):
    """A deterministic missing-proof checklist, not an approval engine or benchmark."""

    observation_digest: ContentDigest
    repository_id: str
    revision: HubRevision
    status: Literal["EVIDENCE_REQUIRED"] = "EVIDENCE_REQUIRED"
    routing_eligible: Literal[False] = False
    missing_proofs: tuple[str, ...]
    metadata_risk_flags: tuple[str, ...]


def assess_model_candidate(candidate: HubModelCandidate) -> ModelAdmissionGapReport:
    """Refuse admission from metadata alone, including license and safetensors claims."""
    flags = []
    if candidate.reported_license is None:
        flags.append("license_label_unknown")
    if not candidate.reported_files:
        flags.append("file_inventory_unknown")
    if any(
        PurePosixPath(p).suffix.lower() in {".bin", ".pt", ".pth", ".pkl", ".pickle"}
        for p in candidate.reported_files
    ):
        flags.append("unsafe_deserialization_assets_may_be_present")
    if any(p.endswith(".py") for p in candidate.reported_files):
        flags.append("repository_code_requires_independent_review")
    return ModelAdmissionGapReport(
        observation_digest=candidate.observation_digest,
        repository_id=candidate.repository_id,
        revision=candidate.revision,
        missing_proofs=(
            "publisher_identity_and_revision_authenticity",
            "license_terms_and_use_case_review",
            "download_authorization_and_pinned_file_hashes",
            "independent_security_review",
            "measured_resource_fit",
            "independent_versioned_benchmark",
            "isolated_runtime_evidence",
            "known_zero_cost_and_explicit_execution_authority",
            "existing_human_approval_and_revocation_checks",
        ),
        metadata_risk_flags=tuple(flags),
    )
