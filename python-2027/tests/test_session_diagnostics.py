"""Offline structural diagnostics, minimized exports and real SessionStore readback."""

from __future__ import annotations

import csv
import io
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ai2027_protocol.agent import AgentTaskRequest, AutonomousAgent
from ai2027_protocol.ai_providers import DeterministicFallbackProvider
from ai2027_protocol.contracts import ProviderKind, ToolInvocation
from ai2027_protocol.planner_engine import PlannerDecision
from ai2027_protocol.router import FreeFirstRouter
from ai2027_protocol.session_diagnostics import (
    MAX_DIAGNOSTIC_STEPS,
    SessionTraceDiagnostics,
    inspect_session_trace,
    render_trace_diagnostics_csv,
    render_trace_diagnostics_json,
)
from ai2027_protocol.session_state import AgentSessionState, AgentStepTrace
from ai2027_protocol.session_store import SessionStore
from ai2027_protocol.telemetry import ObservabilityRuntime
from ai2027_protocol.tools import ToolExecutor, ToolOutcome

MARKER = "PRIVATE_FIXTURE_CONTENT_NOT_FOR_EXPORT"


def snapshot(numbers: tuple[int, ...] = (1, 2)) -> AgentSessionState:
    return AgentSessionState(
        session_id="sess_diagnostics01",
        title=MARKER,
        created_at="2026-12-03T00:00:00+00:00",
        updated_at="2026-12-03T00:00:00+00:00",
        status="completed",
        task=MARKER,
        final_answer=MARKER,
        steps=tuple(
            AgentStepTrace(
                step=n,
                thought=MARKER,
                invocations=(ToolInvocation(tool="workspace.read_file", args={"path": MARKER}),),
                outcomes=(
                    ToolOutcome(
                        tool="workspace.read_file",
                        ok=True,
                        summary=MARKER,
                        output=MARKER,
                        error=MARKER,
                    ),
                ),
                latency_ms=10,
            )
            for n in numbers
        ),
        checkpoint_step=numbers[-1] if numbers else 0,
    )


def test_clean_recorded_trace_is_not_execution_or_memory_approval() -> None:
    state = snapshot()
    before = state.model_dump_json()
    report = inspect_session_trace(state)
    assert report.status == "NO_FINDINGS_IN_RECORDED_TRACE"
    assert report.recorded_step_elapsed_sum_ms == 20
    assert report.checkpoint_matches_recorded_tail
    assert report.findings == () and not report.out_of_order
    assert report.ledger_integrity == report.artifact_contents == "NOT_CHECKED"
    assert report.execution_authority == report.memory_admission == "NOT_GRANTED"
    assert state.model_dump_json() == before
    assert (
        SessionTraceDiagnostics.model_validate_json(render_trace_diagnostics_json(report)) == report
    )
    assert inspect_session_trace(state) == report
    with pytest.raises(ValidationError):
        SessionTraceDiagnostics.model_validate(
            {**report.model_dump(), "execution_authority": "GRANTED"}
        )
    field = "status"
    with pytest.raises(ValidationError):
        setattr(report, field, "PROVEN")


def test_empty_session_is_no_trace_not_success() -> None:
    report = inspect_session_trace(snapshot(()))
    assert report.status == "NO_TRACE" and report.steps == ()
    assert report.recorded_step_elapsed_sum_ms is None
    assert len(list(csv.reader(io.StringIO(render_trace_diagnostics_csv(report))))) == 1


@pytest.mark.parametrize(
    "numbers,missing,duplicates,out_of_order",
    [
        ((1, 3), (2,), (), False),
        ((1, 1), (), (1,), False),
        ((2, 1), (), (), True),
        ((3, 3, 1), (2,), (3,), True),
    ],
)
def test_gaps_duplicates_and_order_are_detected(
    numbers: tuple[int, ...],
    missing: tuple[int, ...],
    duplicates: tuple[int, ...],
    out_of_order: bool,
) -> None:
    report = inspect_session_trace(snapshot(numbers))
    assert report.status == "FINDINGS"
    assert report.missing_step_numbers == missing
    assert report.duplicate_step_numbers == duplicates
    assert report.out_of_order == out_of_order


@pytest.mark.parametrize("numbers", [(), (1, 2)])
def test_checkpoint_mismatch_is_a_finding(numbers: tuple[int, ...]) -> None:
    state = snapshot(numbers).model_copy(update={"checkpoint_step": 20})
    report = inspect_session_trace(state)
    assert not report.checkpoint_matches_recorded_tail
    assert "CHECKPOINT_TAIL_MISMATCH" in report.findings


