"""V2-S1 (M07/M08): RLS-safe Opportunity, RICE Score Revision, and PM Decision store."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor
from app.services.prioritization import RoadmapQuarter, ScoringFramework
from app.services.rice import EstimationStatus, RiceCalculationResult

OpportunityStatus = Literal["proposed", "approved", "rejected", "deferred"]
OpportunityDecisionChoice = Literal["approved", "rejected", "deferred"]
RiceScoreSource = Literal["agent_suggested", "pm_manual"]

REPO_ROOT = Path(__file__).resolve().parents[4]
V2_OPPORTUNITIES_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0007_v2_opportunities_rice.sql"
)
V3_DISCOVERY_ROADMAP_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0011_v3_advanced_discovery_and_roadmapping.sql"
)


class OpportunityRiceScoreRecord(BaseModel):
    """Persisted RICE score revision."""

    id: str
    workspace_id: str
    opportunity_id: str
    reach: float | None = None
    reach_unit: str = "accounts"
    reach_period: str = "quarter"
    impact: float | None = None
    confidence: float | None = None
    effort: float | None = None
    rice_score: float | None = None
    estimation_status: EstimationStatus
    assumptions: str = ""
    scored_by: str | None = None
    source: RiceScoreSource = "pm_manual"
    created_at: str


class OpportunityDecisionRecord(BaseModel):
    """Persisted PM decision audit record."""

    id: str
    workspace_id: str
    opportunity_id: str
    decision: OpportunityDecisionChoice
    rationale: str = ""
    actor_user_id: str
    decided_at: str


class OpportunityRecord(BaseModel):
    """Product opportunity with latest RICE score and latest PM decision."""

    id: str
    workspace_id: str
    investigation_id: str | None = None
    title: str
    problem_statement: str
    affected_segments: list[str] = Field(default_factory=list)
    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    observed_facts: list[str] = Field(default_factory=list)
    assumptions_and_hypotheses: list[str] = Field(default_factory=list)
    confidence_rationale: str
    limitations: list[str] = Field(default_factory=list)
    provenance: str = "synthetic"
    status: OpportunityStatus = "proposed"
    created_by: str | None = None
    created_at: str
    updated_at: str
    latest_score: OpportunityRiceScoreRecord | None = None
    latest_decision: OpportunityDecisionRecord | None = None
    active_scoring_framework: ScoringFramework = "rice"
    ice_inputs: dict[str, Any] | None = None
    ice_score: float | None = None
    weighted_inputs: dict[str, Any] | None = None
    weighted_score: float | None = None
    target_quarter: RoadmapQuarter | None = None
    strategic_theme: str | None = None
    solution_hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    ost_tree: dict[str, Any] | None = None


class OpportunityDetailRecord(OpportunityRecord):
    """Full opportunity detail with complete score revision and decision audit histories."""

    score_history: list[OpportunityRiceScoreRecord] = Field(default_factory=list)
    decision_history: list[OpportunityDecisionRecord] = Field(default_factory=list)


class NewOpportunityPayload(BaseModel):
    """Validated payload for creating a persisted opportunity with its initial RICE draft."""

    investigation_id: uuid.UUID | None = None
    title: str
    problem_statement: str
    affected_segments: list[str] = Field(default_factory=list)
    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    observed_facts: list[str] = Field(default_factory=list)
    assumptions_and_hypotheses: list[str] = Field(default_factory=list)
    confidence_rationale: str
    limitations: list[str] = Field(default_factory=list)
    provenance: str = "synthetic"
    initial_rice: RiceCalculationResult


class OpportunityStore(Protocol):
    """Persistence contract for M07 Opportunities & M08 RICE/Decisions."""

    def list_opportunities(
        self,
        *,
        workspace_id: uuid.UUID,
        status: OpportunityStatus | None = None,
    ) -> list[OpportunityRecord]: ...

    def create_opportunity_with_initial_score(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        payload: NewOpportunityPayload,
    ) -> OpportunityRecord: ...

    def get_opportunity_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
    ) -> OpportunityDetailRecord | None: ...

    def add_rice_score(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        scored_by: uuid.UUID,
        source: RiceScoreSource,
        rice_result: RiceCalculationResult,
    ) -> OpportunityDetailRecord | None: ...

    def record_decision(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        decision: OpportunityDecisionChoice,
        rationale: str,
    ) -> OpportunityDetailRecord | None: ...

    def save_ost(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        solution_hypotheses: list[dict[str, Any]],
        ost_tree: dict[str, Any],
    ) -> OpportunityDetailRecord | None: ...

    def update_scoring_and_roadmap(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        active_scoring_framework: ScoringFramework | None = None,
        ice_inputs: dict[str, Any] | None = None,
        ice_score: float | None = None,
        update_ice: bool = False,
        weighted_inputs: dict[str, Any] | None = None,
        weighted_score: float | None = None,
        update_weighted: bool = False,
        target_quarter: RoadmapQuarter | None = None,
        update_quarter: bool = False,
        strategic_theme: str | None = None,
        update_theme: bool = False,
    ) -> OpportunityDetailRecord | None: ...


def load_v2_opportunities_migration_sql() -> str:
    """Read the idempotent V2-S1 M07/M08 SQL migration."""
    return V2_OPPORTUNITIES_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_v2_opportunities_migration(database_url: str) -> None:
    """Apply `0007_v2_opportunities_rice.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_v2_opportunities_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def load_v3_discovery_roadmap_migration_sql() -> str:
    """Read the idempotent V3-S4 advanced discovery & roadmapping SQL migration."""
    return V3_DISCOVERY_ROADMAP_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_v3_discovery_roadmap_migration(database_url: str) -> None:
    """Apply `0011_v3_advanced_discovery_and_roadmapping.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_v3_discovery_roadmap_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def _iso(val: Any) -> str:
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _opt_float(val: Any) -> float | None:
    return float(val) if val is not None else None


