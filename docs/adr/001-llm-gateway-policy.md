# ADR-001: V0 Multi-Provider LLM Gateway & Fallback Policy

- **Decision ID:** ADR-001
- **Title:** V0 Multi-Provider LLM Gateway & Fallback Policy (`gemini,nvidia,openrouter`)
- **Date:** 2026-11-28
- **Status:** Approved — V0 Experimental Policy

---

## 1. Context

ProductPulse AI's approved baseline architecture (PRD `PP-PRD-001`, Detailed System Design Part 14, and `AGENTS.md §4 / §16`) designates **OpenRouter** behind a thin **Internal Model Adapter** as the production inference gateway, paired with **LangGraph `StateGraph`** orchestration.

During **V0 Technical Validation (POC-01 & POC-02 / WP-06)**, relying solely on a single free-tier gateway introduced rate-limit (`HTTP 429`), quota, and model-routing availability bottlenecks when validating core agentic capabilities (text inference, single-turn/multi-turn/parallel tool calling, and Pydantic structured outputs) using synthetic *TaskFlow* data.

To validate LangGraph orchestration, tool calling, structured outputs, and transient failure recovery without incurring paid inference costs or leaking provider-specific SDK dependencies into agent nodes, the Product Owner reviewed three options for V0 gateway configuration.

---

## 2. Business & Technical Requirements

- **NFR-10 (Structured Output Compliance):** Target `>= 99%` schema-valid structured outputs.
- **NFR-13 (Transient Failure Recovery):** Target `>= 90%` recovery from transient provider errors (`429`, timeouts, `5xx`, incomplete/truncated generations).
- **NFR-15 (Cost Control):** Keep V0 technical validation at `$0` using eligible free/trial tiers; maintain complex investigation cost target `< $0.05` in production.
- **NFR-18 (Modularity):** Independently testable model adapter and tool contracts.
- **NFR-19 (Model-Provider Abstraction):** Strictly isolate all provider SDK code inside the Internal Model Adapter so LangGraph nodes and domain services remain provider-agnostic.
- **NFR-23 (Sensitive Data Protection):** Never transmit confidential customer data to free/trial endpoints; never log API keys or store credentials/clients inside LangGraph state.

---

## 3. Alternatives Considered

### Option A: OpenRouter Only (Free Models)
- **Approach:** Use OpenRouter exclusively in V0 and production with `:free` models locally.
- **Advantages:** Strict single-gateway parity between local dev and production; zero additional provider keys.
- **Disadvantages:** Frequent free-tier rate limits (`429`) and upstream routing instability block rapid V0 iteration and multi-turn/parallel tool-calling validation.

### Option B: Replace OpenRouter with NVIDIA Direct API
- **Approach:** Drop OpenRouter and standardize on NVIDIA NIM Direct API (`https://integrate.api.nvidia.com/v1`).
- **Advantages:** Fast OpenAI-compatible inference on Nemotron models.
- **Disadvantages:** Reopens the approved technology stack (`AGENTS.md §4`), creates single-vendor lock-in, and loses OpenRouter's multi-model catalog and production routing controls.

### Option C: Keep OpenRouter Baseline + Add Gemini & NVIDIA Direct in `FallbackModelAdapter` (Selected for V0)
- **Approach:** Preserve OpenRouter + Internal Model Adapter as the approved production baseline, and encapsulate a configurable V0 sequential fallback chain (`gemini -> nvidia -> openrouter`) inside `FallbackModelAdapter` using LangChain `.with_fallbacks()`. Reuse `ChatOpenAI` (`use_responses_api=False`, `max_retries=0`) for both OpenRouter and NVIDIA Direct API without installing `langchain-nvidia-ai-endpoints`.
- **Advantages:** Preserves NFR-19 abstraction, validates real multi-provider failover (NFR-13) and incomplete-response protection (System Design Part 14.2), avoids extra SDK bloat, and keeps V0 inference at `$0`.
- **Disadvantages:** Slightly more configuration surface area (`GEMINI_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`) and minor cross-provider behavioral differences (e.g., reasoning token volume on Nemotron vs. Gemini).

