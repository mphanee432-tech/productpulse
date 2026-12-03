"""POC-12 / FR-094: Persistent Human-in-the-Loop LangGraph interrupt/resume workflow.

Separates the `approval_gate` interrupt node from the idempotent `execute_controlled_action`
node so resuming a paused thread never triggers duplicate side effects. Controlled execution
produces an audited dry-run/internal execution record only (never calling live external
GitHub/Jira APIs in V3; FR-082 is V4).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.services.governance import (
    ApprovalPayloadMismatchError,
    compute_payload_hash,
    verify_payload_hash,
)

ActionExecutorFn = Callable[[dict[str, Any]], dict[str, Any]]


class ApprovalGraphState(TypedDict, total=False):
    """Serializable LangGraph state for HITL approval workflows (zero secrets/clients)."""

    approval_id: str
    workspace_id: str
    action_type: str
    title: str
    payload_json: dict[str, Any]
    payload_hash: str
    idempotency_key: str
    status: str
    decision: str | None
    decided_by: str | None
    decided_role: str | None
    decision_rationale: str | None
    execution_result: dict[str, Any] | None


def _default_dry_run_executor(proposal: dict[str, Any]) -> dict[str, Any]:
    """Audited dry-run internal execution record (zero external API writes in V3)."""
    return {
        "dry_run": True,
        "mode": "v3_internal_audit_only",
        "action_type": proposal["action_type"],
        "title": proposal["title"],
        "idempotency_key": proposal["idempotency_key"],
        "payload_hash": proposal["payload_hash"],
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "note": (
            "Executed as an audited internal dry-run record. Live external GitHub/Jira "
            "API writes (FR-082) are disabled in V3."
        ),
    }


def build_approval_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    executor: ActionExecutorFn | None = None,
) -> Any:
    """Compile the 3-node HITL approval StateGraph backed by a LangGraph checkpointer."""
    active_executor = executor or _default_dry_run_executor

    def prepare_proposal(state: ApprovalGraphState) -> ApprovalGraphState:
        computed = compute_payload_hash(state.get("payload_json") or {})
        verify_payload_hash(
            expected_hash=computed,
            provided_hash=str(state.get("payload_hash") or ""),
        )
        return {
            "payload_hash": computed,
            "status": "WAITING_APPROVAL",
        }

    def approval_gate(state: ApprovalGraphState) -> ApprovalGraphState:
        human_input = interrupt(
            {
                "approval_id": state["approval_id"],
                "workspace_id": state["workspace_id"],
                "action_type": state["action_type"],
                "title": state["title"],
                "payload_hash": state["payload_hash"],
                "idempotency_key": state["idempotency_key"],
            }
        )
        if not isinstance(human_input, dict):
            raise ApprovalPayloadMismatchError("Invalid resume payload for approval gate.")

        decision = str(human_input.get("decision") or "").strip().lower()
        if decision not in {"approve", "reject"}:
            raise ValueError("Approval decision must be 'approve' or 'reject'.")

        verify_payload_hash(
            expected_hash=str(state.get("payload_hash") or ""),
            provided_hash=str(human_input.get("expected_payload_hash") or ""),
        )

        actor_role = str(human_input.get("actor_role") or "").strip().lower()
        if actor_role not in {"admin", "pm"}:
            raise PermissionError("Only workspace admin or pm roles may decide governed actions.")

        return {
            "decision": decision,
            "decided_by": str(human_input.get("actor_user_id") or ""),
            "decided_role": actor_role,
            "decision_rationale": str(human_input.get("rationale") or "").strip(),
            "status": "approved" if decision == "approve" else "rejected",
        }

    def route_after_approval(state: ApprovalGraphState) -> Literal["execute", "end"]:
        return "execute" if state.get("decision") == "approve" else "end"

    def execute_controlled_action(state: ApprovalGraphState) -> ApprovalGraphState:
        # Re-verify hash integrity and idempotency before executing controlled action
        computed = compute_payload_hash(state.get("payload_json") or {})
        verify_payload_hash(
            expected_hash=computed,
            provided_hash=str(state.get("payload_hash") or ""),
        )
        if state.get("execution_result") is not None:
            return {"status": "executed"}

        result = active_executor(
            {
                "approval_id": state["approval_id"],
                "workspace_id": state["workspace_id"],
                "action_type": state["action_type"],
                "title": state["title"],
                "payload_json": state["payload_json"],
                "payload_hash": state["payload_hash"],
                "idempotency_key": state["idempotency_key"],
            }
        )
        raw_status = str(result.get("status") or "executed")
        final_status = (
            raw_status
            if raw_status in {"executed", "execution_failed", "needs_reconciliation"}
            else "executed"
        )
        return {
            "status": final_status,
            "execution_result": result,
        }

    builder = StateGraph(ApprovalGraphState)
    builder.add_node("prepare_proposal", prepare_proposal)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("execute_controlled_action", execute_controlled_action)

    builder.add_edge(START, "prepare_proposal")
    builder.add_edge("prepare_proposal", "approval_gate")
    builder.add_conditional_edges(
        "approval_gate",
        route_after_approval,
        {"execute": "execute_controlled_action", "end": END},
    )
    builder.add_edge("execute_controlled_action", END)
    return builder.compile(checkpointer=checkpointer)


def start_approval_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    thread_id: str,
    approval_id: str,
    workspace_id: str,
    action_type: str,
    title: str,
    payload_json: dict[str, Any],
    payload_hash: str,
    idempotency_key: str,
    executor: ActionExecutorFn | None = None,
) -> ApprovalGraphState:
    """Invoke the approval workflow until it pauses at the `approval_gate` interrupt."""
    graph = build_approval_graph(checkpointer=checkpointer, executor=executor)
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    initial: ApprovalGraphState = {
        "approval_id": approval_id,
        "workspace_id": workspace_id,
        "action_type": action_type,
        "title": title,
        "payload_json": payload_json,
        "payload_hash": payload_hash,
        "idempotency_key": idempotency_key,
        "status": "pending",
        "decision": None,
        "decided_by": None,
        "decided_role": None,
        "decision_rationale": None,
        "execution_result": None,
    }
    graph.invoke(initial, config=config)
    snapshot = graph.get_state(config)
    return dict(snapshot.values)  # type: ignore[return-value]


def resume_approval_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    thread_id: str,
    decision: Literal["approve", "reject"],
    actor_user_id: str,
    actor_role: str,
    expected_payload_hash: str,
    rationale: str = "",
    executor: ActionExecutorFn | None = None,
) -> ApprovalGraphState:
    """Resume a paused approval thread using LangGraph `Command(resume=...)`."""
    graph = build_approval_graph(checkpointer=checkpointer, executor=executor)
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    graph.invoke(
        Command(
            resume={
                "decision": decision,
                "actor_user_id": actor_user_id,
                "actor_role": actor_role,
                "expected_payload_hash": expected_payload_hash,
                "rationale": rationale,
            }
        ),
        config=config,
    )
    snapshot = graph.get_state(config)
    return dict(snapshot.values)  # type: ignore[return-value]
