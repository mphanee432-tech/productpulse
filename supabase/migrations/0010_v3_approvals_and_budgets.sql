-- V3-S2 (POC-12 Human-in-the-Loop Approvals + FR-007 Workspace AI Budgets & Usage Ledger)
-- Idempotent migration enforcing ENABLE + FORCE ROW LEVEL SECURITY on all 3 tables.

-- 1. Action Approvals (HITL Pause/Resume Audit & Idempotency)
CREATE TABLE IF NOT EXISTS public.action_approvals (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    investigation_id UUID NULL,
    thread_id TEXT NOT NULL,
    action_type TEXT NOT NULL CHECK (
        action_type IN (
            'create_github_issue_draft',
            'create_jira_ticket_draft',
            'approve_roadmap_change'
        )
    ),
    action_version INTEGER NOT NULL DEFAULT 1 CHECK (action_version >= 1),
    title TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'approved', 'rejected', 'executed', 'expired', 'superseded')
    ),
    idempotency_key TEXT NOT NULL UNIQUE,
    requested_by UUID NULL,
    decided_by UUID NULL,
    decision_rationale TEXT NULL,
    execution_result_json JSONB NULL,
    decided_at TIMESTAMPTZ NULL,
    executed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_action_approvals_ws_status_created
    ON public.action_approvals (workspace_id, status, created_at DESC);

-- 2. Workspace AI Budgets (FR-007)
CREATE TABLE IF NOT EXISTS public.workspace_budgets (
    workspace_id UUID PRIMARY KEY REFERENCES public.workspaces(id) ON DELETE CASCADE,
    monthly_run_limit INTEGER NOT NULL DEFAULT 200 CHECK (monthly_run_limit >= 1),
    monthly_token_limit BIGINT NOT NULL DEFAULT 1000000 CHECK (monthly_token_limit >= 1000),
    monthly_cost_limit_usd NUMERIC(10, 4) NOT NULL DEFAULT 5.0000 CHECK (monthly_cost_limit_usd >= 0),
    per_run_token_limit INTEGER NOT NULL DEFAULT 50000 CHECK (per_run_token_limit >= 1000),
    per_run_llm_call_limit INTEGER NOT NULL DEFAULT 16 CHECK (per_run_llm_call_limit >= 1),
    updated_by UUID NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. Atomic Usage Reservation & Settlement Ledger (FR-007)
CREATE TABLE IF NOT EXISTS public.usage_ledger (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES public.workspaces(id) ON DELETE CASCADE,
    investigation_id UUID NULL,
    status TEXT NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'settled', 'released')),
    runs_reserved INTEGER NOT NULL DEFAULT 1,
    tokens_reserved INTEGER NOT NULL DEFAULT 0,
    tokens_actual INTEGER NULL,
    cost_usd_reserved NUMERIC(10, 6) NOT NULL DEFAULT 0,
    cost_usd_actual NUMERIC(10, 6) NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_ledger_ws_created
    ON public.usage_ledger (workspace_id, created_at DESC);

-- 4. Least-privilege table access for restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.action_approvals TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.workspace_budgets TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.usage_ledger TO productpulse_rls_poc;

-- 5. Enable AND Force Row Level Security on all 3 tenant tables
ALTER TABLE public.action_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.action_approvals FORCE ROW LEVEL SECURITY;

ALTER TABLE public.workspace_budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.workspace_budgets FORCE ROW LEVEL SECURITY;

ALTER TABLE public.usage_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.usage_ledger FORCE ROW LEVEL SECURITY;

-- 6. Strict fail-closed tenant isolation policies
DROP POLICY IF EXISTS action_approvals_tenant_isolation ON public.action_approvals;
CREATE POLICY action_approvals_tenant_isolation
    ON public.action_approvals
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS workspace_budgets_tenant_isolation ON public.workspace_budgets;
CREATE POLICY workspace_budgets_tenant_isolation
    ON public.workspace_budgets
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS usage_ledger_tenant_isolation ON public.usage_ledger;
CREATE POLICY usage_ledger_tenant_isolation
    ON public.usage_ledger
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
