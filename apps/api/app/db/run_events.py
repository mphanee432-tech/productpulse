"""POC-10: Persisted investigation runs, ordered SSE event store, and wire formatting."""

from __future__ import annotations

import json
import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor

REPO_ROOT = Path(__file__).resolve().parents[4]
INVESTIGATION_EVENTS_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0004_v0_investigation_events.sql"
)


class RunEventRecord(BaseModel):
    """Single ordered event persisted for an investigation run."""

    sequence: int = Field(ge=1)
    event_type: str
    event_payload: dict[str, Any]
    created_at: str


class RunEventsSnapshot(BaseModel):
    """Replay snapshot returned by GET /investigations/{investigation_id}/events."""

    investigation_id: str
    workspace_id: str
    status: str
    events: list[RunEventRecord] = Field(default_factory=list)
    result_payload: dict[str, Any] | None = None


class InvestigationRunSummary(BaseModel):
    """Lightweight persisted investigation summary for history list & Overview widget."""

    id: str
    workspace_id: str
    query: str
    execution_mode: str
    status: str
    created_at: str
    completed_at: str | None = None
    evidence_count: int = 0
    total_latency_ms: float | None = None
    loop_exit_reason: str | None = None
    summary_preview: str | None = None


class InvestigationRunDetail(BaseModel):
    """Full persisted investigation detail with validated result payload and ordered events."""

    id: str
    workspace_id: str
    query: str
    execution_mode: str
    status: str
    created_at: str
    completed_at: str | None = None
    result_payload: dict[str, Any] | None = None
    events: list[RunEventRecord] = Field(default_factory=list)


class ControlCenterModeBreakdown(BaseModel):
    single_agent: int = 0
    fixed_workflow: int = 0
    multi_agent: int = 0
    other: int = 0


class ControlCenterRunSummary(BaseModel):
    """Sanitized run telemetry row for M11 Agent Control Center."""

    id: str
    workspace_id: str
    query: str
    execution_mode: str
    status: str
    created_at: str
    completed_at: str | None = None
    total_latency_ms: float | None = None
    total_tokens: int | None = None
    llm_calls: int = 0
    retries: int = 0
    loop_exit_reason: str | None = None
    frozen_nodes_reused: list[str] = Field(default_factory=list)
    provider: str | None = None
    actual_model: str | None = None


class ControlCenterOverview(BaseModel):
    """Workspace-scoped operational telemetry overview for M11 Agent Control Center."""

    workspace_id: str
    total_runs: int = 0
    completed_runs: int = 0
    partial_runs: int = 0
    failed_runs: int = 0
    running_runs: int = 0
    mode_breakdown: ControlCenterModeBreakdown = Field(
        default_factory=ControlCenterModeBreakdown
    )
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    total_tokens: int = 0
    total_llm_calls: int = 0
    total_retries: int = 0
    repeated_failure_escalations: int = 0
    cost_usd_total: float | None = None
    cost_status: Literal["measured", "unavailable_free_tier", "mixed"] = "unavailable_free_tier"
    failure_categories: dict[str, int] = Field(default_factory=dict)
    recent_runs: list[ControlCenterRunSummary] = Field(default_factory=list)


class SanitizedTimelineStep(BaseModel):
    """Secret-free, prompt-free timeline step derived from `run_events`."""

    sequence: int
    stage: str
    event_type: str
    status: str
    created_at: str
    elapsed_ms: float | None = None
    summary: str


class GovernanceChecklist(BaseModel):
    """Deterministic governance verification summary for an investigation run."""

    workspace_access_verified: bool = True
    citations_validated: bool = False
    budget_respected: bool = True
    guardrails_passed: bool = False
    loop_exit_reason: str | None = None
    frozen_nodes_reused: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ControlCenterRunDetail(BaseModel):
    """Sanitized run inspector payload for M11 Agent Control Center."""

    id: str
    workspace_id: str
    query: str
    execution_mode: str
    status: str
    created_at: str
    completed_at: str | None = None
    total_latency_ms: float | None = None
    total_tokens: int | None = None
    llm_calls: int = 0
    retries: int = 0
    provider: str | None = None
    actual_model: str | None = None
    cost_status: Literal["measured", "unavailable_free_tier", "mixed"] = "unavailable_free_tier"
    loop_exit_reason: str | None = None
    frozen_nodes_reused: list[str] = Field(default_factory=list)
    governance: GovernanceChecklist
    timeline: list[SanitizedTimelineStep] = Field(default_factory=list)
    tools_called: list[dict[str, Any]] = Field(default_factory=list)


