-- V0 POC-05: Workspaces & Workspace Memberships (RBAC + FORCE ROW LEVEL SECURITY)
-- Idempotent migration aligned with FR-001, FR-004, FR-005, and NFR-11.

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

-- 1. Workspaces
CREATE TABLE IF NOT EXISTS public.workspaces (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    workspace_type TEXT NOT NULL DEFAULT 'synthetic',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Workspace Memberships (RBAC: admin, pm, analyst, viewer)
CREATE TABLE IF NOT EXISTS public.workspace_memberships (
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    user_id UUID NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'pm', 'analyst', 'viewer')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_workspace_memberships_user_id
    ON public.workspace_memberships (user_id);

-- Grant table privileges to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.workspaces TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.workspace_memberships TO productpulse_rls_poc;

-- Enable AND Force Row Level Security on both tables
ALTER TABLE public.workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.workspaces FORCE ROW LEVEL SECURITY;

ALTER TABLE public.workspace_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.workspace_memberships FORCE ROW LEVEL SECURITY;

-- Fail-closed tenant isolation policies (returns 0 rows / blocks writes when unset or empty)
DROP POLICY IF EXISTS workspaces_tenant_isolation ON public.workspaces;
CREATE POLICY workspaces_tenant_isolation
    ON public.workspaces
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS workspace_memberships_tenant_isolation ON public.workspace_memberships;
CREATE POLICY workspace_memberships_tenant_isolation
    ON public.workspace_memberships
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
