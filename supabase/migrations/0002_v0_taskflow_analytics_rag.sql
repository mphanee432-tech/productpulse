-- V0 POC-06 & POC-07: TaskFlow Synthetic Dataset, Governed Analytics & Hybrid RAG Schema
-- Idempotent migration with pgvector(1536), PostgreSQL FTS GIN, HNSW, and FORCE ROW LEVEL SECURITY.

CREATE EXTENSION IF NOT EXISTS vector;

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

-- Supabase installs pgvector in the `extensions` schema; grant USAGE so
-- `productpulse_rls_poc` can resolve `vector` and `<=>` without weakening RLS.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_namespace WHERE nspname = 'extensions'
    ) THEN
        GRANT USAGE ON SCHEMA extensions TO productpulse_rls_poc;
    END IF;
END
$$;

-- 1. TaskFlow Customers
CREATE TABLE IF NOT EXISTS public.taskflow_customers (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    dataset_version TEXT NOT NULL DEFAULT 'taskflow_v1',
    org_name TEXT NOT NULL,
    segment TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_taskflow_customers_ws_segment
    ON public.taskflow_customers (workspace_id, segment);

CREATE INDEX IF NOT EXISTS idx_taskflow_customers_ws_created
    ON public.taskflow_customers (workspace_id, created_at);

-- 2. TaskFlow Subscriptions (Monthly Snapshots)
CREATE TABLE IF NOT EXISTS public.taskflow_subscriptions (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    dataset_version TEXT NOT NULL DEFAULT 'taskflow_v1',
    customer_id UUID NOT NULL REFERENCES public.taskflow_customers(id) ON DELETE CASCADE,
    plan_tier TEXT NOT NULL,
    monthly_mrr NUMERIC(12,2) NOT NULL,
    status TEXT NOT NULL,
    period_month TEXT NOT NULL,
    churned_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_taskflow_subscriptions_ws_period
    ON public.taskflow_subscriptions (workspace_id, period_month);

CREATE INDEX IF NOT EXISTS idx_taskflow_subscriptions_ws_customer
    ON public.taskflow_subscriptions (workspace_id, customer_id);

-- 3. TaskFlow Usage Events
CREATE TABLE IF NOT EXISTS public.taskflow_usage_events (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    dataset_version TEXT NOT NULL DEFAULT 'taskflow_v1',
    customer_id UUID NOT NULL REFERENCES public.taskflow_customers(id) ON DELETE CASCADE,
    event_name TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_taskflow_usage_events_ws_customer
    ON public.taskflow_usage_events (workspace_id, customer_id);

CREATE INDEX IF NOT EXISTS idx_taskflow_usage_events_ws_occurred
    ON public.taskflow_usage_events (workspace_id, occurred_at);

-- 4. TaskFlow Support Tickets (Hybrid RAG: FTS tsvector + pgvector 1536)
CREATE TABLE IF NOT EXISTS public.taskflow_support_tickets (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    dataset_version TEXT NOT NULL DEFAULT 'taskflow_v1',
    customer_id UUID NOT NULL REFERENCES public.taskflow_customers(id) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    search_vector TSVECTOR,
    embedding VECTOR(1536)
);

CREATE INDEX IF NOT EXISTS idx_taskflow_support_tickets_ws_customer
    ON public.taskflow_support_tickets (workspace_id, customer_id);

CREATE INDEX IF NOT EXISTS idx_taskflow_support_tickets_ws_created
    ON public.taskflow_support_tickets (workspace_id, created_at);

CREATE INDEX IF NOT EXISTS idx_taskflow_support_tickets_search_vector
    ON public.taskflow_support_tickets USING gin(search_vector);

CREATE INDEX IF NOT EXISTS idx_taskflow_support_tickets_embedding
    ON public.taskflow_support_tickets USING hnsw (embedding vector_cosine_ops);

-- Grant table privileges to restricted RLS role
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.taskflow_customers TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.taskflow_subscriptions TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.taskflow_usage_events TO productpulse_rls_poc;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.taskflow_support_tickets TO productpulse_rls_poc;

-- Enable AND Force Row Level Security on all 4 tables
ALTER TABLE public.taskflow_customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.taskflow_customers FORCE ROW LEVEL SECURITY;

ALTER TABLE public.taskflow_subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.taskflow_subscriptions FORCE ROW LEVEL SECURITY;

ALTER TABLE public.taskflow_usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.taskflow_usage_events FORCE ROW LEVEL SECURITY;

ALTER TABLE public.taskflow_support_tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.taskflow_support_tickets FORCE ROW LEVEL SECURITY;

-- Strict fail-closed tenant isolation policies (returns 0 rows / blocks writes when unset or empty)
DROP POLICY IF EXISTS taskflow_customers_tenant_isolation ON public.taskflow_customers;
CREATE POLICY taskflow_customers_tenant_isolation
    ON public.taskflow_customers
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS taskflow_subscriptions_tenant_isolation ON public.taskflow_subscriptions;
CREATE POLICY taskflow_subscriptions_tenant_isolation
    ON public.taskflow_subscriptions
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS taskflow_usage_events_tenant_isolation ON public.taskflow_usage_events;
CREATE POLICY taskflow_usage_events_tenant_isolation
    ON public.taskflow_usage_events
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );

DROP POLICY IF EXISTS taskflow_support_tickets_tenant_isolation ON public.taskflow_support_tickets;
CREATE POLICY taskflow_support_tickets_tenant_isolation
    ON public.taskflow_support_tickets
    AS PERMISSIVE
    FOR ALL
    TO productpulse_rls_poc
    USING (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    )
    WITH CHECK (
        workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid
    );