def _nearest_rank_percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil((percentile / 100.0) * len(ordered)))
    return round(ordered[min(rank - 1, len(ordered) - 1)], 2)


def _extract_trace_metrics(raw_payload: Any) -> dict[str, Any]:
    if not isinstance(raw_payload, dict):
        return {}
    trace = raw_payload.get("execution_trace")
    if not isinstance(trace, dict):
        return {}
    raw_llm = trace.get("llm_calls")
    llm: dict[str, Any] = raw_llm if isinstance(raw_llm, dict) else {}
    raw_lat = trace.get("total_latency_ms")
    raw_tok = llm.get("total_tokens")
    raw_calls = llm.get("count")
    raw_retries = trace.get("synthesis_retries")
    if raw_retries is None:
        raw_retries = llm.get("retries")
    raw_cost = trace.get("cost_usd")
    raw_tools = trace.get("tools_called")
    safe_tools: list[dict[str, Any]] = []
    if isinstance(raw_tools, list):
        for tool in raw_tools:
            if isinstance(tool, dict):
                safe_tools.append(
                    {
                        "tool_name": str(tool.get("tool_name") or "unknown"),
                        "status": str(tool.get("status") or "ok"),
                        "latency_ms": float(tool["latency_ms"])
                        if isinstance(tool.get("latency_ms"), (int, float))
                        else 0.0,
                        "error_code": str(tool["error_code"])
                        if tool.get("error_code") is not None
                        else None,
                    }
                )
    return {
        "total_latency_ms": float(raw_lat) if isinstance(raw_lat, (int, float)) else None,
        "total_tokens": int(raw_tok) if isinstance(raw_tok, (int, float)) else None,
        "llm_calls": int(raw_calls) if isinstance(raw_calls, (int, float)) else 0,
        "retries": int(raw_retries) if isinstance(raw_retries, (int, float)) else 0,
        "loop_exit_reason": str(trace["loop_exit_reason"])
        if isinstance(trace.get("loop_exit_reason"), str) and trace["loop_exit_reason"].strip()
        else None,
        "frozen_nodes_reused": [
            str(n) for n in (trace.get("frozen_nodes_reused") or []) if str(n).strip()
        ],
        "provider": str(llm["provider"]) if llm.get("provider") else None,
        "actual_model": str(llm["actual_model"]) if llm.get("actual_model") else None,
        "cost_usd": float(raw_cost) if isinstance(raw_cost, (int, float)) else None,
        "tools_called": safe_tools,
    }


