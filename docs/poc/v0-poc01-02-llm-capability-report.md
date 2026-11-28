# V0 Technical Validation Report: POC-01 & POC-02 (LLM Integration, Fallbacks & Capabilities)

- **Work Package:** V0 — POC-01 (LangGraph + LLM Integration) & POC-02 (Structured Outputs & Tool Calling) / WP-06
- **Date:** 2026-11-28
- **Related ADR:** [ADR-001: V0 Multi-Provider LLM Gateway & Fallback Policy](../adr/001-llm-gateway-policy.md)
- **Data Provenance:** Synthetic *TaskFlow* SaaS test data only (no real customer data).

---

## 1. Scope Validated

Validated ProductPulse AI's reusable **Internal Model Adapter** (`apps/api/app/integrations/llm/fallback_adapter.py`) and minimal **LangGraph `StateGraph`** POC (`apps/api/app/orchestration/fallback_poc_graph.py`) across:
1. Three-provider sequential fallback (`MODEL_FALLBACK_ORDER=gemini,nvidia,openrouter`) via LangChain `.with_fallbacks()`.
2. Incomplete-response detection (`IncompleteModelResponseError` on empty non-tool output or truncated `finish_reason` in `{"length", "max_tokens"}`).
3. Text inference, single-turn tool calling, multi-turn tool calling (`AIMessage` -> `ToolMessage` -> final `AIMessage`), parallel tool calling, and Pydantic structured outputs.
4. Strict provider-SDK isolation inside `app/integrations/llm/` (zero provider imports in LangGraph nodes; zero secrets/clients in graph state).

---

## 2. Offline Unit & Fault-Injection Test Results

- **Suite:** `tests/test_fallback_model_adapter.py`, `tests/test_unit_gateway_switching.py`, `tests/test_live_fallback_llm.py` (with `RUN_LIVE_LLM_TESTS` unset)
- **Measured Result:** **`37 passed, 16 skipped (opt-in live_llm), 0 failed`**
  - `test_fallback_model_adapter.py`: **23 / 23 PASSED** (partial-key initialization, zero-provider failure, `openrouter/free` rejection, `.env` loading & OS precedence, omitting `max_tokens` when `None`, primary success, `429`/timeout fallback, `500` + truncated/empty fallback, all-providers-failed typed error, structured output fallback, parallel tool calling fallback, multi-turn `ToolMessage` loop, LangGraph `StateGraph` end-to-end execution, AST zero-provider-import check, NVIDIA config/factory/fallback tests).
  - `test_unit_gateway_switching.py`: **14 / 14 PASSED** (environment config guards, loopback enforcement, `429` retry/backoff, timeout, incomplete finish-reason rejection).
  - `test_live_fallback_llm.py`: **16 / 16 SKIPPED** cleanly when `RUN_LIVE_LLM_TESTS` is not `"1"`.

---

## 3. Live Capability Matrix Results (`RUN_LIVE_LLM_TESTS=1`)

Tested live against the three approved V0 providers:
- **Gemini:** `gemini-3.5-flash-lite` (Google Direct API via `ChatGoogleGenerativeAI`)
- **NVIDIA:** `nvidia/nemotron-3.5-super-vl-120b-a12b` (NVIDIA Direct API at `https://integrate.api.nvidia.com/v1` via `ChatOpenAI`)
- **OpenRouter:** `nvidia/nemotron-3.5-super-vl:free` (OpenRouter API at `https://openrouter.ai/api/v1` via `ChatOpenAI`)

| Capability | Gemini (`gemini-3.5-flash-lite`) | NVIDIA (`nemotron-3.5-super-vl-120b-a12b`) | OpenRouter (`nemotron-3.5-super-vl:free`) |
|---|---|---|---|
| **Text Inference** | **PASS** (`1607.29 ms`) | **PASS** (`1571.25 ms`) | **PASS** (`1385.90 ms`) |
| **Single-Turn Tool Calling** | **PASS** (`949.55 ms`) | **PASS** (`775.49 ms`) | **PASS** (`1024.85 ms`) |
| **Structured Output (Pydantic)** | **PASS** (`925.09 ms`) | **FAIL run 1** (`5225.93 ms`, valid schema, `segment='smb'` instead of `'enterprise'`) -> **PASS re-run** (`3525.08 ms`, `segment='enterprise'`) | **PASS** (`4203.68 ms`) |
| **Multi-Turn Tool Calling** | **PASS** (`785.86 ms`) | **PASS** (`1105.30 ms`) | **PASS** (`1179.56 ms`) |
| **Parallel Tool Calling** | **PASS** (`921.42 ms`) | **PASS** (`1039.14 ms`) | **PASS** (`1028.06 ms`) |

*Note: Multi-turn tool calling initially failed on `nvidia` and `openrouter` with `RuntimeError: Event loop is closed` on Turn 2 due to a Windows `ProactorEventLoop` double `asyncio.run()` test bug; after consolidating Turn 1 and Turn 2 into a single `asyncio.run(_run_turns())`, all three providers passed.*

---

## 4. Key Observations, Limitations & Risks

1. **Structured-Output Semantic Variance (NVIDIA):** On run 1, `nvidia/nemotron-3.5-super-vl-120b-a12b` returned schema-valid JSON (`LiveChurnSummary`) but misclassified `segment='smb'` instead of `'enterprise'`. After tightening prompt clarity and re-running, it passed (`3525.08 ms`, `segment='enterprise'`). Schema validity alone does not guarantee semantic accuracy — explicit prompt constraints and deterministic validation/critic checks remain essential (NFR-10).
2. **Higher Reasoning/Output Token Volume on Nemotron:** Both NVIDIA Direct and OpenRouter Nemotron structured-output calls exhibited noticeably higher latency (`3.5s–5.2s`) and reasoning/output token usage than Gemini (`~0.9s`). Leaving `MODEL_MAX_TOKENS` unset (`None`) prevents artificial truncation during reasoning, while production budgets must monitor output token volume closely (NFR-15).
3. **Windows `ProactorEventLoop` & `httpx` Connection Pooling:** Calling `asyncio.run(...)` multiple times on the same `FallbackModelAdapter` instance across separate event loops triggers `RuntimeError: Event loop is closed` in `ChatOpenAI`'s `httpx.AsyncClient` on Windows. Production FastAPI routes and async LangGraph runs naturally share a single event loop per lifecycle, and tests must keep multi-turn calls inside a single `asyncio.run(...)`.
4. **No Formal Benchmark Yet:** These live checks are V0 capability smoke tests (1–2 runs per cell), not a statistically significant evaluation against NFR-10 (`>= 99%` structured output compliance) or NFR-13 (`>= 90%` transient failure recovery). Formal benchmarking remains pending for V1/V2 evaluation suites.

---

## 5. Readiness & Next Step

**V0 POC-01 & POC-02 Status:** **Validated** (all five capabilities verified across all three active V0 providers, with strict adapter isolation and offline regression tests in place).

**Recommended Next Step:** Proceed to **V0 POC-04 & POC-05** (Supabase PostgreSQL schema, restricted execution roles, Row Level Security tenant isolation, and LangGraph PostgreSQL checkpointer compatibility).
