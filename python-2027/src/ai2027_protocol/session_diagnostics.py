"""Read-only, content-minimized diagnostics over existing Studio session snapshots.

This is a structural consistency inspection, not a ledger verifier, performance
benchmark, approval, memory admission or evidence of product success. It does not
read files, call tools, retry effects, instantiate providers or write any state.
"""

from __future__ import annotations

import csv
import io
import math
from collections import Counter
from typing import Literal

from kernel2027 import canonical_json, sha256_text
from pydantic import Field

from .contracts import StrictModel
from .session_state import AgentSessionState

MAX_DIAGNOSTIC_STEPS = 4096
MAX_CALLS_PER_STEP = 128
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024


class TraceStepMetric(StrictModel):
    """Numbers only; tool names, arguments, output and planning text are excluded."""

    row: int = Field(ge=1)
    step: int = Field(ge=1, le=MAX_DIAGNOSTIC_STEPS)
    elapsed_ms: float = Field(ge=0, allow_inf_nan=False)
    invocation_count: int = Field(ge=0)
    outcome_count: int = Field(ge=0)
    failed_outcomes: int = Field(ge=0)
    false_policy_checks: int = Field(ge=0)
    slow: bool


class SessionTraceDiagnostics(StrictModel):
    """Sourced structural observations, deliberately without an approval/success flag."""

    schema_version: Literal[1] = 1
    canonical_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_status: Literal["idle", "running", "completed", "aborted", "failed"]
    scope: Literal["RECORDED_SESSION_STRUCTURE_ONLY"] = "RECORDED_SESSION_STRUCTURE_ONLY"
    status: Literal["NO_TRACE", "FINDINGS", "NO_FINDINGS_IN_RECORDED_TRACE"]
    slow_step_ms: float = Field(gt=0, allow_inf_nan=False)
    recorded_step_elapsed_sum_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    missing_step_numbers: tuple[int, ...]
    duplicate_step_numbers: tuple[int, ...]
    out_of_order: bool
    checkpoint_matches_recorded_tail: bool
    findings: tuple[str, ...]
    steps: tuple[TraceStepMetric, ...]
    ledger_integrity: Literal["NOT_CHECKED"] = "NOT_CHECKED"
    artifact_contents: Literal["NOT_CHECKED"] = "NOT_CHECKED"
    execution_authority: Literal["NOT_GRANTED"] = "NOT_GRANTED"
    memory_admission: Literal["NOT_GRANTED"] = "NOT_GRANTED"


