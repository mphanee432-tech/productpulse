"""Red-first unit tests for V2-S2 (POC-08 Competitive Research + M05 Market Intelligence)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.market_intelligence import (
    CompetitiveGapItem,
    CompetitorAnalysisOutput,
    FeatureComparisonCell,
    analyze_competitor_snapshots,
)
from app.api.v1.routes import (
    get_competitor_store,
    get_market_research_provider,
    get_model_adapter,
    require_workspace_member,
)
from app.core.auth import AuthenticatedUser, WorkspaceAuthContext, WorkspaceRole
from app.db.competitors import InMemoryCompetitorStore
from app.integrations.market_research import (
    FirecrawlResearchProvider,
    InvalidResearchUrlError,
    MarketResearchSnapshot,
    PublicHttpResearchProvider,
    select_market_research_provider,
    validate_public_https_url,
)
from app.main import create_app
from app.orchestration.investigation_graph import run_v0_investigation_graph
from app.orchestration.investigation_state import InvestigationSynthesis, SupervisorPlan
from app.tools.contracts import ToolResult
from app.tools.governed_analytics import EvidenceItem

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
WS_B = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
USER_PM = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
USER_ANALYST = uuid.UUID("00000000-0000-4000-8000-0000000000cc")
USER_VIEWER = uuid.UUID("00000000-0000-4000-8000-0000000000dd")


class _FakeRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, messages: list[Any]) -> Any:
        return self._result


class _FakeMarketModelAdapter:
    def __init__(self, output: CompetitorAnalysisOutput) -> None:
        self._output = output
        self.captured_prompts: list[str] = []

    def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
        adapter = self

        class _CapturingRunnable:
            def invoke(self, messages: list[Any]) -> Any:
                adapter.captured_prompts.append("\n".join(str(m.content) for m in messages))
                return adapter._output

        return _CapturingRunnable()


class _FakeResearchProvider:
    def __init__(self, provider_name: str = "public_http") -> None:
        self._provider_name = provider_name
        self.fetched_urls: list[str] = []

    def fetch_url(self, url: str) -> MarketResearchSnapshot:
        validated = validate_public_https_url(url)
        self.fetched_urls.append(validated)
        return MarketResearchSnapshot(
            source_url=validated,
            provider=self._provider_name,
            title="RivalFlow Pricing & Enterprise Docs",
            extracted_text=(
                "RivalFlow offers Async Export Jobs on Enterprise ($49/seat/mo) "
                "and SAML SSO. Public docs do not mention SOC 2 Type II certification."
            ),
            http_status=200,
            fetched_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
        )


def _sample_analysis_output(url: str = "https://rivalflow.example.com/pricing") -> CompetitorAnalysisOutput:
    return CompetitorAnalysisOutput(
        pricing_summary=(
            "Enterprise plan listed at $49/seat/month as of 2026-11-30 "
            f"(source: {url})."
        ),
        feature_matrix=[
            FeatureComparisonCell(
                feature_name="Async Export Jobs",
                status="confirmed",
                notes="Explicitly listed on Enterprise tier.",
                source_url=url,
                fetched_at="2026-11-30T12:00:00+00:00",
            ),
            FeatureComparisonCell(
                feature_name="SOC 2 Type II",
                status="unavailable",
                notes="Not mentioned in fetched public pages.",
                source_url=url,
                fetched_at="2026-11-30T12:00:00+00:00",
            ),
            FeatureComparisonCell(
                feature_name="On-Premise Deployment",
                status="unsupported",
                notes="Docs state cloud-hosted only.",
                source_url=url,
                fetched_at="2026-11-30T12:00:00+00:00",
            ),
            FeatureComparisonCell(
                feature_name="Custom SLA",
                status="uncertain",
                notes="Mentions enterprise support without SLA numbers.",
                source_url=url,
                fetched_at="2026-11-30T12:00:00+00:00",
            ),
        ],
        competitive_gaps=[
            CompetitiveGapItem(
                gap_title="Async Enterprise Reporting",
                description="RivalFlow advertises async background exports for large datasets.",
                evidence_ref=url,
                confidence_note="Confirmed in dated public pricing snapshot.",
            )
        ],
        limitations=[
            "Based strictly on publicly accessible pages fetched on 2026-11-30."
        ],
    )


def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    store: InMemoryCompetitorStore,
    provider: _FakeResearchProvider | None = None,
    model_adapter: _FakeMarketModelAdapter | None = None,
) -> TestClient:
    app = create_app()
    user_map = {
        "admin": USER_ADMIN,
        "pm": USER_PM,
        "analyst": USER_ANALYST,
        "viewer": USER_VIEWER,
    }
    uid = user_map[role]

    def _override_member() -> WorkspaceAuthContext:
        return WorkspaceAuthContext(
            user=AuthenticatedUser(user_id=uid, email=f"{role}@productpulse.local"),
            workspace_id=workspace_id,
            role=role,
        )

    app.dependency_overrides[require_workspace_member] = _override_member
    app.dependency_overrides[get_competitor_store] = lambda: store
    if provider is not None:
        app.dependency_overrides[get_market_research_provider] = lambda: provider
    if model_adapter is not None:
        app.dependency_overrides[get_model_adapter] = lambda: model_adapter
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. SSRF & Public HTTPS URL Validation Guardrails
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com",
        "file:///etc/passwd",
        "https://localhost/admin",
        "https://127.0.0.1/internal",
        "https://10.0.0.1/secret",
        "https://169.254.169.254/latest/meta-data/",
        "https://192.168.1.1/router",
        "https://user:pass@example.com/pricing",
        "https://service.local/api",
        "https://[::1]/loopback",
    ],
)
def test_ssrf_url_guardrail_blocks_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(InvalidResearchUrlError):
        validate_public_https_url(bad_url)


def test_ssrf_url_guardrail_accepts_valid_public_https() -> None:
    assert validate_public_https_url("https://posthog.com/pricing") == "https://posthog.com/pricing"


# ---------------------------------------------------------------------------
# 2. Provider Selection & Fallback (Firecrawl vs Public HTTP)
# ---------------------------------------------------------------------------
def test_provider_selection_and_extraction() -> None:
    fc = select_market_research_provider(firecrawl_api_key="fc-test-key")
    assert isinstance(fc, FirecrawlResearchProvider)

    pub = select_market_research_provider(firecrawl_api_key="")
    assert isinstance(pub, PublicHttpResearchProvider)

    # Verify Firecrawl provider calls /v1/scrape without workspace data
    def _fc_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.firecrawl.dev/v1/scrape"
        assert request.headers.get("Authorization") == "Bearer fc-test-key"
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "# RivalFlow\nEnterprise plan $49/seat.",
                    "metadata": {"title": "RivalFlow Pricing", "statusCode": 200},
                },
            },
        )

    fc_client = httpx.Client(transport=httpx.MockTransport(_fc_handler))
    fc_provider = FirecrawlResearchProvider(api_key="fc-test-key", http_client=fc_client)
    fc_snap = fc_provider.fetch_url("https://rivalflow.example.com/pricing")
    assert fc_snap.provider == "firecrawl"
    assert fc_snap.source_url == "https://rivalflow.example.com/pricing"
    assert "Enterprise plan $49/seat" in fc_snap.extracted_text
    assert fc_snap.fetched_at.tzinfo is not None

    # Verify Public HTTP fallback strips scripts/styles and extracts clean text
    html_body = (
        "<html><head><title>RivalFlow Docs</title>"
        "<style>body { color: red; }</style></head>"
        "<body><script>alert('xss')</script><h1>Async Exports</h1><p>Available on Enterprise.</p></body></html>"
    )

    def _pub_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html_body, headers={"content-type": "text/html"})

    pub_client = httpx.Client(transport=httpx.MockTransport(_pub_handler))
    pub_provider = PublicHttpResearchProvider(http_client=pub_client)
    pub_snap = pub_provider.fetch_url("https://rivalflow.example.com/docs")
    assert pub_snap.provider == "public_http"
    assert pub_snap.title == "RivalFlow Docs"
    assert "Async Exports" in pub_snap.extracted_text
    assert "alert('xss')" not in pub_snap.extracted_text
    assert "color: red" not in pub_snap.extracted_text


# ---------------------------------------------------------------------------
# 3. Market Intelligence Agent (Offline with Fake Model Adapter)
# ---------------------------------------------------------------------------
def test_market_intelligence_agent_structured_output() -> None:
    url = "https://rivalflow.example.com/pricing"
    fake_adapter = _FakeMarketModelAdapter(_sample_analysis_output(url))
    snap = MarketResearchSnapshot(
        source_url=url,
        provider="public_http",
        title="RivalFlow Pricing",
        extracted_text="Async Export Jobs included on Enterprise ($49/seat/mo).",
        http_status=200,
        fetched_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
    )

    result = analyze_competitor_snapshots(
        competitor_name="RivalFlow",
        website_url="https://rivalflow.example.com",
        snapshots=[snap],
        model_adapter=fake_adapter,
    )
    assert "2026-11-30" in result.pricing_summary
    statuses = {cell.status for cell in result.feature_matrix}
    assert statuses == {"confirmed", "unavailable", "unsupported", "uncertain"}
    assert len(result.competitive_gaps) == 1
    assert result.competitive_gaps[0].evidence_ref == url
    assert len(result.limitations) >= 1


# ---------------------------------------------------------------------------
# 4. Graph Integration (Optional 3rd Parallel market_agent Branch)
# ---------------------------------------------------------------------------
def test_investigation_graph_routes_competitive_queries_to_market_agent_only_when_relevant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryCompetitorStore()
    profile = store.create_profile(
        workspace_id=WS_A,
        created_by=USER_ADMIN,
        name="RivalFlow",
        website_url="https://rivalflow.example.com",
        pricing_url="https://rivalflow.example.com/pricing",
        docs_url=None,
        notes="Primary enterprise rival",
    )
    snap = store.add_snapshot(
        workspace_id=WS_A,
        competitor_id=profile.id,
        snapshot=MarketResearchSnapshot(
            source_url="https://rivalflow.example.com/pricing",
            provider="public_http",
            title="RivalFlow Pricing",
            extracted_text="Async exports at $49/seat.",
            http_status=200,
            fetched_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
        ),
    )
    store.save_analysis(
        workspace_id=WS_A,
        competitor_id=profile.id,
        analysis=_sample_analysis_output(snap.source_url),
        source_refs=[{"source_url": snap.source_url, "fetched_at": snap.fetched_at.isoformat(), "provider": snap.provider}],
    )

    # Stub governed analytics & hybrid rag tools so test runs 100% offline
    sample_metric = EvidenceItem(
        evidence_id="ev_churn_2026_11",
        source_type="governed_sql",
        source_ref="metric:monthly_churn:2026-11:enterprise",
        provenance="synthetic",
        metric="monthly_churn_rate",
        value=6.17,
        unit="percent",
        period="2026-11",
        segment="enterprise",
        dataset_version="taskflow_s01_v1",
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_monthly_churn_tool",
        lambda *args, **kwargs: ToolResult(tool_name="monthly_churn", status="ok", data=sample_metric, latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_mrr_tool",
        lambda *args, **kwargs: ToolResult(tool_name="mrr", status="ok", data=sample_metric, latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_segment_metrics_tool",
        lambda *args, **kwargs: ToolResult(tool_name="segment_metrics", status="ok", data=[sample_metric], latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_feedback_counts_tool",
        lambda *args, **kwargs: ToolResult(tool_name="feedback_counts", status="ok", data=sample_metric, latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_hybrid_search_tool",
        lambda *args, **kwargs: ToolResult(tool_name="hybrid_rag", status="ok", data=[], latency_ms=1.0),
    )

    class _GraphModelAdapter:
        def __init__(self, plan: SupervisorPlan) -> None:
            self._plan = plan

        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            if pydantic_schema is SupervisorPlan:
                return _FakeRunnable(self._plan)
            return _FakeRunnable(
                InvestigationSynthesis(
                    executive_summary="Synthetic TaskFlow metrics alongside dated public competitor data.",
                    key_findings=["Observed enterprise churn at 6.17% in synthetic data."],
                    hypotheses=["Export reliability may be a competitive gap."],
                    recommended_actions=["Review async export roadmap."],
                    cited_evidence_ids=["ev_churn_2026_11"],
                    limitations=["Observational data only; correlation does not imply causation."],
                )
            )

    class _DummyEmbed:
        def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 1536 for _ in texts]

    # Case A: Competitive query invokes market_agent and merges dated external evidence
    comp_state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="How does RivalFlow compare on enterprise pricing and async exports?",
        model_adapter=_GraphModelAdapter(
            SupervisorPlan(
                intent="competitive_analysis",
                route="both",
                include_market=True,
                analytics_focus="enterprise churn",
                feedback_query="async exports",
            )
        ),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        competitor_store=store,
    )
    assert "market_agent" in comp_state["agents_executed"]
    market_items = [
        ev for ev in comp_state["merged_evidence"] if ev.get("source_type") == "market_research"
    ]
    assert len(market_items) >= 1
    assert market_items[0]["source_ref"] == "https://rivalflow.example.com/pricing"
    assert comp_state["outcome"] == "COMPLETED"

    # Case B: Non-competitive query does NOT invoke market_agent
    non_comp_state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="What was enterprise churn in November 2026?",
        model_adapter=_GraphModelAdapter(
            SupervisorPlan(
                intent="churn_lookup",
                route="analytics_only",
                include_market=False,
                analytics_focus="enterprise churn",
            )
        ),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        competitor_store=store,
    )
    assert "market_agent" not in non_comp_state["agents_executed"]
    assert non_comp_state["outcome"] == "COMPLETED"


# ---------------------------------------------------------------------------
# 5. FastAPI Routes: CRUD, Research, RBAC, SSRF 422, Cross-Workspace 404
# ---------------------------------------------------------------------------
def test_competitor_routes_rbac_ssrf_and_tenant_isolation() -> None:
    store = InMemoryCompetitorStore()
    provider = _FakeResearchProvider()
    model_adapter = _FakeMarketModelAdapter(_sample_analysis_output())

    # Unauthenticated returns 401
    unauth_client = TestClient(create_app())
    assert unauth_client.get(f"/api/v1/workspaces/{WS_A}/competitors").status_code == 401

    # Admin creates competitor profile
    admin_client = _build_client(
        role="admin",
        workspace_id=WS_A,
        store=store,
        provider=provider,
        model_adapter=model_adapter,
    )

    # SSRF URL rejected with 422
    bad_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/competitors",
        json={
            "name": "InternalHost",
            "website_url": "http://169.254.169.254/latest/meta-data/",
        },
    )
    assert bad_resp.status_code == 422

    create_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/competitors",
        json={
            "name": "RivalFlow",
            "website_url": "https://rivalflow.example.com",
            "pricing_url": "https://rivalflow.example.com/pricing",
            "notes": "Enterprise workflow competitor",
        },
    )
    assert create_resp.status_code == 201
    comp_id = create_resp.json()["id"]

    # PM triggers live research & analysis
    pm_client = _build_client(
        role="pm",
        workspace_id=WS_A,
        store=store,
        provider=provider,
        model_adapter=model_adapter,
    )
    research_resp = pm_client.post(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}/research")
    assert research_resp.status_code == 200
    detail = research_resp.json()
    assert len(detail["snapshots"]) == 2
    assert detail["latest_analysis"] is not None
    assert len(detail["latest_analysis"]["feature_matrix"]) == 4

    # Analyst & Viewer can GET, but receive 403 on mutations
    for ro_role in ("analyst", "viewer"):
        ro_client = _build_client(
            role=ro_role,  # type: ignore[arg-type]
            workspace_id=WS_A,
            store=store,
            provider=provider,
            model_adapter=model_adapter,
        )
        assert ro_client.get(f"/api/v1/workspaces/{WS_A}/competitors").status_code == 200
        assert ro_client.get(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}").status_code == 200
        for bad_call in (
            ro_client.post(
                f"/api/v1/workspaces/{WS_A}/competitors",
                json={"name": "X", "website_url": "https://example.com"},
            ),
            ro_client.post(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}/research"),
            ro_client.delete(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}"),
        ):
            assert bad_call.status_code == 403
            assert bad_call.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    # Cross-workspace isolation returns 404 COMPETITOR_NOT_FOUND
    other_ws_client = _build_client(
        role="admin",
        workspace_id=WS_B,
        store=store,
        provider=provider,
        model_adapter=model_adapter,
    )
    cross_resp = other_ws_client.get(f"/api/v1/workspaces/{WS_B}/competitors/{comp_id}")
    assert cross_resp.status_code == 404
    assert cross_resp.json()["detail"]["code"] == "COMPETITOR_NOT_FOUND"

    # Admin deletes competitor profile
    del_resp = admin_client.delete(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}")
    assert del_resp.status_code == 204
    assert admin_client.get(f"/api/v1/workspaces/{WS_A}/competitors/{comp_id}").status_code == 404
