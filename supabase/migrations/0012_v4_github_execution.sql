-- V4-S1 (FR-082): Approved Tier-3 GitHub Issue Creation
-- Idempotently extends `public.action_approvals` (already under ENABLE + FORCE ROW LEVEL SECURITY
-- from `0010_v3_approvals_and_budgets.sql`) with:
--   1. `create_github_issue` in `action_type` CHECK constraint
--   2. `executing`, `execution_failed`, `needs_reconciliation` in `status` CHECK constraint
--   3. Nullable external execution outcome columns (`external_resource_id`, `external_resource_url`, `execution_error`)

ALTER TABLE public.action_approvals
    DROP CONSTRAINT IF EXISTS action_approvals_action_type_check;

ALTER TABLE public.action_approvals
    ADD CONSTRAINT action_approvals_action_type_check CHECK (
        action_type IN (
            'create_github_issue_draft',
            'create_jira_ticket_draft',
            'approve_roadmap_change',
            'create_github_issue'
        )
    );

ALTER TABLE public.action_approvals
    DROP CONSTRAINT IF EXISTS action_approvals_status_check;

ALTER TABLE public.action_approvals
    ADD CONSTRAINT action_approvals_status_check CHECK (
        status IN (
            'pending',
            'approved',
            'rejected',
            'executing',
            'executed',
            'execution_failed',
            'needs_reconciliation',
            'expired',
            'superseded'
        )
    );

ALTER TABLE public.action_approvals
    ADD COLUMN IF NOT EXISTS external_resource_id TEXT NULL,
    ADD COLUMN IF NOT EXISTS external_resource_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS execution_error TEXT NULL;

-- Re-assert mandatory tenant isolation & RLS grants
ALTER TABLE public.action_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.action_approvals FORCE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.action_approvals TO productpulse_rls_poc;
