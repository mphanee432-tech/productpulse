"""Offline unit tests for POC-04 (LangGraph checkpointing) and POC-05 (RLS migration & DB config)."""

from __future__ import annotations

import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.core.db_config import DatabaseConfigError, load_database_settings
from app.db.rls_poc import RLS_POC_MIGRATION_PATH, load_rls_poc_migration_sql
from app.orchestration.checkpoint_poc import build_checkpoint_poc_graph


class TestDatabaseConfig:
    def test_database_settings_redacts_secrets_in_repr_and_summary(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in (
            "SUPABASE_URL",
            "SUPABASE_PUBLISHABLE_KEY",
            "DATABASE_URL",
            "CHECKPOINT_DATABASE_URL",
        ):
            monkeypatch.delenv(var, raising=False)

        secret_pw = "super-secret-db-password-999"
        secret_key = "sb_publishable_secret_token_888"
        settings = load_database_settings(
            env_file=None,
            overrides={
                "SUPABASE_URL": "https://example-project.supabase.co",
                "SUPABASE_PUBLISHABLE_KEY": secret_key,
                "DATABASE_URL": f"postgresql://postgres:{secret_pw}@aws-0-ap-south-1.pooler.supabase.com:5432/postgres",
                "CHECKPOINT_DATABASE_URL": f"postgresql://postgres:{secret_pw}@aws-0-ap-south-1.pooler.supabase.com:5432/postgres",
            },
        )

        rendered_repr = repr(settings)
        summary = settings.safe_summary()

        assert secret_pw not in rendered_repr
        assert secret_key not in rendered_repr
        assert secret_pw not in str(summary)
        assert secret_key not in str(summary)
        assert summary["database_port"] == 5432
        assert summary["checkpoint_port"] == 5432
        assert summary["supabase_url_configured"] is True
        assert summary["supabase_publishable_key_configured"] is True

    def test_database_settings_rejects_missing_or_invalid_urls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for var in (
            "SUPABASE_URL",
            "SUPABASE_PUBLISHABLE_KEY",
            "DATABASE_URL",
            "CHECKPOINT_DATABASE_URL",
        ):
            monkeypatch.delenv(var, raising=False)

        with pytest.raises(DatabaseConfigError):
            load_database_settings(env_file=None)

        with pytest.raises(DatabaseConfigError, match="PostgreSQL scheme"):
            load_database_settings(
                env_file=None,
                overrides={
                    "DATABASE_URL": "http://not-postgres.example.com/db",
                    "CHECKPOINT_DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
                },
            )


class TestRlsMigrationContract:
    def test_rls_migration_sql_contains_mandatory_security_clauses(self) -> None:
        assert RLS_POC_MIGRATION_PATH.exists(), f"Missing migration: {RLS_POC_MIGRATION_PATH}"
        sql = load_rls_poc_migration_sql()

        assert "CREATE TABLE IF NOT EXISTS public.poc_tenant_records" in sql
        assert "ENABLE ROW LEVEL SECURITY" in sql
        assert "FORCE ROW LEVEL SECURITY" in sql
        assert "NOBYPASSRLS" in sql
        assert "current_setting('app.current_workspace_id', true)" in sql
        assert "productpulse_rls_poc" in sql

    def test_apply_rls_migration_uses_client_cursor_for_multi_statement_ddl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import psycopg

        from app.db import rls_poc

        captured: dict[str, object] = {}

        class _DummyCursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql: str) -> None:
                captured["sql"] = sql

        class _DummyConn:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def cursor(self):
                return _DummyCursor()

        def _fake_connect(url: str, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            return _DummyConn()

        monkeypatch.setattr(psycopg, "connect", _fake_connect)
        rls_poc.apply_rls_poc_migration("postgresql://user:pass@localhost:5432/postgres")

        kwargs = captured["kwargs"]
        assert isinstance(kwargs, dict)
        assert kwargs["autocommit"] is True
        assert kwargs["cursor_factory"] is psycopg.ClientCursor
        assert "DO $$" in str(captured["sql"])


class TestCheckpointPocOffline:
    def test_checkpoint_poc_graph_pauses_and_resumes_with_memory_saver(self) -> None:
        memory_saver = MemorySaver()
        thread_id = f"poc04-unit-{uuid.uuid4()}"
        workspace_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}

        # First compiled graph runs Step 1 and pauses via interrupt_after=['step_one']
        graph_1 = build_checkpoint_poc_graph(memory_saver)
        after_step_1 = graph_1.invoke(
            {
                "thread_id": thread_id,
                "workspace_id": workspace_id,
                "step_count": 0,
                "notes": ["initialized"],
            },
            config=config,  # type: ignore[arg-type]
        )

        assert after_step_1["step_count"] == 1
        assert after_step_1["status"] == "STEP_ONE_COMPLETE"
        assert after_step_1["notes"] == ["initialized", f"step_1_completed_for_{workspace_id}"]

        # Second fresh compiled graph resumes the same thread_id from persisted checkpoint
        graph_2 = build_checkpoint_poc_graph(memory_saver)
        state_before = graph_2.get_state(config)  # type: ignore[arg-type]
        assert tuple(state_before.next) == ("step_two",)

        after_resume = graph_2.invoke(None, config=config)  # type: ignore[arg-type]
        state_after = graph_2.get_state(config)  # type: ignore[arg-type]

        assert after_resume["step_count"] == 2
        assert after_resume["status"] == "COMPLETED"
        assert after_resume["notes"] == [
            "initialized",
            f"step_1_completed_for_{workspace_id}",
            "step_2_resumed_at_count_1",
        ]
        assert tuple(state_after.next) == ()
