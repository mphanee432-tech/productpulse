"""Opt-in live Supabase Cloud tests for POC-04 (LangGraph checkpointing) & POC-05 (RLS isolation).

Run explicitly via:
    $env:RUN_LIVE_DB_TESTS="1"
    .venv\\Scripts\\pytest.exe tests/test_live_supabase_poc.py -m live_db -v -s
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from app.core.db_config import load_database_settings
from app.db.rls_poc import (
    apply_rls_poc_migration,
    delete_tenant_records_by_ids,
    get_tenant_record_by_id,
    insert_tenant_record,
    list_tenant_records,
)
from app.orchestration.checkpoint_poc import run_postgres_checkpoint_roundtrip

pytestmark = [
    pytest.mark.live_db,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_DB_TESTS") != "1",
        reason="Opt-in live Supabase DB test; set RUN_LIVE_DB_TESTS=1 to execute.",
    ),
]


def test_live_supabase_connectivity_and_pgvector() -> None:
    settings = load_database_settings()
    db_url = settings.database_url.get_secret_value()

    with psycopg.connect(db_url, autocommit=True, prepare_threshold=0) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            ping = cur.fetchone()
            assert ping == (1,)

            cur.execute("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'")
            ext_row = cur.fetchone()

    print(
        f"\n[LIVE DB CONNECTIVITY] host={settings.safe_summary()['database_host']} "
        f"port={settings.safe_summary()['database_port']} pgvector={ext_row}"
    )
    assert ext_row is not None, "Expected pgvector ('vector') extension to be installed."
    assert ext_row[0] == "vector"


def test_live_poc04_langgraph_postgres_checkpoint_persistence_and_resume() -> None:
    settings = load_database_settings()
    checkpoint_url = settings.checkpoint_database_url.get_secret_value()
    thread_id = f"v0-poc04-{uuid.uuid4()}"
    workspace_id = str(uuid.uuid4())

    result = run_postgres_checkpoint_roundtrip(
        checkpoint_url,
        thread_id=thread_id,
        workspace_id=workspace_id,
    )

    print(
        f"\n[LIVE POC-04 CHECKPOINT] thread_id={thread_id} "
        f"persisted={result['checkpoint_persisted']} "
        f"before_resume={result['next_nodes_before_resume']} "
        f"after_resume={result['after_resume']}"
    )

    assert result["checkpoint_persisted"] is True
    assert result["after_step_1"]["step_count"] == 1
    assert result["after_step_1"]["status"] == "STEP_ONE_COMPLETE"
    assert result["next_nodes_before_resume"] == ("step_two",)
    assert result["after_resume"]["step_count"] == 2
    assert result["after_resume"]["status"] == "COMPLETED"
    assert result["after_resume"]["notes"] == [
        "initialized",
        f"step_1_completed_for_{workspace_id}",
        "step_2_resumed_at_count_1",
    ]
    assert result["next_nodes_after_resume"] == ()


def test_live_poc05_rls_cross_tenant_isolation() -> None:
    settings = load_database_settings()
    db_url = settings.database_url.get_secret_value()

    # Apply idempotent V0 RLS POC migration
    apply_rls_poc_migration(db_url)

    workspace_a = uuid.uuid4()
    workspace_b = uuid.uuid4()
    ws_a_ids: list[uuid.UUID] = []
    ws_b_ids: list[uuid.UUID] = []

    try:
        # Seed synthetic rows for Workspace A and Workspace B under their own tenant contexts
        row_a = insert_tenant_record(
            db_url,
            acting_workspace_id=workspace_a,
            row_workspace_id=workspace_a,
            label="synthetic-taskflow-workspace-a",
        )
        ws_a_ids.append(row_a["id"])

        row_b = insert_tenant_record(
            db_url,
            acting_workspace_id=workspace_b,
            row_workspace_id=workspace_b,
            label="synthetic-taskflow-workspace-b",
        )
        ws_b_ids.append(row_b["id"])

        # 1. Workspace A context reads ONLY Workspace A rows (0 Workspace B rows)
        visible_to_a = list_tenant_records(db_url, acting_workspace_id=workspace_a)
        visible_ids_a = {r["id"] for r in visible_to_a}
        assert row_a["id"] in visible_ids_a
        assert row_b["id"] not in visible_ids_a
        assert all(r["workspace_id"] == workspace_a for r in visible_to_a)

        # 2. Direct SELECT ... WHERE id = <workspace_b_row_id> under Workspace A returns 0 rows
        direct_cross_tenant = get_tenant_record_by_id(
            db_url,
            acting_workspace_id=workspace_a,
            record_id=row_b["id"],
        )
        assert direct_cross_tenant is None

        # 3. Cross-tenant INSERT into Workspace B while scoped to Workspace A must fail
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            insert_tenant_record(
                db_url,
                acting_workspace_id=workspace_a,
                row_workspace_id=workspace_b,
                label="unauthorized-cross-tenant-insert",
            )

        # 4. Unset/empty app.current_workspace_id returns 0 rows (fail-closed)
        visible_without_context = list_tenant_records(db_url, acting_workspace_id=None)
        assert visible_without_context == []

        print(
            f"\n[LIVE POC-05 RLS] workspace_a_visible={len(visible_to_a)} "
            f"cross_tenant_direct={direct_cross_tenant} "
            f"cross_tenant_insert=BLOCKED unset_context_rows={len(visible_without_context)}"
        )
    finally:
        # 5. Clean up synthetic test rows under each workspace's own tenant scope
        if ws_a_ids:
            delete_tenant_records_by_ids(
                db_url,
                acting_workspace_id=workspace_a,
                record_ids=list(ws_a_ids),
            )
        if ws_b_ids:
            delete_tenant_records_by_ids(
                db_url,
                acting_workspace_id=workspace_b,
                record_ids=list(ws_b_ids),
            )
