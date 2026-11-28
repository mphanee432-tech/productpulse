"""Live integration tests against the local FreeLLMAPI desktop gateway.

Uses synthetic TaskFlow SaaS test data only and reads all gateway settings from apps/api/.env.
Covers POC items:
  2. API connectivity
  3. Available model discovery
  4. Non-streaming chat completion
  5. Structured JSON output
  6. Tool calling
  7. LangGraph StateGraph integration
  8. Streaming compatibility
 10. Actual model and provider tracking
 11. Token usage recording
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.integrations.llm.adapter import ModelAdapter
from app.orchestration.poc_graph import run_poc_investigation
from app.tools.synthetic_analytics import get_synthetic_monthly_churn


class SyntheticChurnThemes(BaseModel):
    """Pydantic contract for live structured JSON output test."""

    product_name: str = Field(description="Fictional SaaS product name.")
    top_risk_factors: list[str] = Field(min_length=2, max_length=5)
    recommended_next_step: str = Field(min_length=5)


def test_02_and_03_connectivity_and_model_discovery(live_adapter: ModelAdapter) -> None:
    health = live_adapter.check_connectivity()
    models = live_adapter.discover_models()

    print(
        f"\n[CONNECTIVITY] ok={health.ok} gateway={health.gateway} "
        f"base_url={health.base_url} latency_ms={health.latency_ms} "
        f"model_count={health.model_count} configured_model_available={health.configured_model_available}"
    )
    print(f"[MODELS SAMPLE] {[m.id for m in models[:10]]}")

    assert health.ok is True, f"Gateway connectivity failed: {health.error}"
    assert health.status_code == 200
    assert len(models) > 0
    assert all(m.id for m in models)


def test_04_non_streaming_chat_and_tracking(live_adapter: ModelAdapter) -> None:
    resp = live_adapter.invoke_text(
        "For fictional SaaS product TaskFlow, list 3 metrics to investigate enterprise churn in 2 short sentences.",
        system_prompt="You are a concise SaaS product analyst.",
        max_tokens=200,
    )
    summary = live_adapter.usage_recorder.summary()

    print(
        f"\n[NON-STREAMING] actual_model={resp.provider.actual_model} "
        f"routed_via={resp.provider.routed_via} finish_reason={resp.finish_reason} "
        f"usage={resp.usage.model_dump()} latency_ms={resp.latency_ms}"
    )
    print(f"[NON-STREAMING CONTENT] {resp.content[:240]}")

    assert resp.completed is True
    assert len(resp.content.strip()) > 10
    assert resp.provider.configured_gateway == "freellmapi"
    assert resp.provider.actual_model is not None
    assert summary["total_calls"] == 1
    assert summary["success_calls"] == 1


def test_05_structured_json_output(live_adapter: ModelAdapter) -> None:
    resp = live_adapter.invoke_structured(
        "Fictional SaaS product TaskFlow saw enterprise churn rise from 3.8% to 6.2% "
        "alongside 620 synthetic slow-performance complaints. Return a SyntheticChurnThemes object.",
        schema=SyntheticChurnThemes,
        system_prompt="You are a SaaS product analyst using synthetic data only.",
    )

    print(
        f"\n[STRUCTURED] strategy={resp.strategy_used} actual_model={resp.provider.actual_model} "
        f"routed_via={resp.provider.routed_via} usage={resp.usage.model_dump()} "
        f"data={resp.data.model_dump()}"
    )

    assert isinstance(resp.data, SyntheticChurnThemes)
    assert len(resp.data.top_risk_factors) >= 2
    assert resp.provider.actual_model is not None


def test_06_tool_calling(live_adapter: ModelAdapter) -> None:
    resp = live_adapter.invoke_with_tools(
        "Use the analytics tool to check synthetic monthly churn for the 'enterprise' segment "
        "in TaskFlow, and summarize the churn change and evidence ID.",
        tools=[get_synthetic_monthly_churn],
        system_prompt=(
            "You are ProductPulse's analytics agent. Always call get_synthetic_monthly_churn "
            "before answering."
        ),
        max_tool_rounds=2,
    )

    print(
        f"\n[TOOL CALLING] calls={[c.tool_name for c in resp.tool_calls]} "
        f"args={[c.arguments for c in resp.tool_calls]} "
        f"actual_model={resp.provider.actual_model} routed_via={resp.provider.routed_via} "
        f"usage={resp.usage.model_dump()}"
    )
    print(f"[TOOL CALLING ANSWER] {resp.content[:240]}")

    assert len(resp.tool_calls) >= 1
    assert resp.tool_calls[0].tool_name == "get_synthetic_monthly_churn"
    assert resp.tool_calls[0].arguments.get("customer_segment") == "enterprise"
    assert "6.2" in resp.content or "EV-SYN-CHURN-ENT-001" in resp.content


def test_07_langgraph_stategraph_integration(live_adapter: ModelAdapter) -> None:
    state = run_poc_investigation(
        live_adapter,
        query=(
            "Investigate synthetic monthly churn for TaskFlow's enterprise segment using "
            "the analytics tool and summarize the findings."
        ),
        segment="enterprise",
    )

    print(
        f"\n[LANGGRAPH] validation_passed={state.get('validation_passed')} "
        f"errors={state.get('validation_errors')} "
        f"structured_strategy={state.get('structured_strategy')} "
        f"assessment={state.get('structured_assessment')} "
        f"usage_summary={state.get('usage_summary')}"
    )

    assert state["validation_passed"] is True, f"Validation errors: {state.get('validation_errors')}"
    assert len(state["tool_calls_executed"]) >= 1
    assessment = state["structured_assessment"]
    assert assessment["segment"] == "enterprise"
    assert assessment["current_churn_pct"] == 6.2
    assert assessment["previous_churn_pct"] == 3.8
    assert state["usage_summary"]["total_calls"] >= 2


def test_08_streaming_compatibility(live_adapter: ModelAdapter) -> None:
    resp = live_adapter.stream_text(
        "In 2 short sentences, name two synthetic churn signals for fictional SaaS product TaskFlow.",
        system_prompt="You are a concise SaaS product analyst.",
        max_tokens=160,
        require_complete=False,
    )

    print(
        f"\n[STREAMING] chunks={resp.chunk_count} stream_completed={resp.stream_completed} "
        f"finish_reason={resp.finish_reason} actual_model={resp.provider.actual_model} "
        f"routed_via={resp.provider.routed_via} usage={resp.usage.model_dump()} "
        f"latency_ms={resp.latency_ms}"
    )
    print(f"[STREAMING CONTENT] {resp.content[:240]}")

    assert resp.chunk_count >= 1
    assert len(resp.content.strip()) > 10
    assert resp.stream_completed is True, (
        f"Stream did not finish cleanly: finish_reason={resp.finish_reason!r}"
    )