def _build_control_center_overview(
    *,
    workspace_id: uuid.UUID,
    all_rows: list[dict[str, Any]],
    status_filter: str | None = None,
    mode_filter: str | None = None,
    limit: int = 30,
) -> ControlCenterOverview:
    status_clean = status_filter.strip().upper() if status_filter and status_filter.strip() else None
    mode_clean = mode_filter.strip().lower() if mode_filter and mode_filter.strip() else None

    completed = 0
    partial = 0
    failed = 0
    running = 0
    mode_single = 0
    mode_fixed = 0
    mode_multi = 0
    mode_other = 0
    latencies: list[float] = []
    total_tokens = 0
    total_llm_calls = 0
    total_retries = 0
    escalations = 0
    measured_costs: list[float] = []
    unmeasured_runs = 0
    failure_categories: dict[str, int] = {}
    filtered_runs: list[ControlCenterRunSummary] = []

    for row in all_rows:
        st = str(row.get("status") or "RUNNING").upper()
        if st == "COMPLETED":
            completed += 1
        elif st in {"PARTIAL", "COMPLETED_WITH_WARNINGS"}:
            partial += 1
        elif st == "FAILED":
            failed += 1
        else:
            running += 1

        mode = str(row.get("execution_mode") or "multi_agent").lower()
        if mode == "single_agent":
            mode_single += 1
        elif mode == "fixed_workflow":
            mode_fixed += 1
        elif mode == "multi_agent":
            mode_multi += 1
        else:
            mode_other += 1

        tm = _extract_trace_metrics(row.get("result_payload"))
        lat = tm.get("total_latency_ms")
        if isinstance(lat, float):
            latencies.append(lat)
        tok = tm.get("total_tokens")
        if isinstance(tok, int):
            total_tokens += tok
        total_llm_calls += int(tm.get("llm_calls") or 0)
        total_retries += int(tm.get("retries") or 0)
        exit_reason = tm.get("loop_exit_reason")
        if exit_reason == "same_failure_twice":
            escalations += 1
        if exit_reason and exit_reason != "passed":
            failure_categories[exit_reason] = failure_categories.get(exit_reason, 0) + 1
        elif st == "FAILED":
            failure_categories["runtime_error"] = failure_categories.get("runtime_error", 0) + 1

        cost = tm.get("cost_usd")
        if isinstance(cost, float):
            measured_costs.append(cost)
        else:
            unmeasured_runs += 1

        if status_clean is not None and st != status_clean:
            continue
        if mode_clean is not None and mode != mode_clean:
            continue
        if len(filtered_runs) < limit:
            filtered_runs.append(
                ControlCenterRunSummary(
                    id=str(row["id"]),
                    workspace_id=str(row["workspace_id"]),
                    query=str(row["query"]),
                    execution_mode=mode,
                    status=st,
                    created_at=_iso_or_str(row["created_at"]),
                    completed_at=_iso_opt(row.get("completed_at")),
                    total_latency_ms=lat,
                    total_tokens=tok,
                    llm_calls=int(tm.get("llm_calls") or 0),
                    retries=int(tm.get("retries") or 0),
                    loop_exit_reason=exit_reason,
                    frozen_nodes_reused=list(tm.get("frozen_nodes_reused") or []),
                    provider=tm.get("provider"),
                    actual_model=tm.get("actual_model"),
                )
            )

    if measured_costs and unmeasured_runs == 0:
        cost_status: Literal["measured", "unavailable_free_tier", "mixed"] = "measured"
        cost_usd_total: float | None = round(sum(measured_costs), 6)
    elif measured_costs and unmeasured_runs > 0:
        cost_status = "mixed"
        cost_usd_total = round(sum(measured_costs), 6)
    else:
        cost_status = "unavailable_free_tier"
        cost_usd_total = None

    return ControlCenterOverview(
        workspace_id=str(workspace_id),
        total_runs=len(all_rows),
        completed_runs=completed,
        partial_runs=partial,
        failed_runs=failed,
        running_runs=running,
        mode_breakdown=ControlCenterModeBreakdown(
            single_agent=mode_single,
            fixed_workflow=mode_fixed,
            multi_agent=mode_multi,
            other=mode_other,
        ),
        p50_latency_ms=_nearest_rank_percentile(latencies, 50.0),
        p95_latency_ms=_nearest_rank_percentile(latencies, 95.0),
        total_tokens=total_tokens,
        total_llm_calls=total_llm_calls,
        total_retries=total_retries,
        repeated_failure_escalations=escalations,
        cost_usd_total=cost_usd_total,
        cost_status=cost_status,
        failure_categories=failure_categories,
        recent_runs=filtered_runs,
    )


