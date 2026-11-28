"""Shared internal model adapter wrapping langchain-openai behind ProductPulse contracts."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from app.core.config import LLMGatewaySettings
from app.core.exceptions import (
    IncompleteGenerationError,
    ProductPulseLLMError,
    StructuredOutputError,
)
from app.integrations.llm.gateway import GatewayClient, UsageRecorder
from app.integrations.llm.schemas import (
    GatewayHealthResult,
    LLMStreamResponse,
    LLMStructuredResponse,
    LLMTextResponse,
    LLMToolResponse,
    ModelInfo,
    ProviderMetadata,
    TokenUsage,
    ToolCallRecord,
)

T = TypeVar("T", bound=BaseModel)

COMPLETE_FINISH_REASONS = frozenset({"stop", "tool_calls"})


def _extract_usage(message: BaseMessage | None) -> TokenUsage:
    if message is None:
        return TokenUsage()
    usage_meta = getattr(message, "usage_metadata", None) or {}
    resp_meta = getattr(message, "response_metadata", None) or {}
    token_usage = resp_meta.get("token_usage") or {}

    prompt_tokens = usage_meta.get("input_tokens")
    if prompt_tokens is None:
        prompt_tokens = token_usage.get("prompt_tokens")

    completion_tokens = usage_meta.get("output_tokens")
    if completion_tokens is None:
        completion_tokens = token_usage.get("completion_tokens")

    total_tokens = usage_meta.get("total_tokens")
    if total_tokens is None:
        total_tokens = token_usage.get("total_tokens")

    return TokenUsage(
        prompt_tokens=int(prompt_tokens) if prompt_tokens is not None else None,
        completion_tokens=int(completion_tokens) if completion_tokens is not None else None,
        total_tokens=int(total_tokens) if total_tokens is not None else None,
    )


def _extract_provider_metadata(
    settings: LLMGatewaySettings,
    message: BaseMessage | None,
    captured_headers: dict[str, str],
) -> ProviderMetadata:
    resp_meta = (getattr(message, "response_metadata", None) or {}) if message is not None else {}
    actual_model = resp_meta.get("model_name") or resp_meta.get("model") or captured_headers.get("x-model")
    routed_via = (
        captured_headers.get("x-routed-via")
        or captured_headers.get("x-openrouter-provider")
        or captured_headers.get("x-provider")
        or resp_meta.get("provider")
    )
    finish_reason = resp_meta.get("finish_reason")
    response_id = resp_meta.get("id") or getattr(message, "id", None)

    return ProviderMetadata(
        configured_gateway=settings.llm_provider,
        requested_model=settings.llm_model,
        actual_model=str(actual_model) if actual_model else None,
        routed_via=str(routed_via) if routed_via else None,
        provider_name=str(routed_via) if routed_via else settings.llm_provider,
        response_id=str(response_id) if response_id else None,
        finish_reason=str(finish_reason) if finish_reason else None,
        raw_headers=captured_headers,
    )


def _extract_json_object(text: str) -> str:
    """Extract a JSON object/array from plain text or markdown code fences."""
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _normalize_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "".join(parts)
    return str(content or "")


class ModelAdapter:
    """Shared internal adapter decoupling ProductPulse agents from gateway specifics.

    Wraps `langchain_openai.ChatOpenAI` with:
    - Environment-based gateway configuration (FreeLLMAPI local / OpenRouter prod)
    - Application-controlled bounded retries (SDK `max_retries=0`)
    - Raw HTTP header capture (`x-routed-via`, provider headers)
    - Token usage recording across all direct and LangGraph calls
    - Incomplete-response / finish-reason validation
    """

    def __init__(
        self,
        settings: LLMGatewaySettings,
        *,
        usage_recorder: UsageRecorder | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        temperature: float = 0.0,
    ) -> None:
        self.settings = settings
        self.usage_recorder = usage_recorder or UsageRecorder()
        self.gateway = GatewayClient(
            settings,
            http_client=http_client,
            sleep_fn=sleep_fn,
        )
        self.temperature = temperature
        self._chat_model = ChatOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            temperature=temperature,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
            http_client=self.gateway.http_client,
            stream_usage=True,
        )

    def close(self) -> None:
        self.gateway.close()

    def check_connectivity(self) -> GatewayHealthResult:
        return self.gateway.check_connectivity()

    def discover_models(self) -> list[ModelInfo]:
        return self.gateway.discover_models()

    def _build_messages(
        self,
        prompt: str | Sequence[BaseMessage],
        system_prompt: str | None = None,
    ) -> list[BaseMessage]:
        if isinstance(prompt, str):
            messages: list[BaseMessage] = []
            if system_prompt:
                messages.append(SystemMessage(content=system_prompt))
            messages.append(HumanMessage(content=prompt))
            return messages
        messages = list(prompt)
        if system_prompt and not any(isinstance(m, SystemMessage) for m in messages):
            messages.insert(0, SystemMessage(content=system_prompt))
        return messages

    def invoke_text(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        operation: str = "chat_completion",
        require_complete: bool = True,
    ) -> LLMTextResponse:
        """Execute a non-streaming chat completion with completion & usage tracking."""
        messages = self._build_messages(prompt, system_prompt)
        invoke_kwargs: dict[str, Any] = {}
        if max_tokens is not None:
            invoke_kwargs["max_tokens"] = max_tokens

        start = time.perf_counter()
        try:
            ai_msg, attempts = self.gateway.execute_with_retry(
                lambda: self._chat_model.invoke(messages, **invoke_kwargs),
                operation=operation,
            )
        except ProductPulseLLMError as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            self.usage_recorder.record(
                operation=operation,
                gateway=self.settings.llm_provider,
                requested_model=self.settings.llm_model,
                actual_model=None,
                routed_via=self.gateway.header_hook.last_headers.get("x-routed-via"),
                status="error",
                latency_ms=latency_ms,
                attempts=getattr(exc, "attempts", 1),
                error_code=exc.code,
            )
            raise

        latency_ms = (time.perf_counter() - start) * 1000.0
        usage = _extract_usage(ai_msg)
        provider = _extract_provider_metadata(
            self.settings, ai_msg, self.gateway.header_hook.last_headers
        )
        content = _normalize_content(ai_msg.content)
        finish_reason = provider.finish_reason
        completed = bool(content.strip()) and (
            finish_reason is None or finish_reason in COMPLETE_FINISH_REASONS
        )

        if require_complete and not completed:
            self.usage_recorder.record(
                operation=operation,
                gateway=self.settings.llm_provider,
                requested_model=self.settings.llm_model,
                actual_model=provider.actual_model,
                routed_via=provider.routed_via,
                status="incomplete",
                latency_ms=latency_ms,
                attempts=attempts,
                usage=usage,
                error_code="MODEL_GENERATION_INCOMPLETE",
            )
            raise IncompleteGenerationError(
                f"Incomplete generation for {operation}: finish_reason={finish_reason!r}",
                finish_reason=finish_reason,
                stream_completed=False,
            )

        self.usage_recorder.record(
            operation=operation,
            gateway=self.settings.llm_provider,
            requested_model=self.settings.llm_model,
            actual_model=provider.actual_model,
            routed_via=provider.routed_via,
            status="success",
            latency_ms=latency_ms,
            attempts=attempts,
            usage=usage,
        )

        return LLMTextResponse(
            content=content,
            finish_reason=finish_reason,
            completed=completed,
            provider=provider,
            usage=usage,
            latency_ms=round(latency_ms, 2),
            attempts=attempts,
        )

    def invoke_structured(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        schema: type[T],
        system_prompt: str | None = None,
        operation: str = "structured_output",
    ) -> LLMStructuredResponse[T]:
        """Generate and validate a Pydantic structured JSON output.

        Tries native `with_structured_output(..., include_raw=True)` first, then
        falls back to strict JSON-prompted parsing with Pydantic validation if the
        underlying free model/provider does not support native structured output.
        """
        messages = self._build_messages(prompt, system_prompt)
        start = time.perf_counter()

        # Attempt 1: Native LangChain structured output
        try:
            structured_runnable = self._chat_model.with_structured_output(
                schema, include_raw=True
            )
            result, attempts = self.gateway.execute_with_retry(
                lambda: structured_runnable.invoke(messages),
                operation=operation,
            )
            parsed = result.get("parsed") if isinstance(result, dict) else None
            raw_msg = result.get("raw") if isinstance(result, dict) else None
            parsing_error = result.get("parsing_error") if isinstance(result, dict) else None

            if isinstance(parsed, schema) and parsing_error is None:
                latency_ms = (time.perf_counter() - start) * 1000.0
                usage = _extract_usage(raw_msg)
                provider = _extract_provider_metadata(
                    self.settings, raw_msg, self.gateway.header_hook.last_headers
                )
                self.usage_recorder.record(
                    operation=operation,
                    gateway=self.settings.llm_provider,
                    requested_model=self.settings.llm_model,
                    actual_model=provider.actual_model,
                    routed_via=provider.routed_via,
                    status="success",
                    latency_ms=latency_ms,
                    attempts=attempts,
                    usage=usage,
                )
                return LLMStructuredResponse[T](
                    data=parsed,
                    strategy_used="native_structured_output",
                    finish_reason=provider.finish_reason,
                    provider=provider,
                    usage=usage,
                    latency_ms=round(latency_ms, 2),
                    attempts=attempts,
                )
        except (ProductPulseLLMError, Exception):
            # Fall through to strict JSON-prompted validation unless rate-limit/timeout
            pass

        # Attempt 2: Explicit JSON schema prompt + strict Pydantic validation
        schema_json = json.dumps(schema.model_json_schema(), indent=2)
        json_system = (
            (system_prompt + "\n\n" if system_prompt else "")
            + "Return ONLY a valid JSON object matching this exact JSON Schema. "
            + "Do not include markdown prose or extra text outside the JSON object.\n"
            + schema_json
        )
        text_resp = self.invoke_text(
            prompt,
            system_prompt=json_system,
            operation=f"{operation}_json_fallback",
            require_complete=True,
        )
        candidate = _extract_json_object(text_resp.content)
        try:
            validated = schema.model_validate_json(candidate)
        except ValidationError as exc:
            raise StructuredOutputError(
                f"Model output failed Pydantic validation for {schema.__name__}: {exc}"
            ) from exc

        total_latency_ms = (time.perf_counter() - start) * 1000.0
        return LLMStructuredResponse[T](
            data=validated,
            strategy_used="json_prompt_validated",
            finish_reason=text_resp.finish_reason,
            provider=text_resp.provider,
            usage=text_resp.usage,
            latency_ms=round(total_latency_ms, 2),
            attempts=text_resp.attempts,
        )

    def invoke_with_tools(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        tools: Sequence[BaseTool],
        system_prompt: str | None = None,
        max_tool_rounds: int = 2,
        operation: str = "tool_calling",
    ) -> LLMToolResponse:
        """Bind tools to the shared chat model and execute a bounded tool-calling loop."""
        tool_map = {tool.name: tool for tool in tools}
        bound_model = self._chat_model.bind_tools(list(tools))
        messages = self._build_messages(prompt, system_prompt)

        total_usage = TokenUsage()
        tool_records: list[ToolCallRecord] = []
        total_attempts = 0
        last_ai_msg: AIMessage | None = None
        last_headers: dict[str, str] = {}
        start = time.perf_counter()

        for round_idx in range(max_tool_rounds + 1):
            round_start = time.perf_counter()
            ai_msg, attempts = self.gateway.execute_with_retry(
                lambda: bound_model.invoke(messages),
                operation=f"{operation}_round_{round_idx + 1}",
            )
            round_latency = (time.perf_counter() - round_start) * 1000.0
            total_attempts += attempts
            last_ai_msg = ai_msg
            last_headers = self.gateway.header_hook.last_headers
            round_usage = _extract_usage(ai_msg)
            total_usage = total_usage.add(round_usage)
            round_provider = _extract_provider_metadata(self.settings, ai_msg, last_headers)

            self.usage_recorder.record(
                operation=f"{operation}_round_{round_idx + 1}",
                gateway=self.settings.llm_provider,
                requested_model=self.settings.llm_model,
                actual_model=round_provider.actual_model,
                routed_via=round_provider.routed_via,
                status="success",
                latency_ms=round_latency,
                attempts=attempts,
                usage=round_usage,
            )

            messages.append(ai_msg)
            requested_calls = getattr(ai_msg, "tool_calls", None) or []
            if not requested_calls or round_idx >= max_tool_rounds:
                break

            for call in requested_calls:
                name = call["name"]
                args = call.get("args", {})
                call_id = call.get("id", f"call_{len(tool_records) + 1}")
                if name not in tool_map:
                    tool_output: Any = {"error": f"Unauthorized or unknown tool: {name}"}
                else:
                    tool_output = tool_map[name].invoke(args)
                tool_records.append(
                    ToolCallRecord(tool_name=name, arguments=args, result=tool_output)
                )
                serialized = (
                    tool_output if isinstance(tool_output, str) else json.dumps(tool_output)
                )
                messages.append(ToolMessage(content=serialized, tool_call_id=call_id))

        total_latency_ms = (time.perf_counter() - start) * 1000.0
        provider = _extract_provider_metadata(self.settings, last_ai_msg, last_headers)
        final_content = _normalize_content(last_ai_msg.content if last_ai_msg else "")

        return LLMToolResponse(
            content=final_content,
            tool_calls=tool_records,
            finish_reason=provider.finish_reason,
            provider=provider,
            usage=total_usage,
            latency_ms=round(total_latency_ms, 2),
            attempts=total_attempts,
        )

    def stream_text(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        operation: str = "stream_chat",
        require_complete: bool = True,
    ) -> LLMStreamResponse:
        """Stream completion chunks and enforce finish-reason completion checks."""
        messages = self._build_messages(prompt, system_prompt)
        stream_kwargs: dict[str, Any] = {}
        if max_tokens is not None:
            stream_kwargs["max_tokens"] = max_tokens

        start = time.perf_counter()

        def _consume_stream() -> tuple[list[str], BaseMessage | None, str | None, TokenUsage]:
            text_chunks: list[str] = []
            aggregated: Any = None
            finish_reason: str | None = None
            usage = TokenUsage()

            for chunk in self._chat_model.stream(messages, **stream_kwargs):
                piece = _normalize_content(chunk.content)
                if piece:
                    text_chunks.append(piece)
                aggregated = chunk if aggregated is None else aggregated + chunk
                chunk_meta = getattr(chunk, "response_metadata", None) or {}
                if chunk_meta.get("finish_reason"):
                    finish_reason = str(chunk_meta["finish_reason"])
                chunk_usage = _extract_usage(chunk)
                if (
                    chunk_usage.prompt_tokens is not None
                    or chunk_usage.completion_tokens is not None
                    or chunk_usage.total_tokens is not None
                ):
                    usage = chunk_usage

            return text_chunks, aggregated, finish_reason, usage

        try:
            (chunks, aggregated, finish_reason, usage), attempts = self.gateway.execute_with_retry(
                _consume_stream,
                operation=operation,
            )
        except ProductPulseLLMError as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            self.usage_recorder.record(
                operation=operation,
                gateway=self.settings.llm_provider,
                requested_model=self.settings.llm_model,
                actual_model=None,
                routed_via=self.gateway.header_hook.last_headers.get("x-routed-via"),
                status="error",
                latency_ms=latency_ms,
                attempts=getattr(exc, "attempts", 1),
                error_code=exc.code,
            )
            raise

        latency_ms = (time.perf_counter() - start) * 1000.0
        provider = _extract_provider_metadata(
            self.settings, aggregated, self.gateway.header_hook.last_headers
        )
        if finish_reason:
            provider.finish_reason = finish_reason

        full_text = "".join(chunks)
        stream_completed = bool(full_text.strip()) and (
            provider.finish_reason in COMPLETE_FINISH_REASONS
        )

        if require_complete and not stream_completed:
            self.usage_recorder.record(
                operation=operation,
                gateway=self.settings.llm_provider,
                requested_model=self.settings.llm_model,
                actual_model=provider.actual_model,
                routed_via=provider.routed_via,
                status="incomplete",
                latency_ms=latency_ms,
                attempts=attempts,
                usage=usage,
                error_code="MODEL_GENERATION_INCOMPLETE",
            )
            raise IncompleteGenerationError(
                f"Stream did not complete cleanly: finish_reason={provider.finish_reason!r}, "
                f"chunks={len(chunks)}.",
                finish_reason=provider.finish_reason,
                stream_completed=False,
            )

        self.usage_recorder.record(
            operation=operation,
            gateway=self.settings.llm_provider,
            requested_model=self.settings.llm_model,
            actual_model=provider.actual_model,
            routed_via=provider.routed_via,
            status="success",
            latency_ms=latency_ms,
            attempts=attempts,
            usage=usage,
        )

        return LLMStreamResponse(
            content=full_text,
            chunk_count=len(chunks),
            chunks=chunks,
            finish_reason=provider.finish_reason,
            stream_completed=stream_completed,
            provider=provider,
            usage=usage,
            latency_ms=round(latency_ms, 2),
            attempts=attempts,
        )
