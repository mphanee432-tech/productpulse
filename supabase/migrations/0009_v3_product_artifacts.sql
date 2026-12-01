-- V3-S1 (Agent #6 Critic + Agent #7 Product Artifact Agent / Module M09)
-- Idempotent migration enforcing ENABLE + FORCE ROW LEVEL SECURITY on public.product_artifacts.

CREATE TABLE IF NOT EXISTS public.product_artifacts (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    opportunity_id UUID NOT NULL REFERENCES public.opportunities(id) ON DELETE CASCADE,
    artifact_type TEXT NOT NULL CHECK (
        artifact_type IN ('prd', 'user_stories', 'experiment_plan', 'backlog_items')
    ),
    version INTEGER NOT NULL CHECK (version >= 1),
    title TEXT NOT NULL,
    content_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_markdown TEXT NOT NULL,
    evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    assumptions JSONB NOT NULL DEFAULT '[]'::jsonb,
    critic_review JSONB NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'archived')),
    created_by UUID NULL,
    approved_by UUID NULL,
    approved_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_product_artifacts_ws_opp_type_ver
        UNIQUE (workspace_id, opportunity_id, artifact_type, version)
);

CREATE INDEX IF NOT EXISTS idx_product_artifacts_ws_created
    ON public.product_artifacts (workspace_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_product_artifacts_ws_opp_type
    ON public.product_artifacts (workspace_id, opportunity_id, artifact_type, version DESC);

-- Least-privilege table access for restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.product_artifacts TO productpulse_rls_poc;

-- Enable AND Force Row Level Security
ALTER TABLE public.product_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.product_artifacts FORCE ROW LEVEL SECURITY;

-- Strict fail-closed tenant isolation policy
DROP POLICY IF EXISTS product_artifacts_tenant_isolation ON public.product_artifacts;
CREATE POLICY product_artifacts_tenant_isolation
    ON public.product_artifacts
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
