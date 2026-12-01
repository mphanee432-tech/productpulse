# ProductPulse AI — V3 FR-102 3-Way Architecture Comparison Report

- **Generated (UTC):** `2026-12-01T13:41:01.816864+00:00`
- **Run Mode:** `live_supabase`
- **Dataset:** `taskflow_v1` (`15` E2E cases: `10` simple, `5` complex)
- **Provider / Model:** `gemini` / `gemini-3.5-flash-lite`
- **Cost Telemetry Status:** `unavailable_free_tier`

## 3-Way Architecture Comparison (`single_agent` vs. `fixed_workflow` vs. `multi_agent`)

| Metric | `single_agent` | `fixed_workflow` | `multi_agent` |
|---|---:|---:|---:|
| Task Success Rate | 100.00% | 100.00% | 100.00% |
| Evidence Groundedness | 100.00% | 100.00% | 100.00% |
| Causal Guardrail Pass | 100.00% | 100.00% | 100.00% |
| P50 Latency (ms) | 10756.7 | 8083.66 | 7895.68 |
| P95 Latency (ms) | 42440.67 | 28104.43 | 12012.18 |
| Total LLM Calls | 16 | 15 | 30 |
| Total Retries | 1 | 0 | 0 |
| Frozen Nodes Reused | 0 | 0 | 0 |

## Routing Recommendation

Tiered routing recommended: use `single_agent` for simple lookups, `fixed_workflow` for predictable dual-source analytics+feedback briefs without Supervisor overhead, and `multi_agent` for open-ended, competitive, or critic-verified investigations.

## Limitations

- Evaluated on the synthetic TaskFlow v1 golden E2E set (10 simple + 5 complex/edge cases).
- All 3 modes executed against identical governed SQL & Hybrid RAG tools and RLS policies.
- Provider billing metadata unavailable on free-tier endpoints (`unavailable_free_tier`); LLM call counts and tokens serve as observable cost proxies.
