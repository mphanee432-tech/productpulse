-- V2-S2 (POC-08 Competitive Research + M05 Market Intelligence Agent)
-- Idempotent migration enforcing ENABLE + FORCE ROW LEVEL SECURITY on all 3 tables.

-- 1. Competitor Profiles (approved public targets per workspace)
CREATE TABLE IF NOT EXISTS public.competitor_profiles (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    website_url TEXT NOT NULL,
    pricing_url TEXT NULL,
    docs_url TEXT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_by UUID NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_competitor_profiles_ws_created
    ON public.competitor_profiles (workspace_id, created_at DESC);

-- 2. Dated Public Research Snapshots
CREATE TABLE IF NOT EXISTS public.competitor_snapshots (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    competitor_id UUID NOT NULL REFERENCES public.competitor_profiles(id) ON DELETE CASCADE,
    source_url TEXT NOT NULL,
    provider TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    extracted_text TEXT NOT NULL,
    http_status INT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_competitor_snapshots_ws_comp_fetched
    ON public.competitor_snapshots (workspace_id, competitor_id, fetched_at DESC);

-- 3. Structured Competitor Analyses (Feature Matrix + Competitive Gaps)
CREATE TABLE IF NOT EXISTS public.competitor_analyses (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    competitor_id UUID NOT NULL REFERENCES public.competitor_profiles(id) ON DELETE CASCADE,
    pricing_summary TEXT NOT NULL,
    feature_matrix JSONB NOT NULL DEFAULT '[]'::jsonb,
    competitive_gaps JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    limitations JSONB NOT NULL DEFAULT '[]'::jsonb,
    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_competitor_analyses_ws_comp_analyzed
    ON public.competitor_analyses (workspace_id, competitor_id, analyzed_at DESC);

-- 4. Grant least-privilege table access to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.competitor_profiles TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.competitor_snapshots TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.competitor_analyses TO productpulse_rls_poc;

-- 5. Enable AND Force Row Level Security on all 3 tenant tables
ALTER TABLE public.competitor_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.competitor_profiles FORCE ROW LEVEL SECURITY;

ALTER TABLE public.competitor_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.competitor_snapshots FORCE ROW LEVEL SECURITY;

ALTER TABLE public.competitor_analyses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.competitor_analyses FORCE ROW LEVEL SECURITY;

-- 6. Strict fail-closed tenant isolation policies
DROP POLICY IF EXISTS competitor_profiles_tenant_isolation ON public.competitor_profiles;
CREATE POLICY competitor_profiles_tenant_isolation
    ON public.competitor_profiles
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS competitor_snapshots_tenant_isolation ON public.competitor_snapshots;
CREATE POLICY competitor_snapshots_tenant_isolation
    ON public.competitor_snapshots
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS competitor_analyses_tenant_isolation ON public.competitor_analyses;
CREATE POLICY competitor_analyses_tenant_isolation
    ON public.competitor_analyses
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