@pytest.mark.parametrize("tools", [("workspace.read_file", "other.tool"), ()])
def test_mismatched_tool_multisets_cannot_pass_as_complete(tools: tuple[str, ...]) -> None:
    original = snapshot((1,))
    step = original.steps[0].model_copy(
        update={
            "outcomes": tuple(ToolOutcome(tool=tool, ok=True, summary=MARKER) for tool in tools)
        }
    )
    report = inspect_session_trace(original.model_copy(update={"steps": (step,)}))
    assert "INVOCATION_OUTCOME_MULTISET_MISMATCH" in report.findings


def test_false_policy_checks_and_failed_tools_remain_findings_not_raw_error_text() -> None:
    state = snapshot((1, 2))
    failed = state.steps[0].outcomes[0].model_copy(update={"ok": False})
    contradicted = state.steps[1].outcomes[0].model_copy(update={"policy_checks": {MARKER: False}})
    report = inspect_session_trace(
        state.model_copy(
            update={
                "steps": (
                    state.steps[0].model_copy(update={"outcomes": (failed,)}),
                    state.steps[1].model_copy(update={"outcomes": (contradicted,)}),
                )
            }
        )
    )
    assert report.steps[0].failed_outcomes == 1 and report.steps[1].false_policy_checks == 1
    assert set(report.findings) == {
        "COMPLETED_WITH_RECORDED_TOOL_FAILURES",
        "OUTCOME_OK_WITH_FALSE_POLICY_CHECK",
    }
    assert MARKER not in render_trace_diagnostics_json(report)


def test_slow_threshold_and_numeric_csv_export_do_not_leak_content_or_formulas() -> None:
    state = snapshot((1,))
    tool = '=HYPERLINK("https://evil.invalid")'
    original_step = state.steps[0]
    state = state.model_copy(
        update={
            "steps": (
                original_step.model_copy(
                    update={
                        "invocations": (ToolInvocation(tool=tool, args={MARKER: MARKER}),),
                        "outcomes": (
                            ToolOutcome(tool=tool, ok=True, summary=MARKER, output=MARKER),
                        ),
                    }
                ),
            )
        }
    )
    report = inspect_session_trace(state, slow_step_ms=10)
    assert report.findings == ("SLOW_RECORDED_STEP",) and report.steps[0].slow
    json_text, csv_text = (
        render_trace_diagnostics_json(report),
        render_trace_diagnostics_csv(report),
    )
    for raw in (
        MARKER,
        state.session_id,
        tool,
        "evil.invalid",
        "thought",
        "summary",
        "final_answer",
    ):
        assert raw not in json_text and raw not in csv_text
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["slow"] == "1" and float(rows[0]["elapsed_ms"]) == 10
    assert rows[0]["canonical_snapshot_sha256"] == report.canonical_snapshot_sha256
    assert all(not cell.startswith(("=", "+", "-", "@", "\t")) for cell in rows[0].values())


@pytest.mark.parametrize("threshold", [0, -1, float("nan"), float("inf"), True, "10", 3_600_001])
def test_invalid_threshold_rejected_safely(threshold: Any) -> None:
    with pytest.raises(ValueError, match="INVALID_SLOW_THRESHOLD"):
        inspect_session_trace(snapshot(), slow_step_ms=threshold)


@pytest.mark.parametrize("number", [-1.0, float("nan"), float("inf")])
def test_invalid_snapshot_durations_rejected_without_echoing_content(number: float) -> None:
    state = snapshot((1,))
    corrupted = state.model_copy(
        update={"steps": (state.steps[0].model_copy(update={"latency_ms": number}),)}
    )
    with pytest.raises(ValueError, match="INVALID_OR_OVERSIZED_SNAPSHOT") as error:
        inspect_session_trace(corrupted)
    assert MARKER not in str(error.value)


def test_oversized_snapshot_and_trace_limits_do_not_trigger_unbounded_gap_allocation() -> None:
    state = snapshot((1,))
    with pytest.raises(ValueError, match="INVALID_OR_OVERSIZED"):
        inspect_session_trace(state.model_copy(update={"task": "x" * (2 * 1024 * 1024 + 1)}))
    too_high = state.steps[0].model_copy(update={"step": MAX_DIAGNOSTIC_STEPS + 1})
    too_many_calls = state.steps[0].model_copy(
        update={"invocations": state.steps[0].invocations * 129}
    )
    too_many_outcomes = state.steps[0].model_copy(
        update={"outcomes": state.steps[0].outcomes * 129}
    )
    for steps in (
        (too_high,),
        (too_many_calls,),
        (too_many_outcomes,),
        state.steps * (MAX_DIAGNOSTIC_STEPS + 1),
    ):
        with pytest.raises(ValueError, match="TRACE_LIMIT"):
            inspect_session_trace(state.model_copy(update={"steps": steps}))


