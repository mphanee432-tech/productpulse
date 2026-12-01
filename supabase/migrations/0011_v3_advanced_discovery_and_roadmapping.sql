-- V3-S4 (FR-066, FR-067, FR-073, FR-074): Advanced Discovery & Multi-Framework Roadmapping
-- Idempotently extends `public.opportunities` (already protected by ENABLE + FORCE ROW LEVEL SECURITY
-- under `0007_v2_opportunities_rice.sql`) with ICE/Weighted prioritization fields, quarterly roadmap
-- fields (`target_quarter`, `strategic_theme`), and Opportunity Solution Tree / solution hypotheses JSONB.

ALTER TABLE public.opportunities
    ADD COLUMN IF NOT EXISTS active_scoring_framework TEXT NOT NULL DEFAULT 'rice'
        CHECK (active_scoring_framework IN ('rice', 'ice', 'weighted')),
    ADD COLUMN IF NOT EXISTS ice_inputs JSONB NULL,
    ADD COLUMN IF NOT EXISTS ice_score NUMERIC(10, 4) NULL,
    ADD COLUMN IF NOT EXISTS weighted_inputs JSONB NULL,
    ADD COLUMN IF NOT EXISTS weighted_score NUMERIC(10, 4) NULL,
    ADD COLUMN IF NOT EXISTS target_quarter TEXT NULL
        CHECK (target_quarter IS NULL OR target_quarter IN ('Q1', 'Q2', 'Q3', 'Q4')),
    ADD COLUMN IF NOT EXISTS strategic_theme TEXT NULL,
    ADD COLUMN IF NOT EXISTS solution_hypotheses JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS ost_tree JSONB NULL;

CREATE INDEX IF NOT EXISTS idx_opportunities_workspace_quarter
    ON public.opportunities (workspace_id, target_quarter);
