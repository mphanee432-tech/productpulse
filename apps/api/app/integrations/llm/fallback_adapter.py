"""Reusable multi-provider Internal Model Adapter using LangChain .with_fallbacks().

Implements Detailed System Design Part 14 (14.1–14.4) and NFR-10 / NFR-13 / NFR-19:
- Sequential fallback: Mistral -> Gemini -> OpenRouter (nvidia/nemotron-3.5-super-vl:free)
- Per-provider .bind_tools() / .with_structured_output() BEFORE chaining .with_fallbacks()
- Incomplete-response protection (empty content / finish_reason in {'length', 'max_tokens'})
- Structured execution metadata logging with zero secret exposure
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any, Literal, TypeVar

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from app.core.exceptions import (
    AllProvidersFailedError,
    IncompleteModelResponseError,
    ModelAdapterError,
)
from app.integrations.llm.fallback_config import FallbackModelSettings
from app.integrations.llm.providers import (
    RETRYABLE_EXCEPTIONS,
    ProviderEntry,
    build_configured_providers,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

TRUNCATED_FINISH_REASONS = frozenset({"length", "max_tokens"})
_RUN_ATTEMPTS: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "productpulse_llm_run_attempts", default=None
)


class ExecutionMetadata(BaseModel):
    """Normalized metadata recorded for every successful model call."""

    mode: Literal["text", "tools", "structured"]
    provider: str
    requested_model: str
    actual_model: str | None = None
    latency_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None
    fallback_occurred: bool
    attempt_index: int


def _normalize_text_content(content: Any) -> str:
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


def _extract_finish_reason(message: BaseMessage | None) -> str | None:
    if message is None:
        return None
    meta = getattr(message, "response_metadata", None) or {}
    raw = meta.get("finish_reason") or meta.get("stop_reason")
    if raw is None:
        return None
    return str(raw).strip()


def _extract_actual_model(message: BaseMessage | None, fallback_model_id: str) -> str:
    if message is None:
        return fallback_model_id
    meta = getattr(message, "response_metadata", None) or {}
    actual = meta.get("model_name") or meta.get("model")
    return str(actual) if actual else fallback_model_id


def _extract_tokens(message: BaseMessage | None) -> tuple[int | None, int | None, int | None]:
    if message is None:
        return None, None, None
    usage = getattr(message, "usage_metadata", None) or {}
    meta = getattr(message, "response_metadata", None) or {}
    token_usage = meta.get("token_usage") or {}

    in_tok = usage.get("input_tokens")
    if in_tok is None:
        in_tok = token_usage.get("prompt_tokens")

    out_tok = usage.get("output_tokens")
    if out_tok is None:
        out_tok = token_usage.get("completion_tokens")

    tot_tok = usage.get("total_tokens")
    if tot_tok is None:
        tot_tok = token_usage.get("total_tokens")

    return (
        int(in_tok) if in_tok is not None else None,
        int(out_tok) if out_tok is not None else None,
        int(tot_tok) if tot_tok is not None else None,
    )


def _validate_completeness(
    message: BaseMessage,
    *,
    provider: str,
    allow_tool_calls: bool,
) -> str | None:
    """Reject truncated or empty responses by raising IncompleteModelResponseError."""
    finish_reason = _extract_finish_reason(message)
    normalized_reason = finish_reason.lower() if finish_reason else None

    if normalized_reason in TRUNCATED_FINISH_REASONS:
        raise IncompleteModelResponseError(
            f"Provider '{provider}' returned truncated output (finish_reason={finish_reason!r}).",
            provider=provider,
            finish_reason=finish_reason,
        )

    tool_calls = getattr(message, "tool_calls", None) or []
    if allow_tool_calls and len(tool_calls) > 0:
        return finish_reason

    text = _normalize_text_content(getattr(message, "content", ""))
    if not text.strip():
        raise IncompleteModelResponseError(
            f"Provider '{provider}' returned empty content with no tool calls.",
            provider=provider,
            finish_reason=finish_reason,
        )

    return finish_reason


def _build_messages(
    prompt: str | Sequence[BaseMessage],
    system_prompt: str | None = None,
) -> list[BaseMessage]:
    if isinstance(prompt, str):
        msgs: list[BaseMessage] = []
        if system_prompt:
            msgs.append(SystemMessage(content=system_prompt))
        msgs.append(HumanMessage(content=prompt))
        return msgs
    msgs = list(prompt)
    if system_prompt and not any(isinstance(m, SystemMessage) for m in msgs):
        msgs.insert(0, SystemMessage(content=system_prompt))
    return msgs


class FallbackModelAdapter:
    """Internal Model Adapter encapsulating multi-provider LangChain `.with_fallbacks()`.

    Guarantees:
    - Applies `.bind_tools()` and `.with_structured_output()` per provider *before*
      chaining `.with_fallbacks()`.
    - Validates response completeness per provider so empty/truncated outputs
      automatically fall back to the next configured provider.
    - Logs normalized execution metadata without leaking credentials or secrets.
    """

    def __init__(
        self,
        settings: FallbackModelSettings | None = None,
        *,
        providers: Sequence[ProviderEntry] | None = None,
        temperature: float = 0.0,
        extra_retryable_exceptions: tuple[type[Exception], ...] = (),
    ) -> None:
        if providers is not None:
            if not providers:
                raise ModelAdapterError("At least one ProviderEntry must be supplied.")
            self.providers: list[ProviderEntry] = list(providers)
            self.settings = settings
        else:
            if settings is None:
                raise ModelAdapterError("Either settings or providers must be provided.")
            self.settings = settings
            self.providers = build_configured_providers(settings, temperature=temperature)

        self._exceptions_to_handle: tuple[type[Exception], ...] = (
            RETRYABLE_EXCEPTIONS + extra_retryable_exceptions
        )
        self._execution_history: list[ExecutionMetadata] = []

    @property
    def configured_provider_names(self) -> list[str]:
        return [entry.provider for entry in self.providers]

    @property
    def execution_history(self) -> list[ExecutionMetadata]:
        return list(self._execution_history)

    @property
    def last_metadata(self) -> ExecutionMetadata | None:
        return self._execution_history[-1] if self._execution_history else None

    def clear_history(self) -> None:
        self._execution_history.clear()

    def _record_attempt_failure(
        self,
        entry: ProviderEntry,
        attempt_index: int,
        latency_ms: float,
        exc: Exception,
    ) -> None:
        status_code = getattr(exc, "status_code", None)
        failure_record: dict[str, Any] = {
            "provider": entry.provider,
            "requested_model": entry.model_id,
            "attempt_index": attempt_index,
            "status": "failed",
            "error_type": type(exc).__name__,
            "status_code": status_code,
            "latency_ms": round(latency_ms, 2),
        }
        attempts = _RUN_ATTEMPTS.get()
        if attempts is not None:
            attempts.append(failure_record)
        logger.warning(
            "LLM provider attempt failed; falling back if another provider is available",
            extra=failure_record,
        )

    def _record_success(
        self,
        *,
        mode: Literal["text", "tools", "structured"],
        entry: ProviderEntry,
        attempt_index: int,
        latency_ms: float,
        raw_message: BaseMessage | None,
        finish_reason: str | None,
    ) -> ExecutionMetadata:
        in_tok, out_tok, tot_tok = _extract_tokens(raw_message)
        metadata = ExecutionMetadata(
            mode=mode,
            provider=entry.provider,
            requested_model=entry.model_id,
            actual_model=_extract_actual_model(raw_message, entry.model_id),
            latency_ms=round(latency_ms, 2),
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            finish_reason=finish_reason,
            fallback_occurred=attempt_index > 1,
            attempt_index=attempt_index,
        )
        self._execution_history.append(metadata)
        attempts = _RUN_ATTEMPTS.get()
        if attempts is not None:
            attempts.append(
                {
                    "provider": entry.provider,
                    "requested_model": entry.model_id,
                    "attempt_index": attempt_index,
                    "status": "success",
                    "latency_ms": metadata.latency_ms,
                    "finish_reason": finish_reason,
                }
            )
        logger.info("LLM provider execution succeeded", extra=metadata.model_dump())
        return metadata

    def _wrap_message_runnable(
        self,
        entry: ProviderEntry,
        runnable: Runnable,
        *,
        mode: Literal["text", "tools"],
        attempt_index: int,
    ) -> Runnable:
        allow_tool_calls = mode == "tools"

        def _sync_call(input_data: Any) -> BaseMessage:
            start = time.perf_counter()
            try:
                response = runnable.invoke(input_data)
                finish_reason = _validate_completeness(
                    response,
                    provider=entry.provider,
                    allow_tool_calls=allow_tool_calls,
                )
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_success(
                    mode=mode,
                    entry=entry,
                    attempt_index=attempt_index,
                    latency_ms=latency_ms,
                    raw_message=response,
                    finish_reason=finish_reason,
                )
                return response
            except Exception as exc:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_attempt_failure(entry, attempt_index, latency_ms, exc)
                raise

        async def _async_call(input_data: Any) -> BaseMessage:
            start = time.perf_counter()
            try:
                response = await runnable.ainvoke(input_data)
                finish_reason = _validate_completeness(
                    response,
                    provider=entry.provider,
                    allow_tool_calls=allow_tool_calls,
                )
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_success(
                    mode=mode,
                    entry=entry,
                    attempt_index=attempt_index,
                    latency_ms=latency_ms,
                    raw_message=response,
                    finish_reason=finish_reason,
                )
                return response
            except Exception as exc:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_attempt_failure(entry, attempt_index, latency_ms, exc)
                raise

        return RunnableLambda(_sync_call, afunc=_async_call)

    def _wrap_structured_runnable(
        self,
        entry: ProviderEntry,
        runnable: Runnable,
        *,
        schema: type[T],
        attempt_index: int,
    ) -> Runnable:
        def _validate_structured(result: Any) -> tuple[T, BaseMessage | None, str | None]:
            raw_message: BaseMessage | None = None
            parsed: Any = result
            parsing_error: Any = None

            if isinstance(result, dict) and "parsed" in result:
                raw_message = result.get("raw")
                parsed = result.get("parsed")
                parsing_error = result.get("parsing_error")

            finish_reason = _extract_finish_reason(raw_message)
            if finish_reason and finish_reason.lower() in TRUNCATED_FINISH_REASONS:
                raise IncompleteModelResponseError(
                    f"Provider '{entry.provider}' truncated structured output "
                    f"(finish_reason={finish_reason!r}).",
                    provider=entry.provider,
                    finish_reason=finish_reason,
                )

            if parsing_error is not None:
                raise IncompleteModelResponseError(
                    f"Provider '{entry.provider}' failed structured output parsing for {schema.__name__}.",
                    provider=entry.provider,
                    finish_reason=finish_reason,
                )

            if not isinstance(parsed, schema):
                raise IncompleteModelResponseError(
                    f"Provider '{entry.provider}' did not return a valid {schema.__name__} instance.",
                    provider=entry.provider,
                    finish_reason=finish_reason,
                )

            return parsed, raw_message, finish_reason

        def _sync_call(input_data: Any) -> T:
            start = time.perf_counter()
            try:
                result = runnable.invoke(input_data)
                parsed, raw_message, finish_reason = _validate_structured(result)
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_success(
                    mode="structured",
                    entry=entry,
                    attempt_index=attempt_index,
                    latency_ms=latency_ms,
                    raw_message=raw_message,
                    finish_reason=finish_reason,
                )
                return parsed
            except Exception as exc:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_attempt_failure(entry, attempt_index, latency_ms, exc)
                raise

        async def _async_call(input_data: Any) -> T:
            start = time.perf_counter()
            try:
                result = await runnable.ainvoke(input_data)
                parsed, raw_message, finish_reason = _validate_structured(result)
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_success(
                    mode="structured",
                    entry=entry,
                    attempt_index=attempt_index,
                    latency_ms=latency_ms,
                    raw_message=raw_message,
                    finish_reason=finish_reason,
                )
                return parsed
            except Exception as exc:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self._record_attempt_failure(entry, attempt_index, latency_ms, exc)
                raise

        return RunnableLambda(_sync_call, afunc=_async_call)

    def _chain_fallbacks(self, wrapped_runnables: list[Runnable]) -> Runnable:
        if len(wrapped_runnables) == 1:
            return wrapped_runnables[0]
        return wrapped_runnables[0].with_fallbacks(
            wrapped_runnables[1:],
            exceptions_to_handle=self._exceptions_to_handle,
        )

    def get_text_runnable(self) -> Runnable:
        """Return a fallback-chained runnable for standard chat completion."""
        wrapped = [
            self._wrap_message_runnable(entry, entry.model, mode="text", attempt_index=idx)
            for idx, entry in enumerate(self.providers, start=1)
        ]
        return self._chain_fallbacks(wrapped)

    def get_model_with_tools(self, tools: Sequence[BaseTool]) -> Runnable:
        """Bind tools on EACH provider first, then assemble `.with_fallbacks()`."""
        tool_list = list(tools)
        wrapped = [
            self._wrap_message_runnable(
                entry,
                entry.model.bind_tools(tool_list),
                mode="tools",
                attempt_index=idx,
            )
            for idx, entry in enumerate(self.providers, start=1)
        ]
        return self._chain_fallbacks(wrapped)

    def get_structured_model(self, pydantic_schema: type[T]) -> Runnable:
        """Apply `.with_structured_output(schema, include_raw=True)` per provider, then chain fallbacks."""
        wrapped = [
            self._wrap_structured_runnable(
                entry,
                entry.model.with_structured_output(pydantic_schema, include_raw=True),
                schema=pydantic_schema,
                attempt_index=idx,
            )
            for idx, entry in enumerate(self.providers, start=1)
        ]
        return self._chain_fallbacks(wrapped)

    async def _execute_with_tracking(
        self,
        runnable: Runnable,
        messages: list[BaseMessage],
    ) -> Any:
        attempts: list[dict[str, Any]] = []
        token = _RUN_ATTEMPTS.set(attempts)
        try:
            return await runnable.ainvoke(messages)
        except Exception as exc:
            summary = ", ".join(
                f"{a['provider']}={a.get('error_type')}"
                + (f"(HTTP {a['status_code']})" if a.get("status_code") else "")
                for a in attempts
            )
            raise AllProvidersFailedError(
                f"All configured LLM providers failed ({len(attempts)} attempt(s)): {summary or type(exc).__name__}",
                attempts=attempts,
            ) from exc
        finally:
            _RUN_ATTEMPTS.reset(token)

    async def ainvoke_text(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        system_prompt: str | None = None,
    ) -> AIMessage:
        """Execute non-streaming chat completion across the fallback chain."""
        messages = _build_messages(prompt, system_prompt)
        return await self._execute_with_tracking(self.get_text_runnable(), messages)

    async def ainvoke_with_tools(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        tools: Sequence[BaseTool],
        system_prompt: str | None = None,
    ) -> AIMessage:
        """Execute a tool-bound model call (supports parallel tool calls) across fallbacks."""
        messages = _build_messages(prompt, system_prompt)
        return await self._execute_with_tracking(self.get_model_with_tools(tools), messages)

    async def ainvoke_structured(
        self,
        prompt: str | Sequence[BaseMessage],
        *,
        schema: type[T],
        system_prompt: str | None = None,
    ) -> T:
        """Execute a Pydantic-validated structured output call across the fallback chain."""
        messages = _build_messages(prompt, system_prompt)
        return await self._execute_with_tracking(self.get_structured_model(schema), messages)


# Convenient alias matching the ProductPulse System Design terminology
MultiProviderModelAdapter = FallbackModelAdapter
