"""Compare quarantined metadata observations, without granting trust or routing rights."""

from __future__ import annotations

from typing import Literal

from .contracts import StrictModel
from .hub_intelligence import ContentDigest, HubModelCandidate, HubRevision, assess_model_candidate


class HubMetadataChangeReport(StrictModel):
    """Sourced metadata delta only; neither file-integrity proof nor admission decision."""

    repository_id: str
    baseline_observation_digest: ContentDigest
    current_observation_digest: ContentDigest
    baseline_revision: HubRevision
    current_revision: HubRevision
    same_revision: bool
    source_response_changed: bool
    changed_metadata_fields: tuple[str, ...]
    license_delta: Literal["UNCHANGED", "CHANGED", "UNKNOWN"]
    added_metadata_risk_flags: tuple[str, ...]
    removed_metadata_risk_flags: tuple[str, ...]
    status: Literal[
        "NO_METADATA_CHANGE",
        "REVISION_CHANGED",
        "SAME_PIN_METADATA_CHANGED",
        "SAME_PIN_RESPONSE_CHANGED",
    ]
    evidence_review_required: Literal[True] = True
    routing_eligible: Literal[False] = False


def compare_hub_observations(
    baseline: HubModelCandidate, current: HubModelCandidate
) -> HubMetadataChangeReport:
    """Compare explicit observations, never infer authenticity, causality or license rights.

    Same-pin changes require investigation, not an assertion of model-file tampering:
    Hub metadata and response bytes may legitimately change outside pinned files.
    File/tag order is ignored in semantic deltas; raw-byte changes remain visible.
    Both observations remain in the existing candidate store under separate digests.
    """
    if baseline.repository_id != current.repository_id:
        raise ValueError("Metadata comparison requires the same repository.")
    if current.observed_at < baseline.observed_at:
        raise ValueError("Current observation must not predate its baseline.")
    changed = []
    if baseline.reported_license != current.reported_license:
        changed.append("reported_license")
    if set(baseline.reported_tags) != set(current.reported_tags):
        changed.append("reported_tags")
    if set(baseline.reported_files) != set(current.reported_files):
        changed.append("reported_files")
    same_pin = baseline.revision == current.revision
    response_changed = baseline.source_response_sha256 != current.source_response_sha256
    status: Literal[
        "NO_METADATA_CHANGE",
        "REVISION_CHANGED",
        "SAME_PIN_METADATA_CHANGED",
        "SAME_PIN_RESPONSE_CHANGED",
    ]
    if not same_pin:
        status = "REVISION_CHANGED"
    elif changed:
        status = "SAME_PIN_METADATA_CHANGED"
    elif response_changed:
        status = "SAME_PIN_RESPONSE_CHANGED"
    else:
        status = "NO_METADATA_CHANGE"
    license_delta: Literal["UNCHANGED", "CHANGED", "UNKNOWN"]
    if "reported_license" in changed:
        license_delta = "CHANGED"
    elif current.reported_license is None:
        license_delta = "UNKNOWN"
    else:
        license_delta = "UNCHANGED"
    before_flags = set(assess_model_candidate(baseline).metadata_risk_flags)
    after_flags = set(assess_model_candidate(current).metadata_risk_flags)
    return HubMetadataChangeReport(
        repository_id=current.repository_id,
        baseline_observation_digest=baseline.observation_digest,
        current_observation_digest=current.observation_digest,
        baseline_revision=baseline.revision,
        current_revision=current.revision,
        same_revision=same_pin,
        source_response_changed=response_changed,
        changed_metadata_fields=tuple(changed),
        license_delta=license_delta,
        added_metadata_risk_flags=tuple(sorted(after_flags - before_flags)),
        removed_metadata_risk_flags=tuple(sorted(before_flags - after_flags)),
        status=status,
    )