def _parse_iso_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _sanitize_timeline_events(events: list[RunEventRecord]) -> list[SanitizedTimelineStep]:
    """Convert raw run_events into strictly allowlisted, secret-free timeline steps."""
    steps: list[SanitizedTimelineStep] = []
    prev_dt: datetime | None = None

    for ev in events:
        payload = ev.event_payload if isinstance(ev.event_payload, dict) else {}
        cur_dt = _parse_iso_dt(ev.created_at)
        elapsed_ms: float | None = None
        if prev_dt is not None and cur_dt is not None:
            elapsed_ms = round(max(0.0, (cur_dt - prev_dt).total_seconds() * 1000.0), 2)
        if cur_dt is not None:
            prev_dt = cur_dt

        if ev.event_type == "agent_completed":
            stage = str(payload.get("agent") or "agent")
            route = payload.get("route")
            step_ev = payload.get("step_events")
            detail_parts: list[str] = []
            if isinstance(route, str) and route:
                detail_parts.append(f"route={route}")
            if isinstance(step_ev, list) and step_ev:
                detail_parts.append(str(step_ev[0])[:120])
            summary = f"Agent '{stage}' completed" + (
                f" ({', '.join(detail_parts)})" if detail_parts else "."
            )
            step_status = "completed"
        elif ev.event_type == "validation_completed":
            stage = "validate_output"
            passed = bool(payload.get("passed", False))
            reason = str(payload.get("loop_exit_reason") or ("passed" if passed else "retry"))
            retries = int(payload.get("synthesis_retries") or 0)
            summary = f"Deterministic validation {'passed' if passed else 'flagged'} (exit={reason}, retries={retries})."
            step_status = "passed" if passed else "warning"
        elif ev.event_type == "investigation_started":
            stage = "start"
            mode = str(payload.get("execution_mode") or "multi_agent")
            summary = f"Investigation started in {mode} mode."
            step_status = "started"
        elif ev.event_type == "investigation_completed":
            stage = "complete"
            outcome = str(payload.get("outcome") or "COMPLETED")
            summary = f"Investigation finalized with outcome={outcome}."
            step_status = "completed" if outcome == "COMPLETED" else "warning"
        elif ev.event_type == "investigation_error":
            stage = "error"
            code = str(payload.get("code") or "INVESTIGATION_FAILED")
            summary = f"Investigation halted with error code {code}."
            step_status = "failed"
        else:
            stage = ev.event_type
            summary = f"Recorded lifecycle event '{ev.event_type}'."
            step_status = "info"

        steps.append(
            SanitizedTimelineStep(
                sequence=ev.sequence,
                stage=stage,
                event_type=ev.event_type,
                status=step_status,
                created_at=ev.created_at,
                elapsed_ms=elapsed_ms,
                summary=summary,
            )
        )
    return steps


def _build_control_center_run_detail(detail: InvestigationRunDetail) -> ControlCenterRunDetail:
    raw_payload = detail.result_payload if isinstance(detail.result_payload, dict) else {}
    tm = _extract_trace_metrics(raw_payload)
    exit_reason = tm.get("loop_exit_reason")
    validation_passed = bool(raw_payload.get("validation_passed", False))
    raw_warnings = raw_payload.get("validation_warnings")
    warnings = [str(w)[:200] for w in raw_warnings] if isinstance(raw_warnings, list) else []
    raw_syn = raw_payload.get("synthesis")
    synthesis: dict[str, Any] = raw_syn if isinstance(raw_syn, dict) else {}
    raw_cited = synthesis.get("cited_evidence_ids")
    cited: list[Any] = raw_cited if isinstance(raw_cited, list) else []
    budget_respected = exit_reason not in {"retry_cap_reached", "llm_call_cap_reached", "deadline_exceeded"}

    governance = GovernanceChecklist(
        workspace_access_verified=True,
        citations_validated=len(cited) > 0 and validation_passed,
        budget_respected=budget_respected,
        guardrails_passed=validation_passed,
        loop_exit_reason=exit_reason,
        frozen_nodes_reused=list(tm.get("frozen_nodes_reused") or []),
        warnings=warnings,
    )

    cost_status: Literal["measured", "unavailable_free_tier", "mixed"] = (
        "measured" if isinstance(tm.get("cost_usd"), float) else "unavailable_free_tier"
    )
    return ControlCenterRunDetail(
        id=detail.id,
        workspace_id=detail.workspace_id,
        query=detail.query,
        execution_mode=detail.execution_mode,
        status=detail.status,
        created_at=detail.created_at,
        completed_at=detail.completed_at,
        total_latency_ms=tm.get("total_latency_ms"),
        total_tokens=tm.get("total_tokens"),
        llm_calls=int(tm.get("llm_calls") or 0),
        retries=int(tm.get("retries") or 0),
        provider=tm.get("provider"),
        actual_model=tm.get("actual_model"),
        cost_status=cost_status,
        loop_exit_reason=exit_reason,
        frozen_nodes_reused=list(tm.get("frozen_nodes_reused") or []),
        governance=governance,
        timeline=_sanitize_timeline_events(detail.events),
        tools_called=list(tm.get("tools_called") or []),
    )