def _parse_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    return [str(x) for x in parsed] if isinstance(parsed, list) else []


def _parse_dict_list(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _parse_opt_dict(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    return parsed if isinstance(parsed, dict) else None


def _normalize_framework(raw: Any) -> ScoringFramework:
    val = str(raw or "rice").strip().lower()
    if val == "ice":
        return "ice"
    if val == "weighted":
        return "weighted"
    return "rice"


def _normalize_quarter(raw: Any) -> RoadmapQuarter | None:
    if raw is None:
        return None
    val = str(raw).strip().upper()
    if val == "Q1":
        return "Q1"
    if val == "Q2":
        return "Q2"
    if val == "Q3":
        return "Q3"
    if val == "Q4":
        return "Q4"
    return None


def _row_to_score(row: dict[str, Any]) -> OpportunityRiceScoreRecord:
    return OpportunityRiceScoreRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        opportunity_id=str(row["opportunity_id"]),
        reach=_opt_float(row.get("reach")),
        reach_unit=str(row.get("reach_unit") or "accounts"),
        reach_period=str(row.get("reach_period") or "quarter"),
        impact=_opt_float(row.get("impact")),
        confidence=_opt_float(row.get("confidence")),
        effort=_opt_float(row.get("effort")),
        rice_score=_opt_float(row.get("rice_score")),
        estimation_status=row["estimation_status"],
        assumptions=str(row.get("assumptions") or ""),
        scored_by=str(row["scored_by"]) if row.get("scored_by") is not None else None,
        source=row["source"],
        created_at=_iso(row["created_at"]),
    )


def _row_to_decision(row: dict[str, Any]) -> OpportunityDecisionRecord:
    return OpportunityDecisionRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        opportunity_id=str(row["opportunity_id"]),
        decision=row["decision"],
        rationale=str(row.get("rationale") or ""),
        actor_user_id=str(row["actor_user_id"]),
        decided_at=_iso(row["decided_at"]),
    )


