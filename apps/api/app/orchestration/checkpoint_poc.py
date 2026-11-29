"""POC-04: Deterministic 2-step LangGraph StateGraph with PostgreSQL checkpoint persistence."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, TypedDict

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.rows import dict_row


def _append_notes(existing: list[str], new_items: list[str]) -> list[str]:
    """Deterministic reducer appending checkpointed step notes without mutation."""
    return [*existing, *new_items]


class CheckpointPocState(TypedDict, total=False):
    """Serializable LangGraph state (zero credentials or DB connections stored)."""

    thread_id: str
    workspace_id: str
    step_count: int
    status: str
    notes: Annotated[list[str], _append_notes]


def build_checkpoint_poc_graph(checkpointer: BaseCheckpointSaver[Any]):
    """Compile a deterministic 2-step StateGraph with an interrupt_after=['step_one'] pause point.

    Step 1 executes and checkpoints state before pausing; a fresh graph instance
    resuming the same `thread_id` with `None` input executes Step 2 from persisted state.
    """

    def step_one(state: CheckpointPocState) -> CheckpointPocState:
        current = int(state.get("step_count", 0))
        return {
            "step_count": current + 1,
            "status": "STEP_ONE_COMPLETE",
            "notes": [f"step_1_completed_for_{state['workspace_id']}"],
        }

    def step_two(state: CheckpointPocState) -> CheckpointPocState:
        current = int(state.get("step_count", 0))
        return {
            "step_count": current + 1,
            "status": "COMPLETED",
            "notes": [f"step_2_resumed_at_count_{current}"],
        }

    builder = StateGraph(CheckpointPocState)
    builder.add_node("step_one", step_one)
    builder.add_node("step_two", step_two)

    builder.add_edge(START, "step_one")
    builder.add_edge("step_one", "step_two")
    builder.add_edge("step_two", END)

    return builder.compile(checkpointer=checkpointer, interrupt_after=["step_one"])


@contextmanager
def open_postgres_checkpointer(
    checkpoint_database_url: str,
    *,
    run_setup: bool = False,
) -> Iterator[PostgresSaver]:
    """Open a sync psycopg 3 connection configured for Supabase Session Pooler + PostgresSaver.

    Uses `autocommit=True` (required by `PostgresSaver.setup()`) and `prepare_threshold=0`
    for reliable compatibility with connection poolers.
    """
    with psycopg.connect(
        checkpoint_database_url,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    ) as conn:
        saver = PostgresSaver(conn)
        if run_setup:
            saver.setup()
        yield saver


def run_postgres_checkpoint_roundtrip(
    checkpoint_database_url: str,
    *,
    thread_id: str,
    workspace_id: str,
) -> dict[str, Any]:
    """Execute Step 1, verify checkpoint in PostgreSQL, then resume in a fresh instance."""
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}

    # Instance 1: setup tables, run Step 1, pause after step_one, inspect checkpoint
    with open_postgres_checkpointer(checkpoint_database_url, run_setup=True) as saver_1:
        graph_1 = build_checkpoint_poc_graph(saver_1)
        after_step_1 = graph_1.invoke(
            {
                "thread_id": thread_id,
                "workspace_id": workspace_id,
                "step_count": 0,
                "notes": ["initialized"],
            },
            config=config,
        )
        saved_checkpoint = saver_1.get_tuple(config)

    # Instance 2: brand-new connection + fresh checkpointer + fresh compiled graph
    with open_postgres_checkpointer(checkpoint_database_url, run_setup=False) as saver_2:
        graph_2 = build_checkpoint_poc_graph(saver_2)
        state_before_resume = graph_2.get_state(config)
        after_resume = graph_2.invoke(None, config=config)
        state_after_resume = graph_2.get_state(config)

    return {
        "after_step_1": after_step_1,
        "checkpoint_persisted": saved_checkpoint is not None,
        "next_nodes_before_resume": tuple(state_before_resume.next),
        "after_resume": after_resume,
        "next_nodes_after_resume": tuple(state_after_resume.next),
    }
