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


class TestTenantScopedCursorReconnect:
    def test_retries_transient_operational_error_on_connect_and_set_local_role(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import psycopg

        from app.db import rls_poc

        attempts = {"connect": 0, "closed": 0, "committed": 0}
        executed: list[tuple[str, tuple[object, ...] | None]] = []
        captured_kwargs: dict[str, object] = {}

        class _FakeCursor:
            def __init__(self, fail_set_role: bool) -> None:
                self._fail_set_role = fail_set_role

            def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
                if self._fail_set_role and "SET LOCAL ROLE" in sql:
                    raise psycopg.OperationalError("server closed the connection unexpectedly")
                executed.append((sql, params))

            def close(self) -> None:
                return None

        class _FakeConn:
            def __init__(self, fail_set_role: bool) -> None:
                self._fail_set_role = fail_set_role

            def cursor(self) -> _FakeCursor:
                return _FakeCursor(self._fail_set_role)

            def commit(self) -> None:
                attempts["committed"] += 1

            def rollback(self) -> None:
                return None

            def close(self) -> None:
                attempts["closed"] += 1

        def _fake_connect(_url: str, **kwargs: object) -> _FakeConn:
            attempts["connect"] += 1
            captured_kwargs.update(kwargs)
            if attempts["connect"] == 1:
                raise psycopg.OperationalError("connection reset by peer")
            if attempts["connect"] == 2:
                return _FakeConn(fail_set_role=True)
            return _FakeConn(fail_set_role=False)

        monkeypatch.setattr(psycopg, "connect", _fake_connect)
        monkeypatch.setattr(rls_poc.time, "sleep", lambda _s: None)

        ws = uuid.uuid4()
        with rls_poc.tenant_scoped_cursor(
            "postgresql://user:SUPER_SECRET_PW@localhost:5432/postgres",
            workspace_id=ws,
        ) as cur:
            cur.execute("SELECT 1")

        assert attempts["connect"] == 3
        assert attempts["closed"] == 2  # broken attempt #2 conn closed + final conn closed
        assert attempts["committed"] == 1
        assert captured_kwargs.get("connect_timeout") == 10
        assert any("SET LOCAL ROLE productpulse_rls_poc" in sql for sql, _ in executed)
        assert any("SET LOCAL search_path = public, extensions" in sql for sql, _ in executed)
        assert any(
            "set_config('app.current_workspace_id'" in sql and params == (str(ws),)
            for sql, params in executed
        )

    def test_persistent_operational_error_exhausts_retries_at_3_attempts(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import psycopg

        from app.db import rls_poc

        attempts = {"connect": 0}

        def _always_fail(_url: str, **_kwargs: object) -> object:
            attempts["connect"] += 1
            raise psycopg.OperationalError("server closed the connection unexpectedly")

        monkeypatch.setattr(psycopg, "connect", _always_fail)
        monkeypatch.setattr(rls_poc.time, "sleep", lambda _s: None)

        with pytest.raises(psycopg.OperationalError):
            with rls_poc.tenant_scoped_cursor(
                "postgresql://user:pass@localhost:5432/postgres",
                workspace_id=uuid.uuid4(),
            ):
                pass

        assert attempts["connect"] == 3

    def test_caller_exception_after_yield_is_never_retried(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import psycopg

        from app.db import rls_poc

        attempts = {"connect": 0, "rolled_back": 0}

        class _OkCursor:
            def execute(self, _sql: str, _params: tuple[object, ...] | None = None) -> None:
                return None

            def close(self) -> None:
                return None

        class _OkConn:
            def cursor(self) -> _OkCursor:
                return _OkCursor()

            def commit(self) -> None:
                return None

            def rollback(self) -> None:
                attempts["rolled_back"] += 1

            def close(self) -> None:
                return None

        def _fake_connect(_url: str, **_kwargs: object) -> _OkConn:
            attempts["connect"] += 1
            return _OkConn()

        monkeypatch.setattr(psycopg, "connect", _fake_connect)
        monkeypatch.setattr(rls_poc.time, "sleep", lambda _s: None)

        with pytest.raises(psycopg.OperationalError, match="mid-query caller failure"):
            with rls_poc.tenant_scoped_cursor(
                "postgresql://user:pass@localhost:5432/postgres",
                workspace_id=uuid.uuid4(),
            ):
                raise psycopg.OperationalError("mid-query caller failure")

        assert attempts["connect"] == 1
        assert attempts["rolled_back"] == 1