def _extract_summary_fields(
    raw_payload: Any,
) -> tuple[int, float | None, str | None, str | None]:
    """Safely extract lightweight telemetry from persisted `result_payload` JSONB."""
    if not isinstance(raw_payload, dict):
        return (0, None, None, None)

    metrics = raw_payload.get("metrics_evidence")
    feedback = raw_payload.get("feedback_evidence")
    evidence_count = (len(metrics) if isinstance(metrics, list) else 0) + (
        len(feedback) if isinstance(feedback, list) else 0
    )

    trace = raw_payload.get("execution_trace")
    total_latency_ms: float | None = None
    loop_exit_reason: str | None = None
    if isinstance(trace, dict):
        raw_lat = trace.get("total_latency_ms")
        if isinstance(raw_lat, (int, float)):
            total_latency_ms = float(raw_lat)
        raw_reason = trace.get("loop_exit_reason")
        if isinstance(raw_reason, str) and raw_reason.strip():
            loop_exit_reason = raw_reason.strip()

    synthesis = raw_payload.get("synthesis")
    summary_preview: str | None = None
    if isinstance(synthesis, dict):
        exec_sum = str(synthesis.get("executive_summary") or "").strip()
        if exec_sum:
            cleaned = " ".join(exec_sum.split())
            summary_preview = cleaned if len(cleaned) <= 180 else cleaned[:177].rstrip() + "..."

    return (evidence_count, total_latency_ms, loop_exit_reason, summary_preview)


def _iso_or_str(val: Any) -> str:
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _iso_opt(val: Any) -> str | None:
    if val is None:
        return None
    return _iso_or_str(val)


class RunEventStore(Protocol):
    """Persistence contract for investigation runs and ordered SSE events."""

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None: ...

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord: ...

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None: ...

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None: ...

    def list_runs(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[InvestigationRunSummary], int]: ...

    def get_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> InvestigationRunDetail | None: ...

    def get_control_center_overview(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        execution_mode: str | None = None,
        limit: int = 30,
    ) -> ControlCenterOverview: ...

    def get_control_center_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> ControlCenterRunDetail | None: ...


