"""Offline unit tests for the V0 multi-provider Internal Model Adapter & LangGraph POC.

Runs 100% offline with deterministic fake/mocked provider runnables (no network calls).
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel, Field

from app.core.exceptions import (
    AllProvidersFailedError,
    IncompleteModelResponseError,
    ModelAdapterError,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.integrations.llm.providers import ProviderEntry, build_configured_providers
from app.orchestration.fallback_poc_graph import (
    InvestigationSynthesis,
    build_fallback_poc_graph,
    get_synthetic_feedback_themes,
)
from app.tools.synthetic_analytics import get_synthetic_monthly_churn


class FakeStructuredResult(BaseModel):
    topic: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class FakeProviderModel:
    """Deterministic fake chat model supporting text, .bind_tools(), and .with_structured_output()."""

    def __init__(
        self,
        *,
        text_handler=None,
        tools_handler=None,
        structured_handler=None,
    ) -> None:
        self.text_calls = 0
        self.tool_calls_count = 0
        self.structured_calls = 0
        self.bound_tool_names: list[str] = []
        self._text_handler = text_handler
        self._tools_handler = tools_handler
        self._structured_handler = structured_handler

    def invoke(self, input_data: Any) -> AIMessage:
        self.text_calls += 1
        return self._text_handler(input_data)

    async def ainvoke(self, input_data: Any) -> AIMessage:
        return self.invoke(input_data)

    def bind_tools(self, tools: list[Any]):
        self.bound_tool_names = [t.name for t in tools]

        def _sync(input_data: Any) -> AIMessage:
            self.tool_calls_count += 1
            return self._tools_handler(input_data)

        async def _async(input_data: Any) -> AIMessage:
            return _sync(input_data)

        return RunnableLambda(_sync, afunc=_async)

    def with_structured_output(self, schema: type[BaseModel], *, include_raw: bool = True):
        assert include_raw is True

        def _sync(input_data: Any) -> dict[str, Any]:
            self.structured_calls += 1
            return self._structured_handler(input_data, schema)

        async def _async(input_data: Any) -> dict[str, Any]:
            return _sync(input_data)

        return RunnableLambda(_sync, afunc=_async)


def _ok_message(
    content: str,
    *,
    model_name: str,
    finish_reason: str = "stop",
    tool_calls: list[dict[str, Any]] | None = None,
) -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=tool_calls or [],
        response_metadata={
            "model_name": model_name,
            "finish_reason": finish_reason,
        },
        usage_metadata={
            "input_tokens": 25,
            "output_tokens": 12,
            "total_tokens": 37,
        },
    )


def _http_status_error(status_code: int, url: str = "https://api.example.com/v1/chat/completions") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", url)
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=request, response=response)


def _openai_429() -> openai.RateLimitError:
    request = httpx.Request("POST", "https://api.mistral.ai/v1/chat/completions")
    response = httpx.Response(429, request=request)
    return openai.RateLimitError("Rate limited", response=response, body={"error": "rate_limit"})


class TestConfigAndPartialKeys:
    def test_partial_key_initialization_skips_missing_provider_with_warning(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in ("MISTRAL_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY"):
            monkeypatch.delenv(var, raising=False)
        settings = load_fallback_settings(
            env_file=None,
            overrides={
                "MISTRAL_API_KEY": None,
                "GEMINI_API_KEY": "synthetic-gemini-key",
                "OPENROUTER_API_KEY": "synthetic-openrouter-key",
                "NVIDIA_API_KEY": None,
            },
        )
        with caplog.at_level(logging.WARNING):
            entries = build_configured_providers(
                settings,
                provider_factory=lambda p, s: FakeProviderModel(),
            )

        assert [e.provider for e in entries] == ["gemini", "openrouter"]
        assert "Skipping unconfigured LLM provider" in caplog.text

    def test_zero_configured_providers_raises_model_adapter_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in ("MISTRAL_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY"):
            monkeypatch.delenv(var, raising=False)
        settings = load_fallback_settings(
            env_file=None,
            overrides={
                "MISTRAL_API_KEY": None,
                "GEMINI_API_KEY": "",
                "OPENROUTER_API_KEY": "replace-with-openrouter-api-key",
                "NVIDIA_API_KEY": "replace-with-nvidia-api-key",
            },
        )
        with pytest.raises(ModelAdapterError, match="Zero LLM providers"):
            build_configured_providers(settings)

    def test_rejects_openrouter_free_model(self) -> None:
        with pytest.raises(ModelAdapterError, match="openrouter/free"):
            load_fallback_settings(
                env_file=None,
                overrides={"OPENROUTER_MODEL_ID": "openrouter/free"},
            )

    def test_env_file_loading_ignores_unrelated_keys_and_respects_os_precedence(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.integrations.llm.fallback_config import DEFAULT_ENV_FILE

        assert DEFAULT_ENV_FILE == Path(__file__).resolve().parents[1] / ".env"

        for var in (
            "MISTRAL_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
            "MODEL_MAX_TOKENS",
            "MODEL_TIMEOUT_SECONDS",
        ):
            monkeypatch.delenv(var, raising=False)

        env_path = tmp_path / ".env"
        # Include UTF-8 BOM, unrelated legacy keys, and empty MODEL_MAX_TOKENS
        env_path.write_text(
            "\ufeffMISTRAL_API_KEY=from-dotenv-mistral\n"
            "GEMINI_API_KEY=from-dotenv-gemini\n"
            "OPENROUTER_API_KEY=from-dotenv-openrouter\n"
            "MODEL_MAX_TOKENS=\n"
            "UNRELATED_KEY=should_be_ignored\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("GEMINI_API_KEY", "from-os-env-gemini")

        settings = load_fallback_settings(env_file=env_path)
        assert settings.mistral_api_key is not None
        assert settings.mistral_api_key.get_secret_value() == "from-dotenv-mistral"
        assert settings.gemini_api_key is not None
        assert settings.gemini_api_key.get_secret_value() == "from-os-env-gemini"
        assert settings.openrouter_api_key is not None
        assert settings.openrouter_api_key.get_secret_value() == "from-dotenv-openrouter"
        assert settings.model_max_tokens is None
        assert settings.model_timeout_seconds == 30.0

    def test_omits_max_tokens_when_none_across_all_providers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.integrations.llm import providers as providers_mod

        captured: dict[str, dict[str, Any]] = {}

        def _fake_mistral(**kwargs: Any) -> str:
            captured["mistral"] = kwargs
            return "mistral-client"

        def _fake_gemini(**kwargs: Any) -> str:
            captured["gemini"] = kwargs
            return "gemini-client"

        def _fake_openrouter(**kwargs: Any) -> str:
            captured["openrouter"] = kwargs
            return "openrouter-client"

        monkeypatch.setattr(providers_mod, "ChatMistralAI", _fake_mistral)
        monkeypatch.setattr(providers_mod, "ChatGoogleGenerativeAI", _fake_gemini)
        monkeypatch.setattr(providers_mod, "ChatOpenAI", _fake_openrouter)

        settings = load_fallback_settings(
            env_file=None,
            overrides={
                "MISTRAL_API_KEY": "syn-mistral",
                "GEMINI_API_KEY": "syn-gemini",
                "OPENROUTER_API_KEY": "syn-openrouter",
                "MODEL_MAX_TOKENS": "",
            },
        )
        assert settings.model_max_tokens is None

        providers_mod.build_provider_model("mistral", settings)
        providers_mod.build_provider_model("gemini", settings)
        providers_mod.build_provider_model("openrouter", settings)

        assert "max_tokens" not in captured["mistral"]
        assert "max_output_tokens" not in captured["gemini"]
        assert "max_tokens" not in captured["openrouter"]
        assert captured["mistral"]["timeout"] == 30.0
        assert captured["gemini"]["timeout"] == 30.0
        assert captured["openrouter"]["timeout"] == 30.0


class TestFallbackBehavior:
    def test_primary_mistral_succeeds_without_calling_fallbacks(self) -> None:
        mistral = FakeProviderModel(
            text_handler=lambda _: _ok_message("Mistral OK", model_name="mistral-small-2603")
        )
        gemini = FakeProviderModel(
            text_handler=lambda _: _ok_message("Gemini OK", model_name="gemini-3.5-flash-lite")
        )
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message(
                "Nemotron OK", model_name="nvidia/nemotron-3.5-super-vl:free"
            )
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        result = asyncio.run(adapter.ainvoke_text("Synthetic churn check"))
        assert result.content == "Mistral OK"
        assert mistral.text_calls == 1
        assert gemini.text_calls == 0
        assert openrouter.text_calls == 0

        meta = adapter.last_metadata
        assert meta is not None
        assert meta.provider == "mistral"
        assert meta.actual_model == "mistral-small-2603"
        assert meta.fallback_occurred is False
        assert meta.input_tokens == 25
        assert meta.output_tokens == 12
        assert meta.finish_reason == "stop"

    def test_primary_429_or_timeout_falls_back_to_gemini(self) -> None:
        def _fail_429(_):
            raise _openai_429()

        mistral = FakeProviderModel(text_handler=_fail_429)
        gemini = FakeProviderModel(
            text_handler=lambda _: _ok_message("Gemini fallback OK", model_name="gemini-3.5-flash-lite")
        )
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message("OpenRouter", model_name="nvidia/nemotron-3.5-super-vl:free")
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        result = asyncio.run(adapter.ainvoke_text("Synthetic prompt"))
        assert result.content == "Gemini fallback OK"
        assert mistral.text_calls == 1
        assert gemini.text_calls == 1
        assert openrouter.text_calls == 0
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "gemini"
        assert adapter.last_metadata.fallback_occurred is True

    @pytest.mark.parametrize(
        "bad_gemini_msg",
        [
            _ok_message("Partial cut off...", model_name="gemini-3.5-flash-lite", finish_reason="length"),
            _ok_message("   ", model_name="gemini-3.5-flash-lite", finish_reason="stop"),
        ],
    )
    def test_primary_500_and_gemini_incomplete_falls_back_to_openrouter(
        self, bad_gemini_msg: AIMessage
    ) -> None:
        def _fail_500(_):
            raise _http_status_error(500)

        mistral = FakeProviderModel(text_handler=_fail_500)
        gemini = FakeProviderModel(text_handler=lambda _: bad_gemini_msg)
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message(
                "Nemotron recovered cleanly",
                model_name="nvidia/nemotron-3.5-super-vl:free",
            )
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        result = asyncio.run(adapter.ainvoke_text("Synthetic prompt"))
        assert result.content == "Nemotron recovered cleanly"
        assert mistral.text_calls == 1
        assert gemini.text_calls == 1
        assert openrouter.text_calls == 1
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "openrouter"
        assert adapter.last_metadata.actual_model == "nvidia/nemotron-3.5-super-vl:free"
        assert adapter.last_metadata.fallback_occurred is True
        assert adapter.last_metadata.attempt_index == 3

    def test_all_three_providers_fail_raises_all_providers_failed_error(self) -> None:
        mistral = FakeProviderModel(text_handler=lambda _: (_ for _ in ()).throw(_openai_429()))
        gemini = FakeProviderModel(
            text_handler=lambda _: (_ for _ in ()).throw(httpx.ReadTimeout("timeout"))
        )
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message("", model_name="nvidia/nemotron-3.5-super-vl:free")
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        with pytest.raises(AllProvidersFailedError) as exc_info:
            asyncio.run(adapter.ainvoke_text("Synthetic prompt"))

        assert len(exc_info.value.attempts) == 3
        assert [a["provider"] for a in exc_info.value.attempts] == [
            "mistral",
            "gemini",
            "openrouter",
        ]
        assert exc_info.value.attempts[2]["error_type"] == IncompleteModelResponseError.__name__

    def test_structured_output_fallback_returns_valid_pydantic_instance(self) -> None:
        mistral = FakeProviderModel(
            structured_handler=lambda _inp, _schema: {
                "raw": _ok_message("not valid json", model_name="mistral-small-2603"),
                "parsed": None,
                "parsing_error": ValueError("Invalid JSON"),
            }
        )
        gemini = FakeProviderModel(
            structured_handler=lambda _inp, schema: {
                "raw": _ok_message('{"topic":"churn","confidence":0.85}', model_name="gemini-3.5-flash-lite"),
                "parsed": schema(topic="churn", confidence=0.85),
                "parsing_error": None,
            }
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
            ]
        )

        result = asyncio.run(
            adapter.ainvoke_structured("Return structured churn topic", schema=FakeStructuredResult)
        )
        assert isinstance(result, FakeStructuredResult)
        assert result.topic == "churn"
        assert result.confidence == 0.85
        assert mistral.structured_calls == 1
        assert gemini.structured_calls == 1
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "gemini"
        assert adapter.last_metadata.fallback_occurred is True

    def test_tool_calling_fallback_supports_parallel_tool_calls(self) -> None:
        mistral = FakeProviderModel(
            tools_handler=lambda _: (_ for _ in ()).throw(_http_status_error(503))
        )
        gemini = FakeProviderModel(
            tools_handler=lambda _: _ok_message(
                "",
                model_name="gemini-3.5-flash-lite",
                finish_reason="tool_calls",
                tool_calls=[
                    {
                        "name": "get_synthetic_monthly_churn",
                        "args": {"customer_segment": "enterprise"},
                        "id": "call_1",
                    },
                    {
                        "name": "get_synthetic_feedback_themes",
                        "args": {"customer_segment": "enterprise"},
                        "id": "call_2",
                    },
                ],
            )
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
            ]
        )

        tools = [get_synthetic_monthly_churn, get_synthetic_feedback_themes]
        result = asyncio.run(
            adapter.ainvoke_with_tools("Check enterprise churn and feedback themes", tools=tools)
        )
        assert len(result.tool_calls) == 2
        assert {c["name"] for c in result.tool_calls} == {
            "get_synthetic_monthly_churn",
            "get_synthetic_feedback_themes",
        }
        assert mistral.tool_calls_count == 1
        assert gemini.tool_calls_count == 1
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "gemini"
        assert adapter.last_metadata.fallback_occurred is True


class TestLangGraphIntegrationAndBoundaries:
    def test_langgraph_stategraph_executes_end_to_end_with_fallback(self) -> None:
        # Primary fails tool call -> Gemini returns parallel tool calls
        # Primary succeeds text summary; Primary fails structured -> Gemini returns valid InvestigationSynthesis
        mistral = FakeProviderModel(
            tools_handler=lambda _: (_ for _ in ()).throw(_openai_429()),
            text_handler=lambda _: _ok_message(
                "Enterprise churn rose from 3.8% to 6.2% (EV-SYN-CHURN-ENT-001).",
                model_name="mistral-small-2603",
            ),
            structured_handler=lambda _inp, _schema: {
                "raw": _ok_message("truncated", model_name="mistral-small-2603", finish_reason="length"),
                "parsed": None,
                "parsing_error": None,
            },
        )
        gemini = FakeProviderModel(
            tools_handler=lambda _: _ok_message(
                "",
                model_name="gemini-3.5-flash-lite",
                finish_reason="tool_calls",
                tool_calls=[
                    {
                        "name": "get_synthetic_monthly_churn",
                        "args": {"customer_segment": "enterprise"},
                        "id": "call_1",
                    },
                    {
                        "name": "get_synthetic_feedback_themes",
                        "args": {"customer_segment": "enterprise"},
                        "id": "call_2",
                    },
                ],
            ),
            text_handler=lambda _: _ok_message("unused", model_name="gemini-3.5-flash-lite"),
            structured_handler=lambda _inp, schema: {
                "raw": _ok_message("{}", model_name="gemini-3.5-flash-lite"),
                "parsed": schema(
                    segment="enterprise",
                    current_churn_pct=6.2,
                    previous_churn_pct=3.8,
                    key_findings=["Enterprise churn rose from 3.8% to 6.2% alongside 620 slow-performance complaints."],
                    evidence_ids=["EV-SYN-CHURN-ENT-001", "EV-SYN-FB-ENT-001"],
                    limitations=["Synthetic observational dataset; causality not established."],
                ),
                "parsing_error": None,
            },
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("mistral", "mistral-small-2603", mistral),
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
            ]
        )
        graph = build_fallback_poc_graph(adapter)

        final_state = asyncio.run(
            graph.ainvoke(
                {
                    "query": "Investigate enterprise churn and top complaint themes in TaskFlow.",
                    "segment": "enterprise",
                }
            )
        )

        assert len(final_state["tool_results"]) == 2
        assert final_state["synthesis"]["segment"] == "enterprise"
        assert final_state["synthesis"]["current_churn_pct"] == 6.2
        assert final_state["fallback_occurred"] is True
        assert final_state["providers_used"] == ["gemini", "mistral", "gemini"]
        # Ensure no adapter/client objects or secrets leaked into graph state
        assert all(
            not isinstance(v, (FallbackModelAdapter, FakeProviderModel))
            for v in final_state.values()
        )
        assert isinstance(
            InvestigationSynthesis.model_validate(final_state["synthesis"]),
            InvestigationSynthesis,
        )

    def test_langgraph_poc_module_has_zero_provider_sdk_imports(self) -> None:
        poc_path = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "orchestration"
            / "fallback_poc_graph.py"
        )
        tree = ast.parse(poc_path.read_text(encoding="utf-8"))
        forbidden_prefixes = (
            "langchain_mistralai",
            "langchain_google_genai",
            "langchain_openai",
            "openai",
            "google",
        )
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)

        violations = [
            mod for mod in imported if any(mod == p or mod.startswith(f"{p}.") for p in forbidden_prefixes)
        ]
        assert violations == [], f"Forbidden provider SDK imports in LangGraph POC: {violations}"


class TestNvidiaProviderAndCapabilities:
    def test_nvidia_config_defaults_and_fallback_order(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in (
            "MISTRAL_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
            "NVIDIA_API_KEY",
            "NVIDIA_MODEL_ID",
            "NVIDIA_BASE_URL",
            "MODEL_FALLBACK_ORDER",
        ):
            monkeypatch.delenv(var, raising=False)

        # Default MODEL_FALLBACK_ORDER must be gemini,nvidia,openrouter
        default_settings = load_fallback_settings(
            env_file=None,
            overrides={
                "GEMINI_API_KEY": "syn-gemini",
                "NVIDIA_API_KEY": "syn-nvidia",
                "OPENROUTER_API_KEY": "syn-openrouter",
            },
        )
        assert default_settings.parsed_fallback_order() == ["gemini", "nvidia", "openrouter"]
        assert default_settings.nvidia_model_id == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert default_settings.nvidia_base_url == "https://integrate.api.nvidia.com/v1"
        assert default_settings.is_provider_configured("nvidia") is True

        summary = default_settings.safe_summary()
        assert summary["fallback_order"] == ["gemini", "nvidia", "openrouter"]
        assert summary["configured_providers"] == ["gemini", "nvidia", "openrouter"]
        assert "syn-nvidia" not in str(summary)

        # Still overridable via environment/config
        custom_settings = load_fallback_settings(
            env_file=None,
            overrides={"MODEL_FALLBACK_ORDER": "openrouter,nvidia,gemini"},
        )
        assert custom_settings.parsed_fallback_order() == ["openrouter", "nvidia", "gemini"]

    def test_nvidia_rejects_unapproved_base_url(self) -> None:
        with pytest.raises(ModelAdapterError, match="NVIDIA_BASE_URL"):
            load_fallback_settings(
                env_file=None,
                overrides={"NVIDIA_BASE_URL": "http://example.com/v1"},
            )

    def test_nvidia_provider_factory_uses_chat_openai_with_expected_kwargs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.integrations.llm import providers as providers_mod

        captured: list[dict[str, Any]] = []

        def _fake_chat_openai(**kwargs: Any) -> str:
            captured.append(kwargs)
            return "nvidia-client"

        monkeypatch.setattr(providers_mod, "ChatOpenAI", _fake_chat_openai)

        settings_no_cap = load_fallback_settings(
            env_file=None,
            overrides={
                "NVIDIA_API_KEY": "syn-nvidia",
                "MODEL_MAX_TOKENS": "",
            },
        )
        providers_mod.build_provider_model("nvidia", settings_no_cap)
        assert captured[-1]["base_url"] == "https://integrate.api.nvidia.com/v1"
        assert captured[-1]["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert captured[-1]["max_retries"] == 0
        assert captured[-1]["use_responses_api"] is False
        assert captured[-1]["timeout"] == 30.0
        assert "max_tokens" not in captured[-1]

        settings_with_cap = load_fallback_settings(
            env_file=None,
            overrides={
                "NVIDIA_API_KEY": "syn-nvidia",
                "MODEL_MAX_TOKENS": 1024,
            },
        )
        providers_mod.build_provider_model("nvidia", settings_with_cap)
        assert captured[-1]["max_tokens"] == 1024

    def test_default_gemini_nvidia_openrouter_fallback_chain(self) -> None:
        gemini = FakeProviderModel(
            text_handler=lambda _: (_ for _ in ()).throw(_openai_429())
        )
        nvidia = FakeProviderModel(
            text_handler=lambda _: _ok_message(
                "Cut off...",
                model_name="nvidia/nemotron-3.5-super-vl-120b-a12b",
                finish_reason="length",
            )
        )
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message(
                "OpenRouter fallback 2 OK",
                model_name="nvidia/nemotron-3.5-super-vl:free",
            )
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", nvidia),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        result = asyncio.run(adapter.ainvoke_text("Synthetic churn check"))
        assert result.content == "OpenRouter fallback 2 OK"
        assert gemini.text_calls == 1
        assert nvidia.text_calls == 1
        assert openrouter.text_calls == 1
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "openrouter"
        assert adapter.last_metadata.actual_model == "nvidia/nemotron-3.5-super-vl:free"
        assert adapter.last_metadata.fallback_occurred is True
        assert adapter.last_metadata.attempt_index == 3

    def test_gemini_falls_back_to_nvidia_first(self) -> None:
        gemini = FakeProviderModel(
            text_handler=lambda _: (_ for _ in ()).throw(_openai_429())
        )
        nvidia = FakeProviderModel(
            text_handler=lambda _: _ok_message(
                "NVIDIA fallback 1 OK",
                model_name="nvidia/nemotron-3.5-super-vl-120b-a12b",
            )
        )
        openrouter = FakeProviderModel(
            text_handler=lambda _: _ok_message("Unused", model_name="nvidia/nemotron-3.5-super-vl:free")
        )

        adapter = FallbackModelAdapter(
            providers=[
                ProviderEntry("gemini", "gemini-3.5-flash-lite", gemini),
                ProviderEntry("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", nvidia),
                ProviderEntry("openrouter", "nvidia/nemotron-3.5-super-vl:free", openrouter),
            ]
        )

        result = asyncio.run(adapter.ainvoke_text("Synthetic churn check"))
        assert result.content == "NVIDIA fallback 1 OK"
        assert gemini.text_calls == 1
        assert nvidia.text_calls == 1
        assert openrouter.text_calls == 0
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "nvidia"
        assert adapter.last_metadata.fallback_occurred is True
        assert adapter.last_metadata.attempt_index == 2

    @pytest.mark.parametrize(
        ("provider_name", "model_id"),
        [
            ("gemini", "gemini-3.5-flash-lite"),
            ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
            ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
        ],
    )
    def test_per_provider_capabilities_inference_tools_and_structured(
        self, provider_name: str, model_id: str
    ) -> None:
        fake = FakeProviderModel(
            text_handler=lambda _: _ok_message(f"{provider_name} inference OK", model_name=model_id),
            tools_handler=lambda _: _ok_message(
                "",
                model_name=model_id,
                finish_reason="tool_calls",
                tool_calls=[
                    {
                        "name": "get_synthetic_monthly_churn",
                        "args": {"customer_segment": "enterprise"},
                        "id": "call_1",
                    }
                ],
            ),
            structured_handler=lambda _inp, schema: {
                "raw": _ok_message('{"topic":"churn","confidence":0.9}', model_name=model_id),
                "parsed": schema(topic="churn", confidence=0.9),
                "parsing_error": None,
            },
        )
        adapter = FallbackModelAdapter(
            providers=[ProviderEntry(provider_name, model_id, fake)]  # type: ignore[arg-type]
        )

        text_msg = asyncio.run(adapter.ainvoke_text("Check synthetic churn"))
        assert text_msg.content == f"{provider_name} inference OK"
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == provider_name
        assert adapter.last_metadata.mode == "text"

        tool_msg = asyncio.run(
            adapter.ainvoke_with_tools(
                "Call get_synthetic_monthly_churn for enterprise",
                tools=[get_synthetic_monthly_churn],
            )
        )
        assert len(tool_msg.tool_calls) == 1
        assert tool_msg.tool_calls[0]["name"] == "get_synthetic_monthly_churn"
        assert adapter.last_metadata.mode == "tools"

        structured = asyncio.run(
            adapter.ainvoke_structured("Return FakeStructuredResult", schema=FakeStructuredResult)
        )
        assert isinstance(structured, FakeStructuredResult)
        assert structured.topic == "churn"
        assert adapter.last_metadata.mode == "structured"

    def test_multi_turn_tool_calling_turn1_to_tool_message_to_turn2(self) -> None:
        observed_inputs: list[Any] = []

        def _tools_handler(input_data: Any) -> AIMessage:
            observed_inputs.append(input_data)
            has_tool_message = isinstance(input_data, list) and any(
                isinstance(m, ToolMessage) for m in input_data
            )
            if not has_tool_message:
                return _ok_message(
                    "",
                    model_name="gemini-3.5-flash-lite",
                    finish_reason="tool_calls",
                    tool_calls=[
                        {
                            "name": "get_synthetic_monthly_churn",
                            "args": {"customer_segment": "enterprise"},
                            "id": "call_ent_1",
                        }
                    ],
                )
            return _ok_message(
                "Synthetic enterprise monthly churn increased from 3.8% to 6.2% (EV-SYN-CHURN-ENT-001).",
                model_name="gemini-3.5-flash-lite",
                finish_reason="stop",
            )

        fake_gemini = FakeProviderModel(tools_handler=_tools_handler)
        adapter = FallbackModelAdapter(
            providers=[ProviderEntry("gemini", "gemini-3.5-flash-lite", fake_gemini)]
        )
        tools = [get_synthetic_monthly_churn]
        system_prompt = "Always call get_synthetic_monthly_churn before answering."
        user_prompt = "What is the synthetic monthly churn for enterprise?"

        # Turn 1: model requests tool call
        turn1_msg = asyncio.run(
            adapter.ainvoke_with_tools(user_prompt, tools=tools, system_prompt=system_prompt)
        )
        assert len(turn1_msg.tool_calls) == 1
        call = turn1_msg.tool_calls[0]
        assert call["name"] == "get_synthetic_monthly_churn"

        # Execute tool locally and build ToolMessage
        tool_result = get_synthetic_monthly_churn.invoke(call["args"])
        tool_msg = ToolMessage(
            content=json.dumps(tool_result),
            tool_call_id=call["id"],
            name=call["name"],
        )

        # Turn 2: pass full conversation history back through tool-bound runnable
        turn2_messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
            turn1_msg,
            tool_msg,
        ]
        turn2_msg = asyncio.run(adapter.ainvoke_with_tools(turn2_messages, tools=tools))

        assert len(turn2_msg.tool_calls) == 0
        assert "6.2" in str(turn2_msg.content)
        assert "3.8" in str(turn2_msg.content)
        assert len(observed_inputs) == 2
        assert any(isinstance(m, ToolMessage) for m in observed_inputs[1])
        assert adapter.last_metadata is not None
        assert adapter.last_metadata.provider == "gemini"
        assert adapter.last_metadata.mode == "tools"
        assert adapter.last_metadata.finish_reason == "stop"
