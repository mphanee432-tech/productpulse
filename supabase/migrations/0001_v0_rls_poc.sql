-- V0 POC-05: Restricted Non-Owner Role & Row Level Security (RLS) Tenant Isolation
-- Idempotent migration for isolated technical validation (FR-004, POC-05).

CREATE TABLE IF NOT EXISTS public.poc_tenant_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL,
    label TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_poc_tenant_records_workspace_id
    ON public.poc_tenant_records (workspace_id);

-- Create restricted non-superuser, NOBYPASSRLS role idempotently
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

    -- Allow the current backend connection role to SET LOCAL ROLE productpulse_rls_poc
    EXECUTE format('GRANT productpulse_rls_poc TO %I', current_user);
END
$$;

GRANT USAGE ON SCHEMA public TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.poc_tenant_records TO productpulse_rls_poc;

-- Enforce RLS even for table owners
ALTER TABLE public.poc_tenant_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.poc_tenant_records FORCE ROW LEVEL SECURITY;

-- Fail-closed tenant isolation policy (returns 0 rows / blocks writes when unset or empty)
DROP POLICY IF EXISTS poc_tenant_isolation_policy ON public.poc_tenant_records;

CREATE POLICY poc_tenant_isolation_policy
    ON public.poc_tenant_records
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