def inspect_session_trace(
    state: AgentSessionState, *, slow_step_ms: float = 1000.0
) -> SessionTraceDiagnostics:
    """Inspect a caller-selected snapshot without mutating it or disclosing text.

    The digest binds the complete validated snapshot's canonical JSON (not raw
    session.json bytes or a trusted signer). Missing rows are detectable only
    relative to recorded step numbers, not to unobserved execution. Duplicate
    tool names lack call IDs, so tool matching checks a multiset, not causality.
    """
    if (
        type(slow_step_ms) not in {int, float}
        or not math.isfinite(slow_step_ms)
        or not 0 < slow_step_ms <= 3_600_000
    ):
        raise ValueError("DIAGNOSTIC_INVALID_SLOW_THRESHOLD")
    if len(state.steps) > MAX_DIAGNOSTIC_STEPS or any(
        step.step > MAX_DIAGNOSTIC_STEPS
        or len(step.invocations) > MAX_CALLS_PER_STEP
        or len(step.outcomes) > MAX_CALLS_PER_STEP
        for step in state.steps
    ):
        raise ValueError("DIAGNOSTIC_TRACE_LIMIT")
    try:
        # Revalidate untrusted model_copy updates; errors must not echo snapshot contents.
        source = AgentSessionState.model_validate(state.model_dump())
        payload = canonical_json(source.model_dump(mode="json"))
        if len(payload.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
            raise ValueError("Snapshot is too large.")
    except (ValueError, TypeError, OverflowError):
        raise ValueError("DIAGNOSTIC_INVALID_OR_OVERSIZED_SNAPSHOT") from None

    numbers = [step.step for step in source.steps]
    counts = Counter(numbers)
    missing = tuple(i for i in range(1, max(numbers, default=0) + 1) if i not in counts)
    duplicate = tuple(sorted(n for n, count in counts.items() if count > 1))
    out_of_order = numbers != sorted(numbers)
    checkpoint_matches = source.checkpoint_step == (numbers[-1] if numbers else 0)
    findings = []
    if missing:
        findings.append("MISSING_STEP_NUMBERS")
    if duplicate:
        findings.append("DUPLICATE_STEP_NUMBERS")
    if out_of_order:
        findings.append("OUT_OF_ORDER_STEP_NUMBERS")
    if not checkpoint_matches:
        findings.append("CHECKPOINT_TAIL_MISMATCH")
    metrics = []
    for row, step in enumerate(source.steps, start=1):
        if Counter(inv.tool for inv in step.invocations) != Counter(o.tool for o in step.outcomes):
            findings.append("INVOCATION_OUTCOME_MULTISET_MISMATCH")
        if any(out.ok and not all(out.policy_checks.values()) for out in step.outcomes):
            findings.append("OUTCOME_OK_WITH_FALSE_POLICY_CHECK")
        failures = sum(not out.ok for out in step.outcomes)
        if failures and source.status == "completed":
            findings.append("COMPLETED_WITH_RECORDED_TOOL_FAILURES")
        slow = step.latency_ms >= slow_step_ms
        if slow:
            findings.append("SLOW_RECORDED_STEP")
        metrics.append(
            TraceStepMetric(
                row=row,
                step=step.step,
                elapsed_ms=step.latency_ms,
                invocation_count=len(step.invocations),
                outcome_count=len(step.outcomes),
                failed_outcomes=failures,
                false_policy_checks=sum(
                    not passed for out in step.outcomes for passed in out.policy_checks.values()
                ),
                slow=slow,
            )
        )
    elapsed_sum = sum(step.latency_ms for step in source.steps)
    if not math.isfinite(elapsed_sum):
        findings.append("RECORDED_ELAPSED_SUM_OVERFLOW")
    status: Literal["NO_TRACE", "FINDINGS", "NO_FINDINGS_IN_RECORDED_TRACE"]
    status = "FINDINGS" if findings else "NO_FINDINGS_IN_RECORDED_TRACE" if metrics else "NO_TRACE"
    return SessionTraceDiagnostics(
        canonical_snapshot_sha256=sha256_text(payload),
        source_status=source.status,
        status=status,
        slow_step_ms=slow_step_ms,
        recorded_step_elapsed_sum_ms=elapsed_sum
        if metrics and math.isfinite(elapsed_sum)
        else None,
        missing_step_numbers=missing,
        duplicate_step_numbers=duplicate,
        out_of_order=out_of_order,
        checkpoint_matches_recorded_tail=checkpoint_matches,
        findings=tuple(dict.fromkeys(findings)),
        steps=tuple(metrics),
    )


def render_trace_diagnostics_json(report: SessionTraceDiagnostics) -> str:
    """Serialize only minimized report fields, without writing files or making requests."""
    return canonical_json(report.model_dump(mode="json")) + "\n"


def render_trace_diagnostics_csv(report: SessionTraceDiagnostics) -> str:
    """Return numeric metric rows only, avoiding untrusted/formula-capable text cells.

    JSON is the complete report; CSV is a metrics projection, not a proof verdict.
    Its snapshot digest/row keys link metrics to the source; all text is fixed or
    a hex digest. Neither serializer includes free-form snapshot content.
    """
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        [
            "canonical_snapshot_sha256",
            "row",
            "step",
            "elapsed_ms",
            "invocation_count",
            "outcome_count",
            "failed_outcomes",
            "false_policy_checks",
            "slow",
        ]
    )
    for metric in report.steps:
        writer.writerow(
            [
                report.canonical_snapshot_sha256,
                metric.row,
                metric.step,
                metric.elapsed_ms,
                metric.invocation_count,
                metric.outcome_count,
                metric.failed_outcomes,
                metric.false_policy_checks,
                int(metric.slow),
            ]
        )
    return output.getvalue()