def load_investigation_events_migration_sql() -> str:
    """Read the idempotent V0 POC-10 investigation_runs & run_events SQL migration."""
    return INVESTIGATION_EVENTS_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_investigation_events_migration(database_url: str) -> None:
    """Apply `0004_v0_investigation_events.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_investigation_events_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def format_sse_frame(sequence: int, event_type: str, payload: dict[str, Any]) -> str:
    """Serialize a typed Server-Sent Events frame (`id`, `event`, `data`)."""
    encoded = json.dumps(payload, separators=(", ", ": "), default=str)
    return f"id: {sequence}\nevent: {event_type}\ndata: {encoded}\n\n"


class PostgresRunEventStore:
    """RLS-scoped PostgreSQL store for `investigation_runs` and `run_events`."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.investigation_runs
                    (id, workspace_id, created_by, query, execution_mode, status)
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    str(investigation_id),
                    str(workspace_id),
                    str(created_by),
                    query,
                    execution_mode,
                    status,
                ),
            )

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord:
        now_iso = datetime.now(UTC).isoformat()
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.run_events
                    (investigation_id, workspace_id, sequence, event_type, event_payload)
                VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb)
                ON CONFLICT (investigation_id, sequence) DO NOTHING
                """,
                (
                    str(investigation_id),
                    str(workspace_id),
                    sequence,
                    event_type,
                    json.dumps(event_payload, default=str),
                ),
            )
        return RunEventRecord(
            sequence=sequence,
            event_type=event_type,
            event_payload=event_payload,
            created_at=now_iso,
        )

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.investigation_runs
                SET status = %s,
                    result_payload = %s::jsonb,
                    completed_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (
                    status,
                    json.dumps(result_payload, default=str) if result_payload is not None else None,
                    str(investigation_id),
                    str(workspace_id),
                ),
            )

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, status, result_payload
                FROM public.investigation_runs
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (str(investigation_id), str(workspace_id)),
            )
            run_row = cur.fetchone()
            if run_row is None:
                return None

            cur.execute(
                """
                SELECT sequence, event_type, event_payload, created_at
                FROM public.run_events
                WHERE investigation_id = %s::uuid
                  AND workspace_id = %s::uuid
                  AND sequence > %s
                ORDER BY sequence ASC
                """,
                (str(investigation_id), str(workspace_id), after_sequence),
            )
            event_rows = cur.fetchall()

        events = [
            RunEventRecord(
                sequence=int(r["sequence"]),
                event_type=str(r["event_type"]),
                event_payload=dict(r["event_payload"]),
                created_at=r["created_at"].isoformat()
                if hasattr(r["created_at"], "isoformat")
                else str(r["created_at"]),
            )
            for r in event_rows
        ]
        raw_result = run_row.get("result_payload")
        return RunEventsSnapshot(
            investigation_id=str(run_row["id"]),
            workspace_id=str(run_row["workspace_id"]),
            status=str(run_row["status"]),
            events=events,
            result_payload=dict(raw_result) if isinstance(raw_result, dict) else None,
        )

    def list_runs(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[InvestigationRunSummary], int]:
        ws_str = str(workspace_id)
        status_clean = status.strip().upper() if status and status.strip() else None

        where_clauses = ["workspace_id = %s::uuid"]
        params: list[Any] = [ws_str]
        if status_clean is not None:
            where_clauses.append("UPPER(status) = %s")
            params.append(status_clean)
        where_sql = " AND ".join(where_clauses)

        count_sql = f"""
            SELECT COUNT(*) AS total_count
            FROM public.investigation_runs
            WHERE {where_sql}
        """
        list_sql = f"""
            SELECT id, workspace_id, query, execution_mode, status,
                   result_payload, created_at, completed_at
            FROM public.investigation_runs
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT %s OFFSET %s
        """

        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(count_sql, tuple(params))
            count_row = cur.fetchone() or {"total_count": 0}
            total_count = int(count_row["total_count"] or 0)

            cur.execute(list_sql, (*params, limit, offset))
            rows = cur.fetchall()

        items: list[InvestigationRunSummary] = []
        for row in rows:
            ev_count, lat_ms, exit_reason, preview = _extract_summary_fields(
                row.get("result_payload")
            )
            items.append(
                InvestigationRunSummary(
                    id=str(row["id"]),
                    workspace_id=str(row["workspace_id"]),
                    query=str(row["query"]),
                    execution_mode=str(row["execution_mode"]),
                    status=str(row["status"]),
                    created_at=_iso_or_str(row["created_at"]),
                    completed_at=_iso_opt(row.get("completed_at")),
                    evidence_count=ev_count,
                    total_latency_ms=lat_ms,
                    loop_exit_reason=exit_reason,
                    summary_preview=preview,
                )
            )
        return (items, total_count)

    def get_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> InvestigationRunDetail | None:
        ws_str = str(workspace_id)
        inv_str = str(investigation_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, query, execution_mode, status,
                       result_payload, created_at, completed_at
                FROM public.investigation_runs
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (inv_str, ws_str),
            )
            run_row = cur.fetchone()
            if run_row is None:
                return None

            cur.execute(
                """
                SELECT sequence, event_type, event_payload, created_at
                FROM public.run_events
                WHERE investigation_id = %s::uuid
                  AND workspace_id = %s::uuid
                ORDER BY sequence ASC
                """,
                (inv_str, ws_str),
            )
            event_rows = cur.fetchall()

        events = [
            RunEventRecord(
                sequence=int(r["sequence"]),
                event_type=str(r["event_type"]),
                event_payload=dict(r["event_payload"]),
                created_at=_iso_or_str(r["created_at"]),
            )
            for r in event_rows
        ]
        raw_result = run_row.get("result_payload")
        return InvestigationRunDetail(
            id=str(run_row["id"]),
            workspace_id=str(run_row["workspace_id"]),
            query=str(run_row["query"]),
            execution_mode=str(run_row["execution_mode"]),
            status=str(run_row["status"]),
            created_at=_iso_or_str(run_row["created_at"]),
            completed_at=_iso_opt(run_row.get("completed_at")),
            result_payload=dict(raw_result) if isinstance(raw_result, dict) else None,
            events=events,
        )

    def get_control_center_overview(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        execution_mode: str | None = None,
        limit: int = 30,
    ) -> ControlCenterOverview:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, query, execution_mode, status,
                       result_payload, created_at, completed_at
                FROM public.investigation_runs
                WHERE workspace_id = %s::uuid
                ORDER BY created_at DESC, id DESC
                LIMIT 200
                """,
                (ws_str,),
            )
            rows = [dict(r) for r in cur.fetchall()]
        return _build_control_center_overview(
            workspace_id=workspace_id,
            all_rows=rows,
            status_filter=status,
            mode_filter=execution_mode,
            limit=limit,
        )

    def get_control_center_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> ControlCenterRunDetail | None:
        detail = self.get_run_detail(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
        )
        if detail is None:
            return None
        return _build_control_center_run_detail(detail)