---

## 4. Comparative Trade-offs

| Criterion | Option A (OpenRouter Only) | Option B (Replace with NVIDIA) | Option C (Multi-Provider Fallback in Adapter) |
|---|---|---|---|
| **V0 Reliability & Speed** | Medium (free-tier throttling) | High (single provider) | **High (3-provider failover)** |
| **Stack Alignment (`AGENTS.md`)** | Full | Violates baseline | **Preserves OpenRouter prod baseline** |
| **Dependency Footprint** | Lowest | Low | **Low (reuses `ChatOpenAI` for NVIDIA)** |
| **NFR-13 Failover Validation** | Limited | None | **Full (429 / 5xx / timeout / truncation)** |
| **V0 Inference Cost** | `$0` | `$0` (trial credits) | **`$0` (free/trial tiers)** |

---

## 5. Approved V0 Decision

The Product Owner approved **Option C** as an **experimental V0 policy**:

1. **Default V0 Fallback Order:** `MODEL_FALLBACK_ORDER=gemini,nvidia,openrouter` (overridable via environment variables; optional `mistral` support retained in `FallbackModelSettings`).
   - **Primary:** Google Gemini Direct API (`gemini-3.5-flash-lite`) via `ChatGoogleGenerativeAI`.
   - **Fallback 1:** NVIDIA Direct API (`nvidia/nemotron-3.5-super-vl-120b-a12b` at `https://integrate.api.nvidia.com/v1`) via `ChatOpenAI(use_responses_api=False, max_retries=0)` — **do not install `langchain-nvidia-ai-endpoints`**.
   - **Fallback 2:** OpenRouter (`nvidia/nemotron-3.5-super-vl:free` ONLY; `openrouter/free` is explicitly prohibited) via `ChatOpenAI(use_responses_api=False, max_retries=0)`.
2. **Strict Adapter Boundary:** All provider construction resides exclusively in `apps/api/app/integrations/llm/providers.py` and `fallback_config.py`. LangGraph nodes (`app/orchestration/`) must have zero provider SDK imports and store zero credentials or client objects in graph state.
3. **Fail-Fast & Incomplete-Response Protection:** Individual provider SDKs use `max_retries=0` and `MODEL_TIMEOUT_SECONDS=30`. Per-provider `.bind_tools()` and `.with_structured_output(..., include_raw=True)` are applied *before* chaining `.with_fallbacks()`. Empty non-tool outputs or truncated finish reasons (`length`, `max_tokens`) raise `IncompleteModelResponseError` to trigger automatic fallback.

---

## 6. Data Privacy & Cost Guardrails

- **Synthetic Data Only:** Only synthetic *TaskFlow* test data may be sent to free/trial endpoints during V0 (`NFR-23`). No real or confidential customer data is permitted.
- **No Paid Fallbacks:** `openrouter/free` and paid OpenRouter models are rejected by `FallbackModelSettings` in V0. No automatic paid fallback or credit recharge is enabled.
- **Production Baseline Unchanged:** **OpenRouter + Internal Model Adapter** remains the approved production inference gateway (`AGENTS.md §4 & §16`). This ADR authorizes direct Gemini and NVIDIA endpoints strictly for V0 technical validation unless separately approved for production.

---

## 7. Reconsideration Triggers

Revisit and supersede this ADR before:
1. **V1 / V2 Production Cutover:** Confirm production gateway policy (OpenRouter-only vs. approved multi-provider routing) and update `AGENTS.md §4 & §16` if production direct-provider routing is ever requested.
2. **Formal Model Benchmarking (TD-01 / TD-02):** Pin fixed model IDs and evaluate accuracy, groundedness, latency, and unit economics (`< $0.05` / complex investigation) on the curated golden dataset.
3. **Provider Quota or Terms Changes:** Re-evaluate if free/trial tiers change rate limits, data-retention terms, or model availability.
