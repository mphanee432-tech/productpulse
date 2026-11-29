-- V0 POC-10: Persisted Investigation Runs & Ordered SSE Event Replay (FORCE ROW LEVEL SECURITY)
-- Idempotent migration aligned with FR-055, NFR-03, NFR-20, and System Design Part 10.3 / 10.7.

-- Ensure restricted non-superuser, NOBYPASSRLS role exists idempotently
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'productpulse_rls_poc'
    ) THEN
        CREATE ROLE productpulse_rls_poc
            NOLOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS;
    END IF;

    EXECUTE format('GRANT productpulse_rls_poc TO %I', current_user);
END
$$;

GRANT USAGE ON SCHEMA public TO productpulse_rls_poc;

-- 1. Persisted Investigation Runs
CREATE TABLE IF NOT EXISTS public.investigation_runs (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    created_by UUID NOT NULL,
    query TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    result_payload JSONB NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_investigation_runs_ws_created
    ON public.investigation_runs (workspace_id, created_at DESC);

-- 2. Ordered SSE Run Events (supports after_sequence replay after disconnect)
CREATE TABLE IF NOT EXISTS public.run_events (
    id BIGSERIAL PRIMARY KEY,
    investigation_id UUID NOT NULL REFERENCES public.investigation_runs(id) ON DELETE CASCADE,
    workspace_id UUID NOT NULL,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    event_payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (investigation_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_run_events_ws_investigation_seq
    ON public.run_events (workspace_id, investigation_id, sequence ASC);

-- Grant table & sequence privileges to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.investigation_runs TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.run_events TO productpulse_rls_poc;
GRANT USAGE, SELECT ON SEQUENCE public.run_events_id_seq TO productpulse_rls_poc;

-- Enable AND Force Row Level Security on both tables
ALTER TABLE public.investigation_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.investigation_runs FORCE ROW LEVEL SECURITY;

ALTER TABLE public.run_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.run_events FORCE ROW LEVEL SECURITY;

-- Fail-closed tenant isolation policies
DROP POLICY IF EXISTS investigation_runs_tenant_isolation ON public.investigation_runs;
CREATE POLICY investigation_runs_tenant_isolation
    ON public.investigation_runs
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS run_events_tenant_isolation ON public.run_events;
CREATE POLICY run_events_tenant_isolation
    ON public.run_events
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