def _row_to_opportunity(
    row: dict[str, Any],
    *,
    latest_score: OpportunityRiceScoreRecord | None = None,
    latest_decision: OpportunityDecisionRecord | None = None,
) -> OpportunityRecord:
    return OpportunityRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        investigation_id=str(row["investigation_id"]) if row.get("investigation_id") else None,
        title=str(row["title"]),
        problem_statement=str(row["problem_statement"]),
        affected_segments=_parse_str_list(row.get("affected_segments")),
        supporting_evidence=_parse_str_list(row.get("supporting_evidence")),
        contradictory_evidence=_parse_str_list(row.get("contradictory_evidence")),
        observed_facts=_parse_str_list(row.get("observed_facts")),
        assumptions_and_hypotheses=_parse_str_list(row.get("assumptions_and_hypotheses")),
        confidence_rationale=str(row["confidence_rationale"]),
        limitations=_parse_str_list(row.get("limitations")),
        provenance=str(row.get("provenance") or "synthetic"),
        status=row["status"],
        created_by=str(row["created_by"]) if row.get("created_by") else None,
        created_at=_iso(row["created_at"]),
        updated_at=_iso(row["updated_at"]),
        latest_score=latest_score,
        latest_decision=latest_decision,
        active_scoring_framework=_normalize_framework(row.get("active_scoring_framework")),
        ice_inputs=_parse_opt_dict(row.get("ice_inputs")),
        ice_score=_opt_float(row.get("ice_score")),
        weighted_inputs=_parse_opt_dict(row.get("weighted_inputs")),
        weighted_score=_opt_float(row.get("weighted_score")),
        target_quarter=_normalize_quarter(row.get("target_quarter")),
        strategic_theme=str(row["strategic_theme"]) if row.get("strategic_theme") else None,
        solution_hypotheses=_parse_dict_list(row.get("solution_hypotheses")),
        ost_tree=_parse_opt_dict(row.get("ost_tree")),
    )


def _sort_opportunities_by_rice(items: list[OpportunityRecord]) -> list[OpportunityRecord]:
    return sorted(
        items,
        key=lambda o: (
            o.latest_score is None or o.latest_score.rice_score is None,
            -(o.latest_score.rice_score if o.latest_score and o.latest_score.rice_score is not None else 0.0),
            o.created_at,
        ),
    )


