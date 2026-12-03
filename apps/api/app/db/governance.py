"""V3-S2: RLS-enforced persistence store for Action Approvals, Workspace Budgets & Usage Ledger."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor
from app.services.governance import (
    DEFAULT_MONTHLY_COST_LIMIT_USD,
    DEFAULT_MONTHLY_RUN_LIMIT,
    DEFAULT_MONTHLY_TOKEN_LIMIT,
    DEFAULT_PER_RUN_LLM_CALL_LIMIT,
    DEFAULT_PER_RUN_TOKEN_LIMIT,
    ActionType,
    ApprovalStateConflictError,
    ApprovalStatus,
    BudgetExceededError,
    verify_payload_hash,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
V3_GOVERNANCE_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0010_v3_approvals_and_budgets.sql"
)
V4_GITHUB_EXECUTION_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0012_v4_github_execution.sql"
)


class WorkspaceBudgetRecord(BaseModel):
    workspace_id: str
    monthly_run_limit: int = DEFAULT_MONTHLY_RUN_LIMIT
    monthly_token_limit: int = DEFAULT_MONTHLY_TOKEN_LIMIT
    monthly_cost_limit_usd: float = DEFAULT_MONTHLY_COST_LIMIT_USD
    per_run_token_limit: int = DEFAULT_PER_RUN_TOKEN_LIMIT
    per_run_llm_call_limit: int = DEFAULT_PER_RUN_LLM_CALL_LIMIT
    updated_by: str | None = None
    updated_at: str | None = None


class WorkspaceUsageSummary(BaseModel):
    period_month: str
    runs_used: int = 0
    runs_reserved: int = 0
    runs_remaining: int = DEFAULT_MONTHLY_RUN_LIMIT
    tokens_used: int = 0
    tokens_reserved: int = 0
    tokens_remaining: int = DEFAULT_MONTHLY_TOKEN_LIMIT
    cost_usd_used: float = 0.0
    cost_usd_remaining: float = DEFAULT_MONTHLY_COST_LIMIT_USD


class WorkspaceBudgetStatus(BaseModel):
    workspace_id: str
    budget: WorkspaceBudgetRecord
    usage: WorkspaceUsageSummary


class ActionApprovalRecord(BaseModel):
    id: str
    workspace_id: str
    investigation_id: str | None = None
    thread_id: str
    action_type: ActionType
    action_version: int = 1
    title: str
    payload_json: dict[str, Any] = Field(default_factory=dict)
    payload_hash: str
    status: ApprovalStatus = "pending"
    idempotency_key: str
    requested_by: str | None = None
    decided_by: str | None = None
    decision_rationale: str | None = None
    execution_result_json: dict[str, Any] | None = None
    external_resource_id: str | None = None
    external_resource_url: str | None = None
    execution_error: str | None = None
    decided_at: str | None = None
    executed_at: str | None = None
    created_at: str


class GovernanceStore(Protocol):
    """Persistence contract for FR-007 Workspace Budgets and POC-12 Action Approvals."""

    def get_budget_status(self, *, workspace_id: uuid.UUID) -> WorkspaceBudgetStatus: ...

    def upsert_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        updated_by: uuid.UUID,
        monthly_run_limit: int | None = None,
        monthly_token_limit: int | None = None,
        monthly_cost_limit_usd: float | None = None,
        per_run_token_limit: int | None = None,
        per_run_llm_call_limit: int | None = None,
    ) -> WorkspaceBudgetStatus: ...

    def reserve_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        estimated_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
    ) -> uuid.UUID: ...

    def reconcile_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
        actual_tokens: int,
        actual_cost_usd: float = 0.0,
    ) -> None: ...

    def release_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
    ) -> None: ...

    def list_approvals(
        self,
        *,
        workspace_id: uuid.UUID,
        status: ApprovalStatus | None = None,
    ) -> list[ActionApprovalRecord]: ...

    def create_approval(
        self,
        *,
        approval_id: uuid.UUID,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        thread_id: str,
        action_type: ActionType,
        title: str,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        requested_by: uuid.UUID,
    ) -> ActionApprovalRecord: ...

    def get_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> ActionApprovalRecord | None: ...

    def record_approval_outcome(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
        execution_result_json: dict[str, Any] | None = None,
    ) -> ActionApprovalRecord | None: ...

    def supersede_and_create_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        previous_approval_id: uuid.UUID,
        new_approval_id: uuid.UUID,
        new_thread_id: str,
        title: str | None,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        edited_by: uuid.UUID,
        rationale: str | None,
    ) -> tuple[ActionApprovalRecord, ActionApprovalRecord] | None: ...

    def reserve_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        expected_payload_hash: str,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
    ) -> ActionApprovalRecord | None: ...

    def finalize_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        execution_result_json: dict[str, Any] | None,
        external_resource_id: str | None = None,
        external_resource_url: str | None = None,
        execution_error: str | None = None,
    ) -> ActionApprovalRecord | None: ...


def apply_v3_governance_migration(database_url: str) -> None:
    """Apply `0010_v3_approvals_and_budgets.sql` idempotently via `psycopg.ClientCursor`."""
    sql = V3_GOVERNANCE_MIGRATION_PATH.read_text(encoding="utf-8")
    with psycopg.connect(database_url, autocommit=True) as conn:
        with psycopg.ClientCursor(conn) as cur:
            cur.execute(sql)


def apply_v4_github_execution_migration(database_url: str) -> None:
    """Apply `0012_v4_github_execution.sql` idempotently via `psycopg.ClientCursor`."""
    sql = V4_GITHUB_EXECUTION_MIGRATION_PATH.read_text(encoding="utf-8")
    with psycopg.connect(database_url, autocommit=True) as conn:
        with psycopg.ClientCursor(conn) as cur:
            cur.execute(sql)


def _iso(val: Any) -> str:
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _iso_opt(val: Any) -> str | None:
    return _iso(val) if val is not None else None


def _as_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        parsed = json.loads(val)
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _current_month_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def _workspace_lock_key(workspace_id: uuid.UUID) -> int:
    digest = hashlib.sha256(str(workspace_id).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _row_to_approval(row: dict[str, Any]) -> ActionApprovalRecord:
    raw_exec = row.get("execution_result_json")
    exec_dict = _as_dict(raw_exec) if raw_exec is not None else None
    ext_id = (
        str(row["external_resource_id"])
        if row.get("external_resource_id") is not None
        else (
            str(exec_dict["issue_number"])
            if exec_dict is not None and exec_dict.get("issue_number") is not None
            else None
        )
    )
    raw_ext_url = (
        str(row["external_resource_url"])
        if row.get("external_resource_url") is not None
        else (
            str(exec_dict["issue_url"])
            if exec_dict is not None and exec_dict.get("issue_url") is not None
            else None
        )
    )
    ext_url = raw_ext_url if raw_ext_url and raw_ext_url.startswith("https://") else None
    return ActionApprovalRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        investigation_id=str(row["investigation_id"]) if row.get("investigation_id") else None,
        thread_id=str(row["thread_id"]),
        action_type=row["action_type"],
        action_version=int(row.get("action_version") or 1),
        title=str(row["title"]),
        payload_json=_as_dict(row.get("payload_json")),
        payload_hash=str(row["payload_hash"]),
        status=row["status"],
        idempotency_key=str(row["idempotency_key"]),
        requested_by=str(row["requested_by"]) if row.get("requested_by") else None,
        decided_by=str(row["decided_by"]) if row.get("decided_by") else None,
        decision_rationale=str(row["decision_rationale"])
        if row.get("decision_rationale") is not None
        else None,
        execution_result_json=exec_dict,
        external_resource_id=ext_id,
        external_resource_url=ext_url,
        execution_error=str(row["execution_error"])
        if row.get("execution_error") is not None
        else None,
        decided_at=_iso_opt(row.get("decided_at")),
        executed_at=_iso_opt(row.get("executed_at")),
        created_at=_iso(row["created_at"]),
    )


def _compute_usage_summary(
    *,
    budget: WorkspaceBudgetRecord,
    runs_settled: int,
    runs_reserved: int,
    tokens_settled: int,
    tokens_reserved: int,
    cost_settled: float,
    cost_reserved: float,
) -> WorkspaceUsageSummary:
    total_runs = runs_settled + runs_reserved
    total_tokens = tokens_settled + tokens_reserved
    total_cost = round(cost_settled + cost_reserved, 6)
    return WorkspaceUsageSummary(
        period_month=_current_month_str(),
        runs_used=runs_settled,
        runs_reserved=runs_reserved,
        runs_remaining=max(0, budget.monthly_run_limit - total_runs),
        tokens_used=tokens_settled,
        tokens_reserved=tokens_reserved,
        tokens_remaining=max(0, budget.monthly_token_limit - total_tokens),
        cost_usd_used=round(cost_settled, 6),
        cost_usd_remaining=round(max(0.0, budget.monthly_cost_limit_usd - total_cost), 6),
    )


class PostgresGovernanceStore:
    """RLS-enforced PostgreSQL store for FR-007 Budgets & POC-12 Action Approvals."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _fetch_budget_and_usage(
        self,
        cur: Any,
        workspace_id: uuid.UUID,
    ) -> tuple[WorkspaceBudgetRecord, WorkspaceUsageSummary]:
        ws_str = str(workspace_id)
        cur.execute(
            """
            SELECT workspace_id, monthly_run_limit, monthly_token_limit,
                   monthly_cost_limit_usd, per_run_token_limit, per_run_llm_call_limit,
                   updated_by, updated_at
            FROM public.workspace_budgets
            WHERE workspace_id = %s::uuid
            """,
            (ws_str,),
        )
        b_row = cur.fetchone()
        if b_row is None:
            budget = WorkspaceBudgetRecord(workspace_id=ws_str)
        else:
            budget = WorkspaceBudgetRecord(
                workspace_id=str(b_row["workspace_id"]),
                monthly_run_limit=int(b_row["monthly_run_limit"]),
                monthly_token_limit=int(b_row["monthly_token_limit"]),
                monthly_cost_limit_usd=float(b_row["monthly_cost_limit_usd"]),
                per_run_token_limit=int(b_row["per_run_token_limit"]),
                per_run_llm_call_limit=int(b_row["per_run_llm_call_limit"]),
                updated_by=str(b_row["updated_by"]) if b_row.get("updated_by") else None,
                updated_at=_iso_opt(b_row.get("updated_at")),
            )

        cur.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN status = 'settled' THEN runs_reserved ELSE 0 END), 0) AS runs_settled,
                COALESCE(SUM(CASE WHEN status = 'reserved' THEN runs_reserved ELSE 0 END), 0) AS runs_reserved,
                COALESCE(SUM(CASE WHEN status = 'settled' THEN COALESCE(tokens_actual, tokens_reserved) ELSE 0 END), 0) AS tokens_settled,
                COALESCE(SUM(CASE WHEN status = 'reserved' THEN tokens_reserved ELSE 0 END), 0) AS tokens_reserved,
                COALESCE(SUM(CASE WHEN status = 'settled' THEN COALESCE(cost_usd_actual, cost_usd_reserved) ELSE 0 END), 0) AS cost_settled,
                COALESCE(SUM(CASE WHEN status = 'reserved' THEN cost_usd_reserved ELSE 0 END), 0) AS cost_reserved
            FROM public.usage_ledger
            WHERE workspace_id = %s::uuid
              AND date_trunc('month', created_at AT TIME ZONE 'UTC')
                  = date_trunc('month', now() AT TIME ZONE 'UTC')
            """,
            (ws_str,),
        )
        u_row = cur.fetchone() or {}
        usage = _compute_usage_summary(
            budget=budget,
            runs_settled=int(u_row.get("runs_settled") or 0),
            runs_reserved=int(u_row.get("runs_reserved") or 0),
            tokens_settled=int(u_row.get("tokens_settled") or 0),
            tokens_reserved=int(u_row.get("tokens_reserved") or 0),
            cost_settled=float(u_row.get("cost_settled") or 0.0),
            cost_reserved=float(u_row.get("cost_reserved") or 0.0),
        )
        return budget, usage

    def get_budget_status(self, *, workspace_id: uuid.UUID) -> WorkspaceBudgetStatus:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            budget, usage = self._fetch_budget_and_usage(cur, workspace_id)
        return WorkspaceBudgetStatus(workspace_id=str(workspace_id), budget=budget, usage=usage)

    def upsert_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        updated_by: uuid.UUID,
        monthly_run_limit: int | None = None,
        monthly_token_limit: int | None = None,
        monthly_cost_limit_usd: float | None = None,
        per_run_token_limit: int | None = None,
        per_run_llm_call_limit: int | None = None,
    ) -> WorkspaceBudgetStatus:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            current_budget, _ = self._fetch_budget_and_usage(cur, workspace_id)
            next_run = (
                monthly_run_limit
                if monthly_run_limit is not None
                else current_budget.monthly_run_limit
            )
            next_tok = (
                monthly_token_limit
                if monthly_token_limit is not None
                else current_budget.monthly_token_limit
            )
            next_cost = (
                monthly_cost_limit_usd
                if monthly_cost_limit_usd is not None
                else current_budget.monthly_cost_limit_usd
            )
            next_per_tok = (
                per_run_token_limit
                if per_run_token_limit is not None
                else current_budget.per_run_token_limit
            )
            next_per_calls = (
                per_run_llm_call_limit
                if per_run_llm_call_limit is not None
                else current_budget.per_run_llm_call_limit
            )
            cur.execute(
                """
                INSERT INTO public.workspace_budgets (
                    workspace_id, monthly_run_limit, monthly_token_limit,
                    monthly_cost_limit_usd, per_run_token_limit, per_run_llm_call_limit,
                    updated_by, updated_at
                )
                VALUES (%s::uuid, %s, %s, %s, %s, %s, %s::uuid, now())
                ON CONFLICT (workspace_id) DO UPDATE SET
                    monthly_run_limit = EXCLUDED.monthly_run_limit,
                    monthly_token_limit = EXCLUDED.monthly_token_limit,
                    monthly_cost_limit_usd = EXCLUDED.monthly_cost_limit_usd,
                    per_run_token_limit = EXCLUDED.per_run_token_limit,
                    per_run_llm_call_limit = EXCLUDED.per_run_llm_call_limit,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = now()
                """,
                (
                    ws_str,
                    next_run,
                    next_tok,
                    next_cost,
                    next_per_tok,
                    next_per_calls,
                    str(updated_by),
                ),
            )
            budget, usage = self._fetch_budget_and_usage(cur, workspace_id)
        return WorkspaceBudgetStatus(workspace_id=ws_str, budget=budget, usage=usage)

    def reserve_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        estimated_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
    ) -> uuid.UUID:
        ws_str = str(workspace_id)
        ledger_id = uuid.uuid4()
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            # Advisory transaction lock prevents concurrent over-reservation for the same workspace
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_workspace_lock_key(workspace_id),))
            budget, usage = self._fetch_budget_and_usage(cur, workspace_id)
            if usage.runs_remaining < 1:
                raise BudgetExceededError(
                    f"Workspace monthly run limit ({budget.monthly_run_limit}) has been reached."
                )
            if usage.tokens_remaining < estimated_tokens:
                raise BudgetExceededError(
                    f"Workspace monthly token limit ({budget.monthly_token_limit}) would be exceeded."
                )
            if budget.monthly_cost_limit_usd > 0 and usage.cost_usd_remaining < estimated_cost_usd:
                raise BudgetExceededError(
                    f"Workspace monthly cost limit (${budget.monthly_cost_limit_usd:.2f}) would be exceeded."
                )
            cur.execute(
                """
                INSERT INTO public.usage_ledger (
                    id, workspace_id, investigation_id, status,
                    runs_reserved, tokens_reserved, cost_usd_reserved
                )
                VALUES (%s::uuid, %s::uuid, %s::uuid, 'reserved', 1, %s, %s)
                """,
                (
                    str(ledger_id),
                    ws_str,
                    str(investigation_id) if investigation_id else None,
                    max(0, estimated_tokens),
                    max(0.0, estimated_cost_usd),
                ),
            )
        return ledger_id

    def reconcile_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
        actual_tokens: int,
        actual_cost_usd: float = 0.0,
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.usage_ledger
                SET status = 'settled',
                    tokens_actual = %s,
                    cost_usd_actual = %s,
                    settled_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (max(0, actual_tokens), max(0.0, actual_cost_usd), str(ledger_id), str(workspace_id)),
            )

    def release_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.usage_ledger
                SET status = 'released',
                    settled_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid AND status = 'reserved'
                """,
                (str(ledger_id), str(workspace_id)),
            )

    def list_approvals(
        self,
        *,
        workspace_id: uuid.UUID,
        status: ApprovalStatus | None = None,
    ) -> list[ActionApprovalRecord]:
        ws_str = str(workspace_id)
        where = ["workspace_id = %s::uuid"]
        params: list[Any] = [ws_str]
        if status is not None:
            where.append("status = %s")
            params.append(status)
        sql = f"""
            SELECT id, workspace_id, investigation_id, thread_id, action_type,
                   action_version, title, payload_json, payload_hash, status,
                   idempotency_key, requested_by, decided_by, decision_rationale,
                   execution_result_json, external_resource_id, external_resource_url,
                   execution_error, decided_at, executed_at, created_at
            FROM public.action_approvals
            WHERE {' AND '.join(where)}
            ORDER BY created_at DESC
            LIMIT 100
        """
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        return [_row_to_approval(dict(r)) for r in rows]

    def create_approval(
        self,
        *,
        approval_id: uuid.UUID,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        thread_id: str,
        action_type: ActionType,
        title: str,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        requested_by: uuid.UUID,
    ) -> ActionApprovalRecord:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.action_approvals (
                    id, workspace_id, investigation_id, thread_id, action_type,
                    action_version, title, payload_json, payload_hash, status,
                    idempotency_key, requested_by
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s,
                    1, %s, %s::jsonb, %s, 'pending', %s, %s::uuid
                )
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (
                    str(approval_id),
                    str(workspace_id),
                    str(investigation_id) if investigation_id else None,
                    thread_id,
                    action_type,
                    title.strip(),
                    json.dumps(payload_json),
                    payload_hash,
                    idempotency_key,
                    str(requested_by),
                ),
            )
            row = cur.fetchone()
        assert row is not None
        return _row_to_approval(dict(row))

    def get_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> ActionApprovalRecord | None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, investigation_id, thread_id, action_type,
                       action_version, title, payload_json, payload_hash, status,
                       idempotency_key, requested_by, decided_by, decision_rationale,
                       execution_result_json, external_resource_id, external_resource_url,
                       execution_error, decided_at, executed_at, created_at
                FROM public.action_approvals
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                """,
                (str(workspace_id), str(approval_id)),
            )
            row = cur.fetchone()
        return _row_to_approval(dict(row)) if row is not None else None

    def record_approval_outcome(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
        execution_result_json: dict[str, Any] | None = None,
    ) -> ActionApprovalRecord | None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.action_approvals
                SET status = %s,
                    decided_by = %s::uuid,
                    decision_rationale = %s,
                    execution_result_json = %s::jsonb,
                    decided_at = now(),
                    executed_at = CASE WHEN %s = 'executed' THEN now() ELSE executed_at END
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (
                    status,
                    str(decided_by),
                    decision_rationale,
                    json.dumps(execution_result_json) if execution_result_json is not None else None,
                    status,
                    str(workspace_id),
                    str(approval_id),
                ),
            )
            row = cur.fetchone()
        return _row_to_approval(dict(row)) if row is not None else None

    def supersede_and_create_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        previous_approval_id: uuid.UUID,
        new_approval_id: uuid.UUID,
        new_thread_id: str,
        title: str | None,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        edited_by: uuid.UUID,
        rationale: str | None,
    ) -> tuple[ActionApprovalRecord, ActionApprovalRecord] | None:
        ws_str = str(workspace_id)
        prev_str = str(previous_approval_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                SELECT id, workspace_id, investigation_id, thread_id, action_type,
                       action_version, title, payload_json, payload_hash, status,
                       idempotency_key, requested_by, decided_by, decision_rationale,
                       execution_result_json, external_resource_id, external_resource_url,
                       execution_error, decided_at, executed_at, created_at
                FROM public.action_approvals
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                FOR UPDATE
                """,
                (ws_str, prev_str),
            )
            prev_row = cur.fetchone()
            if prev_row is None:
                return None
            prev = _row_to_approval(dict(prev_row))
            if prev.status != "pending":
                raise ApprovalStateConflictError(
                    f"Approval is already in terminal state '{prev.status}' and cannot be edited."
                )

            cur.execute(
                """
                UPDATE public.action_approvals
                SET status = 'superseded',
                    decided_by = %s::uuid,
                    decision_rationale = %s,
                    decided_at = now()
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (str(edited_by), rationale, ws_str, prev_str),
            )
            sup_row = cur.fetchone()
            assert sup_row is not None

            next_title = (title.strip() if title and title.strip() else prev.title)
            next_version = prev.action_version + 1
            cur.execute(
                """
                INSERT INTO public.action_approvals (
                    id, workspace_id, investigation_id, thread_id, action_type,
                    action_version, title, payload_json, payload_hash, status,
                    idempotency_key, requested_by
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s,
                    %s, %s, %s::jsonb, %s, 'pending', %s, %s::uuid
                )
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (
                    str(new_approval_id),
                    ws_str,
                    prev.investigation_id,
                    new_thread_id,
                    prev.action_type,
                    next_version,
                    next_title,
                    json.dumps(payload_json),
                    payload_hash,
                    idempotency_key,
                    str(edited_by),
                ),
            )
            new_row = cur.fetchone()
            assert new_row is not None
        return (_row_to_approval(dict(sup_row)), _row_to_approval(dict(new_row)))

    def reserve_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        expected_payload_hash: str,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
    ) -> ActionApprovalRecord | None:
        """Atomically lock and transition `pending -> executing` (prevents concurrent double-execution)."""
        ws_str = str(workspace_id)
        app_str = str(approval_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                SELECT id, workspace_id, investigation_id, thread_id, action_type,
                       action_version, title, payload_json, payload_hash, status,
                       idempotency_key, requested_by, decided_by, decision_rationale,
                       execution_result_json, external_resource_id, external_resource_url,
                       execution_error, decided_at, executed_at, created_at
                FROM public.action_approvals
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                FOR UPDATE
                """,
                (ws_str, app_str),
            )
            row = cur.fetchone()
            if row is None:
                return None
            existing = _row_to_approval(dict(row))
            if existing.status != "pending":
                raise ApprovalStateConflictError(
                    f"Approval is already in state '{existing.status}' and cannot be executed."
                )
            verify_payload_hash(
                expected_hash=existing.payload_hash,
                provided_hash=expected_payload_hash,
            )
            cur.execute(
                """
                UPDATE public.action_approvals
                SET status = 'executing',
                    decided_by = %s::uuid,
                    decision_rationale = %s,
                    decided_at = now()
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (str(decided_by), decision_rationale, ws_str, app_str),
            )
            updated = cur.fetchone()
            assert updated is not None
        return _row_to_approval(dict(updated))

    def finalize_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        execution_result_json: dict[str, Any] | None,
        external_resource_id: str | None = None,
        external_resource_url: str | None = None,
        execution_error: str | None = None,
    ) -> ActionApprovalRecord | None:
        """Persist final Tier-3 execution outcome (`executed` | `execution_failed` | `needs_reconciliation`)."""
        ws_str = str(workspace_id)
        app_str = str(approval_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.action_approvals
                SET status = %s,
                    execution_result_json = %s::jsonb,
                    external_resource_id = %s,
                    external_resource_url = %s,
                    execution_error = %s,
                    executed_at = CASE WHEN %s = 'executed' THEN now() ELSE executed_at END
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id, workspace_id, investigation_id, thread_id, action_type,
                          action_version, title, payload_json, payload_hash, status,
                          idempotency_key, requested_by, decided_by, decision_rationale,
                          execution_result_json, external_resource_id, external_resource_url,
                          execution_error, decided_at, executed_at, created_at
                """,
                (
                    status,
                    json.dumps(execution_result_json) if execution_result_json is not None else None,
                    external_resource_id,
                    external_resource_url,
                    execution_error,
                    status,
                    ws_str,
                    app_str,
                ),
            )
            row = cur.fetchone()
        return _row_to_approval(dict(row)) if row is not None else None


class InMemoryGovernanceStore:
    """Thread-safe in-memory governance store for fast offline unit tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._budgets: dict[str, WorkspaceBudgetRecord] = {}
        self._ledger: dict[tuple[str, str], dict[str, Any]] = {}
        self._approvals: dict[tuple[str, str], ActionApprovalRecord] = {}

    def _compute_status_unlocked(self, workspace_id: uuid.UUID) -> WorkspaceBudgetStatus:
        ws_str = str(workspace_id)
        budget = self._budgets.get(ws_str) or WorkspaceBudgetRecord(workspace_id=ws_str)
        runs_settled = runs_reserved = tokens_settled = tokens_reserved = 0
        cost_settled = cost_reserved = 0.0
        for (r_ws, _lid), entry in self._ledger.items():
            if r_ws != ws_str:
                continue
            if entry["status"] == "settled":
                runs_settled += int(entry["runs_reserved"])
                tokens_settled += int(
                    entry["tokens_actual"]
                    if entry["tokens_actual"] is not None
                    else entry["tokens_reserved"]
                )
                cost_settled += float(
                    entry["cost_usd_actual"]
                    if entry["cost_usd_actual"] is not None
                    else entry["cost_usd_reserved"]
                )
            elif entry["status"] == "reserved":
                runs_reserved += int(entry["runs_reserved"])
                tokens_reserved += int(entry["tokens_reserved"])
                cost_reserved += float(entry["cost_usd_reserved"])
        usage = _compute_usage_summary(
            budget=budget,
            runs_settled=runs_settled,
            runs_reserved=runs_reserved,
            tokens_settled=tokens_settled,
            tokens_reserved=tokens_reserved,
            cost_settled=cost_settled,
            cost_reserved=cost_reserved,
        )
        return WorkspaceBudgetStatus(workspace_id=ws_str, budget=budget, usage=usage)

    def get_budget_status(self, *, workspace_id: uuid.UUID) -> WorkspaceBudgetStatus:
        with self._lock:
            return self._compute_status_unlocked(workspace_id)

    def upsert_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        updated_by: uuid.UUID,
        monthly_run_limit: int | None = None,
        monthly_token_limit: int | None = None,
        monthly_cost_limit_usd: float | None = None,
        per_run_token_limit: int | None = None,
        per_run_llm_call_limit: int | None = None,
    ) -> WorkspaceBudgetStatus:
        ws_str = str(workspace_id)
        with self._lock:
            cur = self._budgets.get(ws_str) or WorkspaceBudgetRecord(workspace_id=ws_str)
            updated = cur.model_copy(
                update={
                    "monthly_run_limit": (
                        monthly_run_limit if monthly_run_limit is not None else cur.monthly_run_limit
                    ),
                    "monthly_token_limit": (
                        monthly_token_limit
                        if monthly_token_limit is not None
                        else cur.monthly_token_limit
                    ),
                    "monthly_cost_limit_usd": (
                        monthly_cost_limit_usd
                        if monthly_cost_limit_usd is not None
                        else cur.monthly_cost_limit_usd
                    ),
                    "per_run_token_limit": (
                        per_run_token_limit
                        if per_run_token_limit is not None
                        else cur.per_run_token_limit
                    ),
                    "per_run_llm_call_limit": (
                        per_run_llm_call_limit
                        if per_run_llm_call_limit is not None
                        else cur.per_run_llm_call_limit
                    ),
                    "updated_by": str(updated_by),
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            )
            self._budgets[ws_str] = updated
            return self._compute_status_unlocked(workspace_id)

    def reserve_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        estimated_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
    ) -> uuid.UUID:
        ws_str = str(workspace_id)
        ledger_id = uuid.uuid4()
        with self._lock:
            status = self._compute_status_unlocked(workspace_id)
            if status.usage.runs_remaining < 1:
                raise BudgetExceededError(
                    f"Workspace monthly run limit ({status.budget.monthly_run_limit}) has been reached."
                )
            if status.usage.tokens_remaining < estimated_tokens:
                raise BudgetExceededError(
                    f"Workspace monthly token limit ({status.budget.monthly_token_limit}) would be exceeded."
                )
            if (
                status.budget.monthly_cost_limit_usd > 0
                and status.usage.cost_usd_remaining < estimated_cost_usd
            ):
                raise BudgetExceededError(
                    f"Workspace monthly cost limit (${status.budget.monthly_cost_limit_usd:.2f}) would be exceeded."
                )
            self._ledger[(ws_str, str(ledger_id))] = {
                "status": "reserved",
                "investigation_id": str(investigation_id) if investigation_id else None,
                "runs_reserved": 1,
                "tokens_reserved": max(0, estimated_tokens),
                "tokens_actual": None,
                "cost_usd_reserved": max(0.0, estimated_cost_usd),
                "cost_usd_actual": None,
            }
        return ledger_id

    def reconcile_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
        actual_tokens: int,
        actual_cost_usd: float = 0.0,
    ) -> None:
        key = (str(workspace_id), str(ledger_id))
        with self._lock:
            if key in self._ledger:
                self._ledger[key]["status"] = "settled"
                self._ledger[key]["tokens_actual"] = max(0, actual_tokens)
                self._ledger[key]["cost_usd_actual"] = max(0.0, actual_cost_usd)

    def release_budget(
        self,
        *,
        workspace_id: uuid.UUID,
        ledger_id: uuid.UUID,
    ) -> None:
        key = (str(workspace_id), str(ledger_id))
        with self._lock:
            if key in self._ledger and self._ledger[key]["status"] == "reserved":
                self._ledger[key]["status"] = "released"

    def list_approvals(
        self,
        *,
        workspace_id: uuid.UUID,
        status: ApprovalStatus | None = None,
    ) -> list[ActionApprovalRecord]:
        ws_str = str(workspace_id)
        with self._lock:
            matched = [
                rec
                for (r_ws, _aid), rec in self._approvals.items()
                if r_ws == ws_str and (status is None or rec.status == status)
            ]
        matched.sort(key=lambda r: r.created_at, reverse=True)
        return matched

    def create_approval(
        self,
        *,
        approval_id: uuid.UUID,
        workspace_id: uuid.UUID,
        investigation_id: uuid.UUID | None,
        thread_id: str,
        action_type: ActionType,
        title: str,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        requested_by: uuid.UUID,
    ) -> ActionApprovalRecord:
        ws_str = str(workspace_id)
        now_iso = datetime.now(UTC).isoformat()
        rec = ActionApprovalRecord(
            id=str(approval_id),
            workspace_id=ws_str,
            investigation_id=str(investigation_id) if investigation_id else None,
            thread_id=thread_id,
            action_type=action_type,
            action_version=1,
            title=title.strip(),
            payload_json=dict(payload_json),
            payload_hash=payload_hash,
            status="pending",
            idempotency_key=idempotency_key,
            requested_by=str(requested_by),
            created_at=now_iso,
        )
        with self._lock:
            self._approvals[(ws_str, rec.id)] = rec
        return rec

    def get_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
    ) -> ActionApprovalRecord | None:
        with self._lock:
            return self._approvals.get((str(workspace_id), str(approval_id)))

    def record_approval_outcome(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
        execution_result_json: dict[str, Any] | None = None,
    ) -> ActionApprovalRecord | None:
        key = (str(workspace_id), str(approval_id))
        now_iso = datetime.now(UTC).isoformat()
        with self._lock:
            existing = self._approvals.get(key)
            if existing is None:
                return None
            updated = existing.model_copy(
                update={
                    "status": status,
                    "decided_by": str(decided_by),
                    "decision_rationale": decision_rationale,
                    "execution_result_json": execution_result_json,
                    "decided_at": now_iso,
                    "executed_at": now_iso if status == "executed" else existing.executed_at,
                }
            )
            self._approvals[key] = updated
            return updated

    def supersede_and_create_approval(
        self,
        *,
        workspace_id: uuid.UUID,
        previous_approval_id: uuid.UUID,
        new_approval_id: uuid.UUID,
        new_thread_id: str,
        title: str | None,
        payload_json: dict[str, Any],
        payload_hash: str,
        idempotency_key: str,
        edited_by: uuid.UUID,
        rationale: str | None,
    ) -> tuple[ActionApprovalRecord, ActionApprovalRecord] | None:
        ws_str = str(workspace_id)
        prev_key = (ws_str, str(previous_approval_id))
        now_iso = datetime.now(UTC).isoformat()
        with self._lock:
            prev = self._approvals.get(prev_key)
            if prev is None:
                return None
            if prev.status != "pending":
                raise ApprovalStateConflictError(
                    f"Approval is already in terminal state '{prev.status}' and cannot be edited."
                )
            superseded = prev.model_copy(
                update={
                    "status": "superseded",
                    "decided_by": str(edited_by),
                    "decision_rationale": rationale,
                    "decided_at": now_iso,
                }
            )
            next_title = title.strip() if title and title.strip() else prev.title
            new_rec = ActionApprovalRecord(
                id=str(new_approval_id),
                workspace_id=ws_str,
                investigation_id=prev.investigation_id,
                thread_id=new_thread_id,
                action_type=prev.action_type,
                action_version=prev.action_version + 1,
                title=next_title,
                payload_json=dict(payload_json),
                payload_hash=payload_hash,
                status="pending",
                idempotency_key=idempotency_key,
                requested_by=str(edited_by),
                created_at=now_iso,
            )
            self._approvals[prev_key] = superseded
            self._approvals[(ws_str, new_rec.id)] = new_rec
            return (superseded, new_rec)

    def reserve_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        expected_payload_hash: str,
        decided_by: uuid.UUID,
        decision_rationale: str | None,
    ) -> ActionApprovalRecord | None:
        key = (str(workspace_id), str(approval_id))
        now_iso = datetime.now(UTC).isoformat()
        with self._lock:
            existing = self._approvals.get(key)
            if existing is None:
                return None
            if existing.status != "pending":
                raise ApprovalStateConflictError(
                    f"Approval is already in state '{existing.status}' and cannot be executed."
                )
            verify_payload_hash(
                expected_hash=existing.payload_hash,
                provided_hash=expected_payload_hash,
            )
            reserved = existing.model_copy(
                update={
                    "status": "executing",
                    "decided_by": str(decided_by),
                    "decision_rationale": decision_rationale,
                    "decided_at": now_iso,
                }
            )
            self._approvals[key] = reserved
            return reserved

    def finalize_approval_execution(
        self,
        *,
        workspace_id: uuid.UUID,
        approval_id: uuid.UUID,
        status: ApprovalStatus,
        execution_result_json: dict[str, Any] | None,
        external_resource_id: str | None = None,
        external_resource_url: str | None = None,
        execution_error: str | None = None,
    ) -> ActionApprovalRecord | None:
        key = (str(workspace_id), str(approval_id))
        now_iso = datetime.now(UTC).isoformat()
        with self._lock:
            existing = self._approvals.get(key)
            if existing is None:
                return None
            updated = existing.model_copy(
                update={
                    "status": status,
                    "execution_result_json": execution_result_json,
                    "external_resource_id": external_resource_id,
                    "external_resource_url": external_resource_url,
                    "execution_error": execution_error,
                    "executed_at": now_iso if status == "executed" else existing.executed_at,
                }
            )
            self._approvals[key] = updated
            return updated