class InMemoryRunEventStore:
    """In-memory tenant-scoped event store for fast offline unit tests."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], dict[str, Any]] = {}
        self._events: dict[tuple[str, str], list[RunEventRecord]] = {}
        self._order_counter: int = 0

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None:
        key = (str(workspace_id), str(investigation_id))
        self._order_counter += 1
        self._runs[key] = {
            "id": str(investigation_id),
            "workspace_id": str(workspace_id),
            "created_by": str(created_by),
            "query": query,
            "execution_mode": execution_mode,
            "status": status,
            "result_payload": None,
            "created_at": datetime.now(UTC).isoformat(),
            "completed_at": None,
            "_order": self._order_counter,
        }
        self._events.setdefault(key, [])

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord:
        key = (str(workspace_id), str(investigation_id))
        record = RunEventRecord(
            sequence=sequence,
            event_type=event_type,
            event_payload=dict(event_payload),
            created_at=datetime.now(UTC).isoformat(),
        )
        bucket = self._events.setdefault(key, [])
        if not any(ev.sequence == sequence for ev in bucket):
            bucket.append(record)
            bucket.sort(key=lambda ev: ev.sequence)
        return record

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None:
        key = (str(workspace_id), str(investigation_id))
        if key in self._runs:
            self._runs[key]["status"] = status
            self._runs[key]["result_payload"] = (
                dict(result_payload) if result_payload is not None else None
            )
            self._runs[key]["completed_at"] = datetime.now(UTC).isoformat()

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None:
        key = (str(workspace_id), str(investigation_id))
        run = self._runs.get(key)
        if run is None:
            return None
        events = [ev for ev in self._events.get(key, []) if ev.sequence > after_sequence]
        return RunEventsSnapshot(
            investigation_id=run["id"],
            workspace_id=run["workspace_id"],
            status=run["status"],
            events=events,
            result_payload=run["result_payload"],
        )

    def list_runs(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[InvestigationRunSummary], int]:
        ws_str = str(workspace_id)
        status_clean = status.strip().upper() if status and status.strip() else None
        matching = [
            run
            for (r_ws, _r_id), run in self._runs.items()
            if r_ws == ws_str
            and (status_clean is None or str(run["status"]).upper() == status_clean)
        ]
        matching.sort(key=lambda r: (int(r.get("_order", 0)), str(r["created_at"])), reverse=True)
        total_count = len(matching)
        page = matching[offset : offset + limit]
        items: list[InvestigationRunSummary] = []
        for run in page:
            ev_count, lat_ms, exit_reason, preview = _extract_summary_fields(
                run.get("result_payload")
            )
            items.append(
                InvestigationRunSummary(
                    id=str(run["id"]),
                    workspace_id=str(run["workspace_id"]),
                    query=str(run["query"]),
                    execution_mode=str(run["execution_mode"]),
                    status=str(run["status"]),
                    created_at=str(run["created_at"]),
                    completed_at=run.get("completed_at"),
                    evidence_count=ev_count,
                    total_latency_ms=lat_ms,
                    loop_exit_reason=exit_reason,
                    summary_preview=preview,
                )
            )
        return (items, total_count)

    def get_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> InvestigationRunDetail | None:
        key = (str(workspace_id), str(investigation_id))
        run = self._runs.get(key)
        if run is None:
            return None
        return InvestigationRunDetail(
            id=str(run["id"]),
            workspace_id=str(run["workspace_id"]),
            query=str(run["query"]),
            execution_mode=str(run["execution_mode"]),
            status=str(run["status"]),
            created_at=str(run["created_at"]),
            completed_at=run.get("completed_at"),
            result_payload=run.get("result_payload"),
            events=list(self._events.get(key, [])),
        )

    def get_control_center_overview(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        execution_mode: str | None = None,
        limit: int = 30,
    ) -> ControlCenterOverview:
        ws_str = str(workspace_id)
        rows = [
            run
            for (r_ws, _r_id), run in self._runs.items()
            if r_ws == ws_str
        ]
        rows.sort(key=lambda r: (int(r.get("_order", 0)), str(r["created_at"])), reverse=True)
        return _build_control_center_overview(
            workspace_id=workspace_id,
            all_rows=rows,
            status_filter=status,
            mode_filter=execution_mode,
            limit=limit,
        )

    def get_control_center_run_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> ControlCenterRunDetail | None:
        detail = self.get_run_detail(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
        )
        if detail is None:
            return None
        return _build_control_center_run_detail(detail)
