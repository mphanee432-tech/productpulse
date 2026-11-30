-- V1-S1B (M02): Data Sources, Ingestion Jobs & Feedback Provenance/Deduplication
-- Idempotent migration enforcing ENABLE + FORCE ROW LEVEL SECURITY on all new tables.

-- 1. Data Sources (workspace-scoped CSV uploads, GitHub issue connectors, synthetic seed)
CREATE TABLE IF NOT EXISTS public.data_sources (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL CHECK (source_type IN ('csv_upload', 'github_issues', 'synthetic_seed')),
    name TEXT NOT NULL,
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    provenance TEXT NOT NULL CHECK (provenance IN ('synthetic', 'real_world', 'customer_uploaded')),
    status TEXT NOT NULL DEFAULT 'active',
    created_by UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_synced_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_data_sources_ws_created
    ON public.data_sources (workspace_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_data_sources_ws_type_name
    ON public.data_sources (workspace_id, source_type, name);

-- 2. Ingestion Jobs (tracks bounded runs, counts, and row-level errors)
CREATE TABLE IF NOT EXISTS public.ingestion_jobs (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    source_id UUID NOT NULL REFERENCES public.data_sources(id) ON DELETE CASCADE,
    triggered_by UUID NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'PARTIAL', 'FAILED')),
    total_records INTEGER NOT NULL DEFAULT 0,
    imported_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_ws_started
    ON public.ingestion_jobs (workspace_id, started_at DESC);

CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_ws_source
    ON public.ingestion_jobs (workspace_id, source_id, started_at DESC);

-- 3. Extend Hybrid RAG feedback table (`taskflow_support_tickets`) idempotently for M02 ingestion
ALTER TABLE public.taskflow_support_tickets
    ALTER COLUMN customer_id DROP NOT NULL;

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS source_id UUID NULL REFERENCES public.data_sources(id) ON DELETE CASCADE;

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS external_id TEXT NULL;

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS source_url TEXT NULL;

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS provenance TEXT NOT NULL DEFAULT 'synthetic';

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS customer_segment TEXT NULL;

ALTER TABLE public.taskflow_support_tickets
    ADD COLUMN IF NOT EXISTS sentiment TEXT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_taskflow_support_tickets_provenance'
    ) THEN
        ALTER TABLE public.taskflow_support_tickets
            ADD CONSTRAINT chk_taskflow_support_tickets_provenance
            CHECK (provenance IN ('synthetic', 'real_world', 'customer_uploaded'));
    END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_taskflow_support_tickets_ws_source_ext
    ON public.taskflow_support_tickets (workspace_id, source_id, external_id)
    WHERE external_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_taskflow_support_tickets_ws_source
    ON public.taskflow_support_tickets (workspace_id, source_id);

-- 4. Grant table privileges to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.data_sources TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.ingestion_jobs TO productpulse_rls_poc;

-- 5. Enable AND Force Row Level Security on all new tenant tables
ALTER TABLE public.data_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.data_sources FORCE ROW LEVEL SECURITY;

ALTER TABLE public.ingestion_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ingestion_jobs FORCE ROW LEVEL SECURITY;

-- 6. Strict fail-closed tenant isolation policies
DROP POLICY IF EXISTS data_sources_tenant_isolation ON public.data_sources;
CREATE POLICY data_sources_tenant_isolation
    ON public.data_sources
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS ingestion_jobs_tenant_isolation ON public.ingestion_jobs;
CREATE POLICY ingestion_jobs_tenant_isolation
    ON public.ingestion_jobs
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
