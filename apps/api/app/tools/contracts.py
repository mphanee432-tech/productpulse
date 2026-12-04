"""Typed runtime tool contracts and execution trace metadata (Phase 1 Harness)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ToolStatus = Literal["ok", "empty", "error"]
CostOfUndoTier = Literal["tier_1_read_only", "tier_2_cleanup", "tier_3_irreversible"]


class ToolResult[T](BaseModel):
    """Explicit typed envelope returned by every V0 runtime tool.

    Prevents unhandled runtime exceptions from leaking into LangGraph nodes and
    gives orchestration explicit `status`, `error_code`, and `retryable` signals.
    """

    tool_name: str
    status: ToolStatus
    data: T | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    latency_ms: float = Field(default=0.0, ge=0.0)
    cost_of_undo_tier: CostOfUndoTier = "tier_1_read_only"


class ToolCallTrace(BaseModel):
    """Secret-free per-tool execution metadata recorded during an investigation."""

    tool_name: str
    status: ToolStatus
    latency_ms: float = Field(ge=0.0)
    error_code: str | None = None
    retryable: bool = False
    cost_of_undo_tier: CostOfUndoTier = "tier_1_read_only"


class LlmCallsTrace(BaseModel):
    """Secret-free aggregate LLM execution metadata (no raw prompts or API keys)."""

    count: int = Field(default=0, ge=0)
    provider: str | None = None
    actual_model: str | None = None
    retries: int = Field(default=0, ge=0)
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ExecutionTraceSummary(BaseModel):
    """Structured execution trace attached to V0 investigation responses (NFR-23 safe)."""

    tools_called: list[ToolCallTrace] = Field(default_factory=list)
    llm_calls: LlmCallsTrace = Field(default_factory=LlmCallsTrace)
    total_latency_ms: float = Field(default=0.0, ge=0.0)
    outcome: Literal["COMPLETED", "PARTIAL", "FAILED"] = "COMPLETED"
    loop_exit_reason: Literal[
        "passed",
        "same_failure_twice",
        "retry_cap_reached",
        "llm_call_cap_reached",
        "deadline_exceeded",
        "immutable_evidence_failure",
    ] = "passed"
    synthesis_retries: int = Field(default=0, ge=0)
    execution_mode: Literal["single_agent", "fixed_workflow", "multi_agent"] = "multi_agent"
    frozen_nodes_reused: list[str] = Field(default_factory=list)
