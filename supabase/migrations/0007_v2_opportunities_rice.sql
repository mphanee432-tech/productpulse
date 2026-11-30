-- V2-S1 (M07 Opportunity Discovery + M08 Deterministic RICE Prioritization)
-- Idempotent migration enforcing ENABLE + FORCE ROW LEVEL SECURITY on all new tables.

-- 1. Product Opportunities
CREATE TABLE IF NOT EXISTS public.opportunities (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    investigation_id UUID NULL,
    title TEXT NOT NULL,
    problem_statement TEXT NOT NULL,
    affected_segments JSONB NOT NULL DEFAULT '[]'::jsonb,
    supporting_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    contradictory_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    observed_facts JSONB NOT NULL DEFAULT '[]'::jsonb,
    assumptions_and_hypotheses JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence_rationale TEXT NOT NULL,
    limitations JSONB NOT NULL DEFAULT '[]'::jsonb,
    provenance TEXT NOT NULL DEFAULT 'synthetic',
    status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'approved', 'rejected', 'deferred')),
    created_by UUID NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_opportunities_ws_status_created
    ON public.opportunities (workspace_id, status, created_at DESC);

-- 2. Deterministic RICE Score Revisions (retains full assumption history)
CREATE TABLE IF NOT EXISTS public.opportunity_rice_scores (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    opportunity_id UUID NOT NULL REFERENCES public.opportunities(id) ON DELETE CASCADE,
    reach NUMERIC NULL,
    reach_unit TEXT NOT NULL DEFAULT 'accounts',
    reach_period TEXT NOT NULL DEFAULT 'quarter',
    impact NUMERIC NULL,
    confidence NUMERIC NULL,
    effort NUMERIC NULL,
    rice_score NUMERIC NULL,
    estimation_status TEXT NOT NULL CHECK (estimation_status IN ('scored', 'needs_estimate')),
    assumptions TEXT NOT NULL DEFAULT '',
    scored_by UUID NULL,
    source TEXT NOT NULL DEFAULT 'pm_manual' CHECK (source IN ('agent_suggested', 'pm_manual')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_opportunity_rice_scores_ws_opp_created
    ON public.opportunity_rice_scores (workspace_id, opportunity_id, created_at DESC);

-- 3. PM Decision Audit Log (North Star Metric: evidence-backed PM decisions)
CREATE TABLE IF NOT EXISTS public.opportunity_decisions (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    opportunity_id UUID NOT NULL REFERENCES public.opportunities(id) ON DELETE CASCADE,
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected', 'deferred')),
    rationale TEXT NOT NULL DEFAULT '',
    actor_user_id UUID NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_opportunity_decisions_ws_opp_decided
    ON public.opportunity_decisions (workspace_id, opportunity_id, decided_at DESC);

-- 4. Grant table privileges to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.opportunities TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.opportunity_rice_scores TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.opportunity_decisions TO productpulse_rls_poc;

-- 5. Enable AND Force Row Level Security on all 3 tenant tables
ALTER TABLE public.opportunities ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.opportunities FORCE ROW LEVEL SECURITY;

ALTER TABLE public.opportunity_rice_scores ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.opportunity_rice_scores FORCE ROW LEVEL SECURITY;

ALTER TABLE public.opportunity_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.opportunity_decisions FORCE ROW LEVEL SECURITY;

-- 6. Strict fail-closed tenant isolation policies
DROP POLICY IF EXISTS opportunities_tenant_isolation ON public.opportunities;
CREATE POLICY opportunities_tenant_isolation
    ON public.opportunities
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS opportunity_rice_scores_tenant_isolation ON public.opportunity_rice_scores;
CREATE POLICY opportunity_rice_scores_tenant_isolation
    ON public.opportunity_rice_scores
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS opportunity_decisions_tenant_isolation ON public.opportunity_decisions;
CREATE POLICY opportunity_decisions_tenant_isolation
    ON public.opportunity_decisions
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
