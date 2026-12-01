# ProductPulse AI — V2 FR-101 Architecture Comparison Report

- **Generated (UTC):** `2026-12-01T04:46:09.233597+00:00`
- **Run Mode:** `live_supabase`
- **Dataset:** `taskflow_v1` (`15` E2E cases: `10` simple, `5` complex)
- **Provider / Model:** `gemini` / `gemini-3.5-flash-lite`
- **Cost Telemetry Status:** `unavailable_free_tier`

## Head-to-Head Metrics (`single_agent` vs. `multi_agent`)

| Metric | `single_agent` | `multi_agent` | Delta (`multi - single`) |
|---|---:|---:|---:|
| Task Success Rate | 100.00% | 100.00% | +0.00 pp |
| Evidence Groundedness | 100.00% | 100.00% | +0.00 pp |
| Causal Guardrail Pass | 100.00% | 100.00% | +0.00 pp |
| P50 Latency (ms) | 9027.31 | 6214.04 | -2813.27 |
| P95 Latency (ms) | 10132.54 | 7902.72 | -2229.82 |
| Total LLM Calls | 15 | 30 | ratio 2.0x |
| Total Retries | 0 | 0 | +0 |
| Repeated-Failure Escalations | 0 | 0 | +0 |
| Frozen Nodes Reused | 0 | 0 | +0 |

## Routing Recommendation

Hybrid routing recommended: keep `single_agent` as the low-overhead default for simple lookups and reserve `multi_agent` for complex or competitive investigations requiring parallel specialist synthesis and frozen-node reuse.

## Limitations

- Evaluated on the synthetic TaskFlow v1 golden E2E set (10 simple + 5 complex/edge cases).
- Both architectures executed with identical governed SQL & Hybrid RAG tools and RLS permissions.
- Provider billing metadata unavailable on free-tier endpoints (`unavailable_free_tier`); LLM call count and token volume serve as observable cost proxies.