def test_finite_elapsed_values_cannot_overflow_the_report_sum() -> None:
    state = snapshot()
    steps = tuple(step.model_copy(update={"latency_ms": 1e308}) for step in state.steps)
    report = inspect_session_trace(state.model_copy(update={"steps": steps}))
    assert report.recorded_step_elapsed_sum_ms is None
    assert "RECORDED_ELAPSED_SUM_OVERFLOW" in report.findings
    assert "Infinity" not in render_trace_diagnostics_json(report)


def test_digest_binds_private_snapshot_changes_without_exporting_them() -> None:
    baseline = snapshot()
    changed = baseline.model_copy(update={"task": MARKER + "_changed"})
    before, after = inspect_session_trace(baseline), inspect_session_trace(changed)
    assert before.canonical_snapshot_sha256 != after.canonical_snapshot_sha256
    assert before.steps == after.steps
    assert MARKER not in render_trace_diagnostics_json(after)


def test_actual_session_store_reopen_and_fresh_process_diagnostic_readback(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "studio", lease_mode="enforce")
    state = snapshot((1, 3))
    store.save_sync(state)
    source_path = store.session_dir(state.session_id) / "session.json"
    original = source_path.read_bytes()
    reopened = SessionStore(tmp_path / "studio", lease_mode="enforce")
    report = inspect_session_trace(reopened.load_sync(state.session_id))
    report_path = tmp_path / "report.json"
    csv_path = tmp_path / "report.csv"
    report_path.write_text(render_trace_diagnostics_json(report))
    csv_path.write_text(render_trace_diagnostics_csv(report))
    script = """
import csv, json, sys
from pathlib import Path
from ai2027_protocol.session_store import SessionStore
from ai2027_protocol.session_diagnostics import inspect_session_trace, render_trace_diagnostics_json
root, sid, report_path, csv_path = sys.argv[1:]
report = inspect_session_trace(SessionStore(Path(root), lease_mode="enforce").load_sync(sid))
assert render_trace_diagnostics_json(report) == Path(report_path).read_text()
assert json.loads(Path(report_path).read_text())["missing_step_numbers"] == [2]
assert len(list(csv.DictReader(Path(csv_path).open()))) == 2
assert report.execution_authority == report.memory_admission == "NOT_GRANTED"
print("fresh process diagnostic JSON/CSV readback PASS")
"""
    result = subprocess.run(  # noqa: S603 -- fixed local interpreter and trusted test script
        [
            sys.executable,
            "-c",
            script,
            str(tmp_path / "studio"),
            state.session_id,
            str(report_path),
            str(csv_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    assert result.returncode == 0, result.stderr
    assert "readback PASS" in result.stdout
    assert source_path.read_bytes() == original
    assert not (tmp_path / "studio" / "memory.db").exists()


class _LocalListPlanner:
    async def decide(
        self,
        *,
        task: str,
        step_num: int,
        max_steps: int,
        history_summary: str,
        artifacts: Sequence[str],
        memory_context: str,
        tool_executor: ToolExecutor,
        preferred_provider: ProviderKind | None,
        allow_remote: bool,
    ) -> tuple[PlannerDecision, str, str, bool]:
        decision = (
            PlannerDecision(
                actions=(ToolInvocation(tool="workspace.list_files", args={"path": "."}),),
            )
            if step_num == 1
            else PlannerDecision(final_answer="Scripted local list done")
        )
        return decision, "deterministic", "scripted-test-planner", True


async def test_existing_agent_local_list_session_feeds_diagnostics_without_new_runtime(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "fixture.txt").write_text("local fixture")
    store = SessionStore(tmp_path / "studio", lease_mode="enforce")
    created = store.create_session(title="Diagnostics integration")
    agent = AutonomousAgent(
        workspace_root=workspace,
        session_store=store,
        router=FreeFirstRouter(providers=[DeterministicFallbackProvider()]),
        planner=_LocalListPlanner(),
        telemetry=ObservabilityRuntime(),
        read_only=True,
    )
    events = [
        event
        async for event in agent.stream_run(
            created.session_id,
            AgentTaskRequest(task="List local fixture", max_steps=2, allow_remote=False),
        )
    ]
    assert events[-1].event == "final"
    loaded = store.load_sync(created.session_id)
    report = inspect_session_trace(loaded, slow_step_ms=3_600_000)
    # Existing agent does not append a tool-free final decision as a trace row.
    assert len(report.steps) == 1 and report.steps[0].outcome_count == 1
    assert report.steps[0].failed_outcomes == 0
    assert report.status == "NO_FINDINGS_IN_RECORDED_TRACE"
    assert report.ledger_integrity == "NOT_CHECKED"
    assert report.memory_admission == report.execution_authority == "NOT_GRANTED"
    assert "fixture.txt" not in render_trace_diagnostics_json(report)
