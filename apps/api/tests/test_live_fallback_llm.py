"""Opt-in live capability & fallback smoke tests for Gemini, OpenRouter, and NVIDIA.

Run explicitly via:
    $env:RUN_LIVE_LLM_TESTS="1"
    .venv\\Scripts\\pytest.exe tests/test_live_fallback_llm.py -m live_llm -v -s
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Literal

import pytest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import ProviderName, load_fallback_settings
from app.integrations.llm.providers import ProviderEntry, build_provider_model
from app.tools.synthetic_analytics import get_synthetic_monthly_churn

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_LLM_TESTS") != "1",
        reason="Opt-in live LLM capability test; set RUN_LIVE_LLM_TESTS=1 to execute.",
    ),
]

TARGET_PROVIDERS: tuple[ProviderName, ...] = ("gemini", "nvidia", "openrouter")


class LiveChurnSummary(BaseModel):
    segment: Literal["enterprise", "smb"]
    summary: str = Field(min_length=5)


class SupportTicketCountInput(BaseModel):
    customer_segment: Literal["enterprise", "smb"] = Field(
        description="Customer segment to inspect ('enterprise' or 'smb')."
    )


@tool("get_synthetic_support_ticket_count", args_schema=SupportTicketCountInput)
def get_synthetic_support_ticket_count(
    customer_segment: Literal["enterprise", "smb"],
) -> dict[str, object]:
    """Retrieve synthetic TaskFlow monthly support ticket count for a customer segment."""
    counts = {"enterprise": 620, "smb": 360}
    return {
        "evidence_id": f"EV-SYN-TICKETS-{customer_segment.upper()}-001",
        "provenance": "synthetic",
        "segment": customer_segment,
        "monthly_ticket_count": counts[customer_segment],
    }


@pytest.fixture(scope="module")
def capability_report():
    rows: list[dict[str, object]] = []
    yield rows
    if rows:
        print("\n" + "=" * 92)
        print("LIVE LLM CAPABILITY SUMMARY (V0 POC)")
        print("=" * 92)
        print(
            f"{'Provider':<12} {'Capability':<18} {'Status':<8} "
            f"{'Latency(ms)':<12} {'Finish':<14} {'Tokens(in/out)':<16} {'Model'}"
        )
        print("-" * 98)
        for r in rows:
            print(
                f"{str(r['provider']):<12} {str(r['capability']):<18} {str(r['status']):<8} "
                f"{str(r['latency_ms']):<12} {str(r['finish_reason']):<14} "
                f"{str(r['tokens']):<16} {r['model']}"
            )
        print("=" * 98)


def _build_single_provider_adapter(provider: ProviderName) -> FallbackModelAdapter:
    settings = load_fallback_settings()
    if not settings.is_provider_configured(provider):
        pytest.skip(f"Provider '{provider}' API key is not configured in apps/api/.env.")
    model = build_provider_model(provider, settings)
    return FallbackModelAdapter(
        settings=settings,
        providers=[ProviderEntry(provider, settings.get_model_id(provider), model)],
    )


def _record_row(
    report: list[dict[str, object]],
    *,
    provider: str,
    capability: str,
    status: str,
    adapter: FallbackModelAdapter,
) -> None:
    meta = adapter.last_metadata
    tokens = (
        f"{meta.input_tokens}/{meta.output_tokens}"
        if meta and (meta.input_tokens is not None or meta.output_tokens is not None)
        else "n/a"
    )
    report.append(
        {
            "provider": provider,
            "capability": capability,
            "status": status,
            "latency_ms": meta.latency_ms if meta else "n/a",
            "finish_reason": meta.finish_reason if meta else "n/a",
            "tokens": tokens,
            "model": meta.actual_model if meta else "n/a",
        }
    )


@pytest.mark.parametrize("provider", TARGET_PROVIDERS)
def test_live_provider_inference(
    provider: ProviderName, capability_report: list[dict[str, object]]
) -> None:
    adapter = _build_single_provider_adapter(provider)
    try:
        msg = asyncio.run(
            adapter.ainvoke_text(
                "Reply in one short sentence explaining what monthly logo churn measures in SaaS."
            )
        )
        assert str(msg.content).strip()
        assert adapter.last_metadata is not None
        _record_row(
            capability_report,
            provider=provider,
            capability="inference",
            status="PASS",
            adapter=adapter,
        )
        print(
            f"\n[LIVE INFERENCE:{provider}] meta={adapter.last_metadata.model_dump()} "
            f"content={str(msg.content)[:160]}"
        )
    except Exception:
        _record_row(
            capability_report,
            provider=provider,
            capability="inference",
            status="FAIL",
            adapter=adapter,
        )
        raise


@pytest.mark.parametrize("provider", TARGET_PROVIDERS)
def test_live_provider_tool_calling(
    provider: ProviderName, capability_report: list[dict[str, object]]
) -> None:
    adapter = _build_single_provider_adapter(provider)
    try:
        msg = asyncio.run(
            adapter.ainvoke_with_tools(
                "Use get_synthetic_monthly_churn for the 'enterprise' segment.",
                tools=[get_synthetic_monthly_churn],
                system_prompt="Always call get_synthetic_monthly_churn before answering.",
            )
        )
        tool_calls = getattr(msg, "tool_calls", []) or []
        assert len(tool_calls) >= 1
        assert tool_calls[0]["name"] == "get_synthetic_monthly_churn"
        assert adapter.last_metadata is not None
        _record_row(
            capability_report,
            provider=provider,
            capability="tools",
            status="PASS",
            adapter=adapter,
        )
        print(
            f"\n[LIVE TOOLS:{provider}] meta={adapter.last_metadata.model_dump()} "
            f"tool_calls={tool_calls}"
        )
    except Exception:
        _record_row(
            capability_report,
            provider=provider,
            capability="tools",
            status="FAIL",
            adapter=adapter,
        )
        raise


@pytest.mark.parametrize("provider", TARGET_PROVIDERS)
def test_live_provider_structured_output(
    provider: ProviderName, capability_report: list[dict[str, object]]
) -> None:
    adapter = _build_single_provider_adapter(provider)
    try:
        result = asyncio.run(
            adapter.ainvoke_structured(
                "Extract a LiveChurnSummary with segment='enterprise' and a concise summary "
                "from this statement: Synthetic TaskFlow enterprise churn rose from 3.8% to 6.2%.",
                schema=LiveChurnSummary,
            )
        )
        assert isinstance(result, LiveChurnSummary)
        assert result.segment == "enterprise"
        assert adapter.last_metadata is not None
        _record_row(
            capability_report,
            provider=provider,
            capability="structured",
            status="PASS",
            adapter=adapter,
        )
        print(
            f"\n[LIVE STRUCTURED:{provider}] meta={adapter.last_metadata.model_dump()} "
            f"data={result.model_dump()}"
        )
    except Exception:
        _record_row(
            capability_report,
            provider=provider,
            capability="structured",
            status="FAIL",
            adapter=adapter,
        )
        raise


@pytest.mark.parametrize("provider", TARGET_PROVIDERS)
def test_live_provider_multi_turn_tool_calling(
    provider: ProviderName, capability_report: list[dict[str, object]]
) -> None:
    adapter = _build_single_provider_adapter(provider)
    tools = [get_synthetic_monthly_churn]
    system_prompt = (
        "You are ProductPulse's analytics assistant. Always call get_synthetic_monthly_churn "
        "first, then answer concisely using the returned numbers."
    )
    user_prompt = "What is the synthetic monthly churn for the 'enterprise' segment?"

    async def _run_turns():
        # Turn 1: model must request get_synthetic_monthly_churn
        turn1_msg = await adapter.ainvoke_with_tools(
            user_prompt, tools=tools, system_prompt=system_prompt
        )
        turn1_calls = getattr(turn1_msg, "tool_calls", []) or []
        assert len(turn1_calls) >= 1
        call = turn1_calls[0]
        assert call["name"] == "get_synthetic_monthly_churn"

        # Execute tool locally and construct ToolMessage
        tool_result = get_synthetic_monthly_churn.invoke(call["args"])
        tool_msg = ToolMessage(
            content=json.dumps(tool_result),
            tool_call_id=call["id"],
            name=call["name"],
        )

        # Turn 2: pass full message history back through tool-bound runnable
        turn2_messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
            turn1_msg,
            tool_msg,
        ]
        return await adapter.ainvoke_with_tools(turn2_messages, tools=tools)

    try:
        turn2_msg = asyncio.run(_run_turns())
        turn2_calls = getattr(turn2_msg, "tool_calls", []) or []
        turn2_text = str(turn2_msg.content).strip()

        assert len(turn2_calls) == 0, f"Expected final answer on Turn 2, got tool_calls={turn2_calls}"
        assert turn2_text, "Turn 2 returned empty content."
        assert any(
            token in turn2_text for token in ("6.2", "3.8", "2.4", "EV-SYN-CHURN-ENT-001")
        ), f"Turn 2 response did not reflect synthetic tool data: {turn2_text!r}"
        assert adapter.last_metadata is not None

        _record_row(
            capability_report,
            provider=provider,
            capability="multi_turn_tools",
            status="PASS",
            adapter=adapter,
        )
        print(
            f"\n[LIVE MULTI-TURN TOOLS:{provider}] meta={adapter.last_metadata.model_dump()} "
            f"turn2={turn2_text[:180]}"
        )
    except Exception:
        _record_row(
            capability_report,
            provider=provider,
            capability="multi_turn_tools",
            status="FAIL",
            adapter=adapter,
        )
        raise


@pytest.mark.parametrize("provider", TARGET_PROVIDERS)
def test_live_provider_parallel_tool_calling(
    provider: ProviderName, capability_report: list[dict[str, object]]
) -> None:
    adapter = _build_single_provider_adapter(provider)
    tools = [get_synthetic_monthly_churn, get_synthetic_support_ticket_count]
    try:
        msg = asyncio.run(
            adapter.ainvoke_with_tools(
                "In a single step, call BOTH get_synthetic_monthly_churn AND "
                "get_synthetic_support_ticket_count for customer_segment='enterprise'.",
                tools=tools,
                system_prompt=(
                    "You have two independent read-only analytics tools. "
                    "When asked for both metrics, emit both tool calls in parallel in one turn."
                ),
            )
        )
        tool_calls = getattr(msg, "tool_calls", []) or []
        called_names = {c["name"] for c in tool_calls}
        assert len(tool_calls) >= 2, f"Expected >=2 parallel tool calls, got {tool_calls}"
        assert {
            "get_synthetic_monthly_churn",
            "get_synthetic_support_ticket_count",
        }.issubset(called_names), f"Missing expected tool names in {called_names}"
        assert adapter.last_metadata is not None

        _record_row(
            capability_report,
            provider=provider,
            capability="parallel_tools",
            status="PASS",
            adapter=adapter,
        )
        print(
            f"\n[LIVE PARALLEL TOOLS:{provider}] meta={adapter.last_metadata.model_dump()} "
            f"tool_calls={tool_calls}"
        )
    except Exception:
        _record_row(
            capability_report,
            provider=provider,
            capability="parallel_tools",
            status="FAIL",
            adapter=adapter,
        )
        raise


def test_live_fallback_chain_inference(
    capability_report: list[dict[str, object]],
) -> None:
    settings = load_fallback_settings()
    adapter = FallbackModelAdapter(settings)
    msg = asyncio.run(
        adapter.ainvoke_text(
            "Reply in one short sentence explaining why SaaS teams track enterprise churn."
        )
    )
    assert str(msg.content).strip()
    assert adapter.last_metadata is not None
    _record_row(
        capability_report,
        provider=f"chain:{adapter.last_metadata.provider}",
        capability="fallback",
        status="PASS",
        adapter=adapter,
    )
    print(
        f"\n[LIVE FALLBACK CHAIN] configured={adapter.configured_provider_names} "
        f"meta={adapter.last_metadata.model_dump()}"
    )
