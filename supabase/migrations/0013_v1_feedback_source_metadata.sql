-- V1-S1B Extension: Structured Source Metadata (JSONB) on Feedback Tickets
-- Idempotent additive migration preserving existing ENABLE + FORCE ROW LEVEL SECURITY
-- on public.taskflow_support_tickets (defined in 0002_v0_taskflow_analytics_rag.sql).

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb;