class PostgresOpportunityStore:
    """RLS-enforced PostgreSQL store for M07 Opportunities & M08 RICE/Decisions."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_opportunities(
        self,
        *,
        workspace_id: uuid.UUID,
        status: OpportunityStatus | None = None,
    ) -> list[OpportunityRecord]:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            if status is not None:
                cur.execute(
                    """
                    SELECT * FROM public.opportunities
                    WHERE workspace_id = %s::uuid AND status = %s
                    ORDER BY created_at DESC
                    """,
                    (ws_str, status),
                )
            else:
                cur.execute(
                    """
                    SELECT * FROM public.opportunities
                    WHERE workspace_id = %s::uuid
                    ORDER BY created_at DESC
                    """,
                    (ws_str,),
                )
            opp_rows = [dict(r) for r in cur.fetchall()]
            if not opp_rows:
                return []

            cur.execute(
                """
                SELECT DISTINCT ON (opportunity_id) *
                FROM public.opportunity_rice_scores
                WHERE workspace_id = %s::uuid
                ORDER BY opportunity_id, created_at DESC
                """,
                (ws_str,),
            )
            latest_scores = {
                str(r["opportunity_id"]): _row_to_score(dict(r)) for r in cur.fetchall()
            }

            cur.execute(
                """
                SELECT DISTINCT ON (opportunity_id) *
                FROM public.opportunity_decisions
                WHERE workspace_id = %s::uuid
                ORDER BY opportunity_id, decided_at DESC
                """,
                (ws_str,),
            )
            latest_decisions = {
                str(r["opportunity_id"]): _row_to_decision(dict(r)) for r in cur.fetchall()
            }

        records = [
            _row_to_opportunity(
                r,
                latest_score=latest_scores.get(str(r["id"])),
                latest_decision=latest_decisions.get(str(r["id"])),
            )
            for r in opp_rows
        ]
        return _sort_opportunities_by_rice(records)

    def create_opportunity_with_initial_score(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        payload: NewOpportunityPayload,
    ) -> OpportunityRecord:
        ws_str = str(workspace_id)
        opp_id = uuid.uuid4()
        score_id = uuid.uuid4()
        rice = payload.initial_rice

        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.opportunities (
                    id, workspace_id, investigation_id, title, problem_statement,
                    affected_segments, supporting_evidence, contradictory_evidence,
                    observed_facts, assumptions_and_hypotheses, confidence_rationale,
                    limitations, provenance, status, created_by
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb,
                    %s::jsonb, %s::jsonb, %s,
                    %s::jsonb, %s, 'proposed', %s::uuid
                )
                RETURNING *
                """,
                (
                    str(opp_id),
                    ws_str,
                    str(payload.investigation_id) if payload.investigation_id else None,
                    payload.title,
                    payload.problem_statement,
                    json.dumps(payload.affected_segments),
                    json.dumps(payload.supporting_evidence),
                    json.dumps(payload.contradictory_evidence),
                    json.dumps(payload.observed_facts),
                    json.dumps(payload.assumptions_and_hypotheses),
                    payload.confidence_rationale,
                    json.dumps(payload.limitations),
                    payload.provenance,
                    str(created_by),
                ),
            )
            opp_row = cur.fetchone()
            assert opp_row is not None

            cur.execute(
                """
                INSERT INTO public.opportunity_rice_scores (
                    id, workspace_id, opportunity_id, reach, reach_unit, reach_period,
                    impact, confidence, effort, rice_score, estimation_status,
                    assumptions, scored_by, source
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s::uuid, 'agent_suggested'
                )
                RETURNING *
                """,
                (
                    str(score_id),
                    ws_str,
                    str(opp_id),
                    rice.reach,
                    rice.reach_unit,
                    rice.reach_period,
                    rice.impact,
                    rice.confidence,
                    rice.effort,
                    rice.rice_score,
                    rice.estimation_status,
                    rice.assumptions,
                    str(created_by),
                ),
            )
            score_row = cur.fetchone()
            assert score_row is not None

        return _row_to_opportunity(dict(opp_row), latest_score=_row_to_score(dict(score_row)))

    def get_opportunity_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
    ) -> OpportunityDetailRecord | None:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                "SELECT * FROM public.opportunities WHERE id = %s::uuid AND workspace_id = %s::uuid",
                (opp_str, ws_str),
            )
            opp_row = cur.fetchone()
            if opp_row is None:
                return None

            cur.execute(
                """
                SELECT * FROM public.opportunity_rice_scores
                WHERE opportunity_id = %s::uuid AND workspace_id = %s::uuid
                ORDER BY created_at DESC
                """,
                (opp_str, ws_str),
            )
            scores = [_row_to_score(dict(r)) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT * FROM public.opportunity_decisions
                WHERE opportunity_id = %s::uuid AND workspace_id = %s::uuid
                ORDER BY decided_at DESC
                """,
                (opp_str, ws_str),
            )
            decisions = [_row_to_decision(dict(r)) for r in cur.fetchall()]

        base = _row_to_opportunity(
            dict(opp_row),
            latest_score=scores[0] if scores else None,
            latest_decision=decisions[0] if decisions else None,
        )
        return OpportunityDetailRecord(
            **base.model_dump(),
            score_history=scores,
            decision_history=decisions,
        )

    def add_rice_score(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        scored_by: uuid.UUID,
        source: RiceScoreSource,
        rice_result: RiceCalculationResult,
    ) -> OpportunityDetailRecord | None:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                "SELECT id FROM public.opportunities WHERE id = %s::uuid AND workspace_id = %s::uuid",
                (opp_str, ws_str),
            )
            if cur.fetchone() is None:
                return None
            cur.execute(
                """
                INSERT INTO public.opportunity_rice_scores (
                    id, workspace_id, opportunity_id, reach, reach_unit, reach_period,
                    impact, confidence, effort, rice_score, estimation_status,
                    assumptions, scored_by, source
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s::uuid, %s
                )
                """,
                (
                    str(uuid.uuid4()),
                    ws_str,
                    opp_str,
                    rice_result.reach,
                    rice_result.reach_unit,
                    rice_result.reach_period,
                    rice_result.impact,
                    rice_result.confidence,
                    rice_result.effort,
                    rice_result.rice_score,
                    rice_result.estimation_status,
                    rice_result.assumptions,
                    str(scored_by),
                    source,
                ),
            )
            cur.execute(
                "UPDATE public.opportunities SET updated_at = now() WHERE id = %s::uuid AND workspace_id = %s::uuid",
                (opp_str, ws_str),
            )
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def record_decision(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        decision: OpportunityDecisionChoice,
        rationale: str,
    ) -> OpportunityDetailRecord | None:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                "SELECT id FROM public.opportunities WHERE id = %s::uuid AND workspace_id = %s::uuid",
                (opp_str, ws_str),
            )
            if cur.fetchone() is None:
                return None
            cur.execute(
                """
                INSERT INTO public.opportunity_decisions (
                    id, workspace_id, opportunity_id, decision, rationale, actor_user_id
                )
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s::uuid)
                """,
                (
                    str(uuid.uuid4()),
                    ws_str,
                    opp_str,
                    decision,
                    rationale.strip(),
                    str(actor_user_id),
                ),
            )
            cur.execute(
                """
                UPDATE public.opportunities
                SET status = %s, updated_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (decision, opp_str, ws_str),
            )
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def save_ost(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        solution_hypotheses: list[dict[str, Any]],
        ost_tree: dict[str, Any],
    ) -> OpportunityDetailRecord | None:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.opportunities
                SET solution_hypotheses = %s::jsonb,
                    ost_tree = %s::jsonb,
                    updated_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                RETURNING id
                """,
                (json.dumps(solution_hypotheses), json.dumps(ost_tree), opp_str, ws_str),
            )
            if cur.fetchone() is None:
                return None
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def update_scoring_and_roadmap(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        active_scoring_framework: ScoringFramework | None = None,
        ice_inputs: dict[str, Any] | None = None,
        ice_score: float | None = None,
        update_ice: bool = False,
        weighted_inputs: dict[str, Any] | None = None,
        weighted_score: float | None = None,
        update_weighted: bool = False,
        target_quarter: RoadmapQuarter | None = None,
        update_quarter: bool = False,
        strategic_theme: str | None = None,
        update_theme: bool = False,
    ) -> OpportunityDetailRecord | None:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        set_clauses: list[str] = ["updated_at = now()"]
        params: list[Any] = []

        if active_scoring_framework is not None:
            set_clauses.append("active_scoring_framework = %s")
            params.append(active_scoring_framework)
        if update_ice:
            set_clauses.append("ice_inputs = %s::jsonb")
            params.append(json.dumps(ice_inputs) if ice_inputs is not None else None)
            set_clauses.append("ice_score = %s")
            params.append(ice_score)
        if update_weighted:
            set_clauses.append("weighted_inputs = %s::jsonb")
            params.append(json.dumps(weighted_inputs) if weighted_inputs is not None else None)
            set_clauses.append("weighted_score = %s")
            params.append(weighted_score)
        if update_quarter:
            set_clauses.append("target_quarter = %s")
            params.append(target_quarter)
        if update_theme:
            set_clauses.append("strategic_theme = %s")
            params.append(strategic_theme.strip() if strategic_theme else None)

        params.extend([opp_str, ws_str])
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                f"""
                UPDATE public.opportunities
                SET {", ".join(set_clauses)}
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                RETURNING id
                """,
                tuple(params),
            )
            if cur.fetchone() is None:
                return None
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)


class InMemoryOpportunityStore:
    """Offline store for M07/M08 unit testing with strict workspace isolation."""

    def __init__(self) -> None:
        self._opps: dict[tuple[str, str], OpportunityRecord] = {}
        self._scores: dict[tuple[str, str], list[OpportunityRiceScoreRecord]] = {}
        self._decisions: dict[tuple[str, str], list[OpportunityDecisionRecord]] = {}

    def list_opportunities(
        self,
        *,
        workspace_id: uuid.UUID,
        status: OpportunityStatus | None = None,
    ) -> list[OpportunityRecord]:
        ws_str = str(workspace_id)
        items: list[OpportunityRecord] = []
        for (r_ws, r_id), opp in self._opps.items():
            if r_ws != ws_str:
                continue
            if status is not None and opp.status != status:
                continue
            scores = self._scores.get((r_ws, r_id), [])
            decisions = self._decisions.get((r_ws, r_id), [])
            items.append(
                opp.model_copy(
                    update={
                        "latest_score": scores[0] if scores else None,
                        "latest_decision": decisions[0] if decisions else None,
                    }
                )
            )
        return _sort_opportunities_by_rice(items)

    def create_opportunity_with_initial_score(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        payload: NewOpportunityPayload,
    ) -> OpportunityRecord:
        ws_str = str(workspace_id)
        opp_id = str(uuid.uuid4())
        now_iso = datetime.now(UTC).isoformat()
        rice = payload.initial_rice
        score = OpportunityRiceScoreRecord(
            id=str(uuid.uuid4()),
            workspace_id=ws_str,
            opportunity_id=opp_id,
            reach=rice.reach,
            reach_unit=rice.reach_unit,
            reach_period=rice.reach_period,
            impact=rice.impact,
            confidence=rice.confidence,
            effort=rice.effort,
            rice_score=rice.rice_score,
            estimation_status=rice.estimation_status,
            assumptions=rice.assumptions,
            scored_by=str(created_by),
            source="agent_suggested",
            created_at=now_iso,
        )
        opp = OpportunityRecord(
            id=opp_id,
            workspace_id=ws_str,
            investigation_id=str(payload.investigation_id) if payload.investigation_id else None,
            title=payload.title,
            problem_statement=payload.problem_statement,
            affected_segments=list(payload.affected_segments),
            supporting_evidence=list(payload.supporting_evidence),
            contradictory_evidence=list(payload.contradictory_evidence),
            observed_facts=list(payload.observed_facts),
            assumptions_and_hypotheses=list(payload.assumptions_and_hypotheses),
            confidence_rationale=payload.confidence_rationale,
            limitations=list(payload.limitations),
            provenance=payload.provenance,
            status="proposed",
            created_by=str(created_by),
            created_at=now_iso,
            updated_at=now_iso,
            latest_score=score,
            latest_decision=None,
        )
        key = (ws_str, opp_id)
        self._opps[key] = opp
        self._scores[key] = [score]
        self._decisions[key] = []
        return opp

    def get_opportunity_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
    ) -> OpportunityDetailRecord | None:
        key = (str(workspace_id), str(opportunity_id))
        opp = self._opps.get(key)
        if opp is None:
            return None
        scores = list(self._scores.get(key, []))
        decisions = list(self._decisions.get(key, []))
        updated = opp.model_copy(
            update={
                "latest_score": scores[0] if scores else None,
                "latest_decision": decisions[0] if decisions else None,
            }
        )
        return OpportunityDetailRecord(
            **updated.model_dump(),
            score_history=scores,
            decision_history=decisions,
        )

    def add_rice_score(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        scored_by: uuid.UUID,
        source: RiceScoreSource,
        rice_result: RiceCalculationResult,
    ) -> OpportunityDetailRecord | None:
        key = (str(workspace_id), str(opportunity_id))
        opp = self._opps.get(key)
        if opp is None:
            return None
        now_iso = datetime.now(UTC).isoformat()
        score = OpportunityRiceScoreRecord(
            id=str(uuid.uuid4()),
            workspace_id=str(workspace_id),
            opportunity_id=str(opportunity_id),
            reach=rice_result.reach,
            reach_unit=rice_result.reach_unit,
            reach_period=rice_result.reach_period,
            impact=rice_result.impact,
            confidence=rice_result.confidence,
            effort=rice_result.effort,
            rice_score=rice_result.rice_score,
            estimation_status=rice_result.estimation_status,
            assumptions=rice_result.assumptions,
            scored_by=str(scored_by),
            source=source,
            created_at=now_iso,
        )
        self._scores.setdefault(key, []).insert(0, score)
        self._opps[key] = opp.model_copy(update={"updated_at": now_iso})
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def record_decision(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        decision: OpportunityDecisionChoice,
        rationale: str,
    ) -> OpportunityDetailRecord | None:
        key = (str(workspace_id), str(opportunity_id))
        opp = self._opps.get(key)
        if opp is None:
            return None
        now_iso = datetime.now(UTC).isoformat()
        rec = OpportunityDecisionRecord(
            id=str(uuid.uuid4()),
            workspace_id=str(workspace_id),
            opportunity_id=str(opportunity_id),
            decision=decision,
            rationale=rationale.strip(),
            actor_user_id=str(actor_user_id),
            decided_at=now_iso,
        )
        self._decisions.setdefault(key, []).insert(0, rec)
        self._opps[key] = opp.model_copy(update={"status": decision, "updated_at": now_iso})
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def save_ost(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        solution_hypotheses: list[dict[str, Any]],
        ost_tree: dict[str, Any],
    ) -> OpportunityDetailRecord | None:
        key = (str(workspace_id), str(opportunity_id))
        opp = self._opps.get(key)
        if opp is None:
            return None
        now_iso = datetime.now(UTC).isoformat()
        self._opps[key] = opp.model_copy(
            update={
                "solution_hypotheses": list(solution_hypotheses),
                "ost_tree": dict(ost_tree),
                "updated_at": now_iso,
            }
        )
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)

    def update_scoring_and_roadmap(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        active_scoring_framework: ScoringFramework | None = None,
        ice_inputs: dict[str, Any] | None = None,
        ice_score: float | None = None,
        update_ice: bool = False,
        weighted_inputs: dict[str, Any] | None = None,
        weighted_score: float | None = None,
        update_weighted: bool = False,
        target_quarter: RoadmapQuarter | None = None,
        update_quarter: bool = False,
        strategic_theme: str | None = None,
        update_theme: bool = False,
    ) -> OpportunityDetailRecord | None:
        key = (str(workspace_id), str(opportunity_id))
        opp = self._opps.get(key)
        if opp is None:
            return None
        updates: dict[str, Any] = {"updated_at": datetime.now(UTC).isoformat()}
        if active_scoring_framework is not None:
            updates["active_scoring_framework"] = active_scoring_framework
        if update_ice:
            updates["ice_inputs"] = dict(ice_inputs) if ice_inputs is not None else None
            updates["ice_score"] = ice_score
        if update_weighted:
            updates["weighted_inputs"] = (
                dict(weighted_inputs) if weighted_inputs is not None else None
            )
            updates["weighted_score"] = weighted_score
        if update_quarter:
            updates["target_quarter"] = target_quarter
        if update_theme:
            updates["strategic_theme"] = strategic_theme.strip() if strategic_theme else None
        self._opps[key] = opp.model_copy(update=updates)
        return self.get_opportunity_detail(workspace_id=workspace_id, opportunity_id=opportunity_id)
