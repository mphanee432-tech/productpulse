-- V1 M01: User-Scoped Read-Only RLS Policies for Workspace Listing (GET /api/v1/workspaces)
-- Preserves ENABLE ROW LEVEL SECURITY and FORCE ROW LEVEL SECURITY on all tables.
-- Fail-closed when `app.current_user_id` is unset or empty (returns 0 rows).

DROP POLICY IF EXISTS workspace_memberships_user_self_read ON public.workspace_memberships;
CREATE POLICY workspace_memberships_user_self_read
    ON public.workspace_memberships
    AS PERMISSIVE
    FOR SELECT
    TO productpulse_rls_poc
    USING (
        user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        AND status = 'active'
    );

DROP POLICY IF EXISTS workspaces_member_read ON public.workspaces;
CREATE POLICY workspaces_member_read
    ON public.workspaces
    AS PERMISSIVE
    FOR SELECT
    TO productpulse_rls_poc
    USING (
        EXISTS (
            SELECT 1
            FROM public.workspace_memberships m
            WHERE m.workspace_id = public.workspaces.id
              AND m.user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
              AND m.status = 'active'
        )
    );
