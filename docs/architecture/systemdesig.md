## **4.1. Supported execution modes** 

We will preserve three comparable execution architectures for evaluation. 

|**Mode**|**Architecture**|**Purpose**|
|---|---|---|
|Single agent|One LLM agent with access to<br>approved tools|Establish baseline performance|
|Fixed AI workflow|Predetermined sequence of AI and<br>deterministic steps|Measure the value of workflow<br>decomposition|
|Multi-agent|Supervisor with dynamically<br>selected specialists|Measure the value of agentic<br>orchestration|



All three modes should share the same underlying data services, tools, permissions and evaluation datasets. 

#### **Mode A — Single agent** 



<!-- Start of picture text -->
Single agent Validated result<br><!-- End of picture text -->

#### **Mode B — Fixed AI workflow** 



#### **Mode C — Dynamic multi-agent system** 



<!-- Start of picture text -->
1<br>1<br>1<br>Feedback agent Analytics agent<br>1<br>1<br>Synthesis and critic ---------<br>Validated result<br><!-- End of picture text -->

The application should ultimately select the simplest architecture that satisfies the user’s task, rather than forcing every request through the full multi-agent graph. 

## **4.2. Complete agent orchestration graph** 

The main LangGraph StateGraph will consist of deterministic validation nodes, intelligent routing nodes, specialist agents, evaluation nodes and conditional termination paths. 



<!-- Start of picture text -->
—— — =——!<br>|I<br>=<br>|<br>1 |<br>es —<br>| ——<br>|<br>| Poyshee<br>L z— J<br>mo) pein peat<br>L J<br>(remediate<br>|<br>tome)<br><!-- End of picture text -->

All terminal paths must have an explicit outcome. An investigation cannot remain indefinitely in a running state merely because an agent failed or returned invalid output. 

## **4.3. LangGraph node specification** 

|**Node**|**Type**|**Main responsibility**|
|---|---|---|
|`validate_request`|Deterministic|Validate input and authorization<br>context|
|`reserve_budget`|Deterministic|Reserve investigation execution<br>budget|
|`supervisor`|LLM|Classify intent and generate plan|
|`dispatch_workers`|Deterministic|Dispatch authorized specialist tasks|
|`feedback_agent`|LLM + tools|Investigate customer feedback|
|`analytics_agent`|LLM + tools|Investigate product metrics|
|`market_agent`|LLM + tools|Investigate competitor information|
|`merge_evidence`|Deterministic|Combine and deduplicate evidence<br>references|
|`opportunity_agent`|LLM|Synthesize evidence and<br>hypotheses|
|`calculate_rice`|Deterministic|Calculate prioritization scores|
|`critic_agent`|LLM + rules|Identify unsupported findings|
|`route_revision`|Deterministic|Decide whether additional work is<br>permitted|
|`artifact_agent`|LLM|Generate product documentation|
|`validate_output`|Deterministic + checks|Validate schema, completeness and<br>citations|
|`approval_interrupt`|Human-in-the-loop|Pause for a specific approval|
|`execute_action`|Deterministic tool execution|Perform an authorized action|
|`finalize_run`|Deterministic|Persist outcome and reconcile<br>usage|



Infrastructure failures outside these nodes must also be handled by the investigation service. A graphlevel finalize node alone cannot guarantee that a terminated process records its outcome. 

## **4.4. Detailed agent contracts** 

#### **Supervisor agent** 

**1** 

**Input:** User query, workspace capabilities, available data, execution limits 

**Tools:** Metric catalogue, workspace metadata, agent registry 

**Output:** Typed investigation plan, selected workers and task dependencies 

_Boundary: Cannot grant permissions, execute external writes or expand its own budget._ 

**Customer feedback agent** 

**2** 

**Input:** Feedback investigation task, time range and approved customer filters 

**Tools:** Hybrid retrieval, feedback themes, ticket counts and sentiment summaries 

**Output:** Customer pain points, affected segments, record counts and evidence IDs 

_Boundary: Cannot invent feedback, infer unavailable customer reach or access other workspaces._ 

**Product analytics agent** 

**3** 

**Input:** Analytics task, metric definitions, authorized scope 

**Tools:** Churn, retention, MRR, activation, adoption and approved analytical queries 

**Output:** Metric results, units, time periods, query references and interpretations 

_Boundary: No database mutations, arbitrary SQL execution or unsupported causal claims._ 

**Market intelligence agent** 

**4** 

**Input:** Research task, competitors and approved search scope 

**Tools:** Firecrawl search/extraction, cached research and competitor profiles 

**Output:** Feature comparisons, dated sources and competitive findings 

_Boundary: No transmission of confidential customer data to external search services._ 

#### **Opportunity discovery agent** 

**5** 

**Input:** Validated customer, analytics and market evidence 

**Tools:** Evidence lookup, opportunity templates and hypothesis generation 

**Output:** Customer problems, opportunities, impact hypotheses and limitations 

_Boundary: Cannot present estimates as measured facts or silently discard contradictory evidence._ 

#### **Critic and evaluation agent** 

**6** 

**Input:** Draft conclusions, evidence references and evaluation rubric 

**Tools:** Evidence validation, contradiction detection and quality assessment 

**Output:** Review result, unsupported claims, missing evidence and proposed revisions 

_Boundary: Cannot authorize actions or override deterministic security policies._ 

**Product artifact agent** 

**7** 

**Input:** Selected opportunity, evidence and artifact template 

**Tools:** PRD, user story and experiment-plan templates 

**Output:** Versioned draft product artifacts with evidence references 

_Boundary: Can prepare drafts but cannot publish external changes without authorization._ 

The critic agent is a quality-improvement mechanism, not an infallible fact checker. Critical numerical and security checks must remain deterministic. 

## **4.5. Agent routing matrix** 

|**User intent**|**Required execution path**|
|---|---|
|Customer feedback question|Supervisor → Feedback → Validation|



|**User intent**|**Required execution path**|
|---|---|
|Product metric question|Supervisor → Analytics → Validation|
|Competitor question|Supervisor → Market → Validation|
|Churn investigation|Supervisor → Feedback + Analytics → Synthesis →<br>Critic|
|Roadmap prioritization|Supervisor → Relevant specialists → Opportunity →<br>RICE → Critic|
|PRD generation|Supervisor → Artifact → Validation|
|Unsupported question|Clarification or abstention|
|External execution|Policy check → Approval → Execution|
|Follow-up question|Supervisor → Authorized previous evidence +<br>additional tools|



### **Interactive routing illustration** 

#### **ProductPulse routing simulator** 

**Expected result:** Cross-source churn investigation with hypotheses and citations. 

_Highlighted nodes represent the proposed route. This is a design simulator, not a running agent._ 

## **4.6. Shared state design** 

The shared state is the central communication contract between agents. 

Do not store the entire customer dataset or full external webpages inside the graph state. Store structured summaries and references to durable evidence records. 

The following is a proposed Python state interface. 

```
from typing import Annotated, Literal, TypedDict
class EvidenceRef(TypedDict):
    evidence_id: str
    source_type: str
    dataset_version: str
class WorkerResult(TypedDict):
    task_id: str
    agent_name: str
    status: Literal["success", "partial", "failed"]
    evidence_ids: list[str]
    findings: list[str]
class InvestigationState(TypedDict, total=False):
    investigation_id: str
    workspace_id: str
    query: str
    graph_version: str
```

```
    dataset_version: str
    intent: str
    execution_mode: str
    investigation_plan: list[dict]
    selected_agents: list[str]
    worker_results: Annotated[
        dict[str, WorkerResult],
        merge_worker_results
    ]
    evidence: Annotated[
        dict[str, EvidenceRef],
        merge_evidence_by_id
    ]
    opportunities: list[dict]
    prioritization_results: list[dict]
    critique: dict
    revision_count: int
    proposed_action_id: str
    approval_id: str
    result_id: str
    outcome: str
```

The reducer functions are design placeholders and must be implemented and tested. 

Parallel agents should update separate task-keyed outputs. Evidence reducers must deduplicate records by stable identifiers, and only the coordinator should modify planning fields. 

Authentication tokens, API keys and unrestricted database connection objects must never be serialized into graph checkpoints. Effective permissions and spending limits should be enforced independently of agent-generated state. 

## **4.7. LangGraph state versus application state** 

|**State type**|**Authoritative storage**|
|---|---|
|Investigation progress|PostgreSQL investigation records|
|Graph execution state|LangGraph checkpoints|
|Business metrics and evidence|PostgreSQL|
|Conversation history|PostgreSQL|
|Agent event history|PostgreSQL run events|
|Human approval|Approval records|
|LLM usage and budget|Usage ledger|
|Operational tracing|Langfuse|
|Temporary browser state|React/TanStack Query|



LangGraph distinguishes thread-scoped checkpoint persistence from cross-thread memory. (docs.langchain.com) 

For ProductPulse, persistent long-term agent memory is optional. Explicit investigation history and versioned business evidence are more important. 

Each investigation receives a server-generated thread ID. Every resume operation must verify its workspace ownership and current authorization. 

# **Part 5 — Tool design and execution contracts** 

Agents should interact with the system exclusively through registered, validated tools. 

## **5.1. Tool catalogue** 

|**Tool**|**Assigned agent**|**Function**|
|---|---|---|
|`search_customer_feedback`|Feedback|Hybrid search of authorized<br>feedback|
|`get_feedback_themes`|Feedback|Retrieve feedback clusters|
|`get_feedback_counts`|Feedback|Count distinct records and affected<br>accounts|
|`get_feature_requests`|Feedback|Retrieve feature requests|
|`get_customer_sentiment`|Feedback|Return sentiment summaries|
|`get_monthly_churn`|Analytics|Calculate monthly logo churn|
|`get_revenue_churn`|Analytics|Calculate revenue churn|
|`get_mrr`|Analytics|Calculate recurring revenue|
|`get_retention_cohorts`|Analytics|Calculate cohort retention|
|`get_feature_adoption`|Analytics|Calculate feature adoption|
|`get_onboarding_funnel`|Analytics|Calculate funnel conversion|
|`get_segment_metrics`|Analytics|Compare customer segments|
|`get_release_history`|Analytics|Retrieve version and release history|
|`search_competitor_sources`|Market|Search approved public sources|
|`extract_competitor_page`|Market|Extract content from a validated<br>URL|
|`get_competitor_features`|Market|Return stored competitor feature<br>records|
|`get_evidence`|Opportunity/Critic/Artifact|Retrieve authorized evidence|
|`check_source_references`|Critic|Validate evidence references|
|`get_artifact_template`|Artifact|Retrieve versioned PM templates|
|`calculate_rice`|Deterministic node|Calculate prioritization|



|**Tool**|**Assigned agent**|**Function**|
|---|---|---|
|`create_github_issue`|Controlled execution|Create explicitly approved issue|
|`create_jira_ticket`|Controlled execution|Create explicitly approved Jira ticket|



The final two tools must remain inaccessible to ordinary specialist agents. Only the controlled execution service should invoke them. 

## **5.2. Standard tool contract** 

Every tool should define its input schema, output schema, execution permission, timeout, retry policy and side-effect classification. 

Example: Monthly churn tool. 

```
{
  "tool_name": "get_monthly_churn",
  "version": "1.0",
  "input": {
    "start_month": "2026-06",
    "end_month": "2026-11",
    "customer_segment": "enterprise"
  },
  "permissions": {
    "operation": "read",
    "resource": "subscription_metrics"
  },
  "side_effect": false,
  "timeout_seconds": 5,
  "output_schema": "MonthlyChurnResult"
}
```

The workspace ID and authenticated identity must be obtained from trusted server context, not supplied by the LLM as arbitrary tool arguments. 

## **5.3. Standardized evidence output** 

All specialists should produce evidence in a common format so downstream agents can reliably consume it. 

```
{
  "evidence_id": "ev_001",
  "source_type": "product_analytics",
  "source_ref": "metric_run_028",
  "dataset_version": "taskflow_v1",
  "provenance": "synthetic",
  "metric": "monthly_logo_churn",
  "value": 6.2,
  "unit": "percent",
  "period": "2026-11",
  "segment": "enterprise",
  "calculation_version": "1.0",
  "limitations": [
```

```
    "Simulated dataset",
    "Observational evidence only"
  ]
}
```

A customer feedback evidence record would contain an authorized ticket reference and relevant excerpt. A competitor evidence record would contain a source URL, fetch timestamp and source snapshot reference. 

This common evidence format is essential for traceable multi-agent collaboration. 

# **Part 6 — End-to-end sequence diagrams** 

## **6.1. Complex multi-agent investigation** 

Consider the question: 

_Why has enterprise customer churn increased, and what should we prioritize?_ 



<!-- Start of picture text -->
User Nenys fos Posies tangeraph ‘openoute fcr<br>Sit busines question Cee mvsigaton etyembedreserve budget<br>Peistnesgation<br>Investigation creed 10<br>ove graph<br>Gerarateiesigation<br>plan<br>J ake pln |<br>ow hee sigan<br>Review authorized feta<br>eect approved merits tina messin<br>‘hu nd retention<br>mets<br>eee compete sores<br>sjesce nds feral evidence<br>Operate<br>Cale RICE arrvew-| evidence |<br>ite eahaton<br>fe emeetan ct<br>Feel ret<br>play econmendons ‘idence tached report<br>ser Noni fsa Poses Langsiaph penouter crt<br><!-- End of picture text -->

Agent status events are emitted throughout execution, not only after completion. 

## **6.2. Human approval and external execution** 



<!-- Start of picture text -->
Product Manager Nests Fase PostgreSQL LangGraph tbo ia<br>‘Save immutable proposed action<br>“Wiger appconalinterupt<br>-<br>erst checkpoint<br>Avproval required<br>Display proposed action<br>‘Approve specif action<br>Submit approval decision<br>‘Check current permissions and action version<br>_ err Record approval<br>Aeprovalecorded<br>Resume approved investigation<br>pr —EOEOr——E——ecvvrEResume same graph thread<br>Revalidte approval and reserve actin<br>EE——E~Err—r—<—~—”—v<br>Execute approved request<br>femal sue 1D<br>Persist execution outcome<br>————eovrv<br>Execution completed<br>Product Manager Next Fase FesgreSQ LangGraph tb oa<br><!-- End of picture text -->

LangGraph interrupts support checkpointed pause and resume. Code inside an interrupted node may execute again when resumed, so external side effects must be separated from the approval node or made idempotent. (docs.langchain.com) 

An approval must not be transferable to a modified payload. If the user edits the proposed Jira ticket, the revised payload becomes a new approval version. 

## **6.3. Investigation lifecycle and state transitions** 



<!-- Start of picture text -->
CREATED<br>po<br>1I<br>1I<br>1!<br>'1<br>‘ I<br>; 1<br>||  WAITING_INPUT| WAITING_APPROVAL INTERRUPTED<br>I ' I I<br>‘ ' Authorized resume<br>‘ ----------3:<br>'<br>COMPLETED stu]<br>1<br>1<br>CANCELLED<br><!-- End of picture text -->

_Logical lifecycle. Cancellation and interruption may occur at different points; terminal states cannot be resumed without creating a new authorized run._ 

The investigation service is responsible for valid state transitions. 

||**State**|**Meaning**|
|---|---|---|
|`CREATED`||Request persisted but execution has not started|
|`RUNNING`||A valid execution lease is held|
|`WAITING_INPUT`||User clarification is required|



|**State**|**Meaning**|
|---|---|
|`WAITING_APPROVAL`|A specific proposed action requires review|
|`INTERRUPTED`|Execution stopped but a recoverable checkpoint may<br>exist|
|`COMPLETED`|Requested outcome validated and persisted|
|`PARTIAL`|Some useful findings are available, but the<br>investigation is incomplete|
|`FAILED`|Execution could not safely produce a usable result|
|`CANCELLED`|Execution cancelled or stopped by policy|



Use atomic database transitions and an execution lease to prevent simultaneous attempts from running the same investigation. A worker or request that loses its lease must not be allowed to persist stale results or perform external writes. 

# **Part 7 — Detailed database design** 

## **7.1. Database domain architecture** 

The PostgreSQL database should be divided logically into six domains. 

|**Domain**|**Contains**|
|---|---|
|Identity and tenancy|Organizations, users, workspace memberships|
|Business intelligence|Customers, feedback, subscriptions, usage events|
|Knowledge and retrieval|Documents, embeddings, competitor sources|
|AI execution|Investigations, tasks, runs, events, checkpoints|
|Product decisions|Evidence, opportunities, scores, recommendations,<br>artifacts|
|Governance and evaluation|Approvals, audit events, budgets, evaluations|



These are logical domains within PostgreSQL, not six separately hosted databases. 

## **7.2. Core entity relationship diagram** 



<!-- Start of picture text -->
lo. 1.<br>AR A i A<br>Toit=—1 to oor<br>ig aes j. °z,& as as<br>a os<br>a. ads<br>A A<br><!-- End of picture text -->

This is the core logical ER model. Additional supporting tables are specified below. 

## **7.3. Proposed database table catalogue** 

### **Identity and tenancy** 

|**Table**|**Key fields**|
|---|---|
|`organizations`|id, name, status, created_at|
|`profiles`|user_id, display_name|
|`workspaces`|id, organization_id, name, workspace_type|
|`workspace_memberships`|workspace_id, user_id, role, status|
|`workspace_settings`|workspace_id, configuration, version|
|`workspace_budgets`|workspace_id, limit, reserved_amount,<br>consumed_amount|



### **Business data** 

||**Table**|**Key fields**|
|---|---|---|
|`customers`||id, workspace_id, segment, signup_date, status|
|`product_users`||id, workspace_id, customer_id, joined_at|



|**Table**|**Key fields**|
|---|---|
|`subscriptions`|id, customer_id, plan, recurring_amount, currency|
|`subscription_events`|subscription_id, effective_at, event_type, amount|
|`features`|id, workspace_id, feature_name|
|`usage_events`|id, product_user_id, feature_id, event_type,<br>occurred_at|
|`support_tickets`|id, customer_id, source_id, category, text, created_at|
|`customer_feedback`|id, customer_id, feedback_type, text, sentiment|
|`feedback_clusters`|id, workspace_id, label, model_version|
|`feedback_cluster_members`|cluster_id, feedback_id|
|`feature_requests`|id, workspace_id, customer_id, description|
|`customer_interviews`|id, customer_id, transcript_ref|
|`nps_responses`|id, customer_id, score, response_date|
|`product_releases`|id, workspace_id, version, released_at|
|`experiments`|id, workspace_id, hypothesis, status|



### **Data ingestion and retrieval** 

|**Table**|**Key fields**|
|---|---|
|`data_sources`|id, workspace_id, source_type, configuration_ref|
|`dataset_versions`|id, workspace_id, version, provenance|
|`ingestion_jobs`|id, source_id, status, imported_count, error_count|
|`source_records`|id, source_id, external_id, fetched_at, content_hash|
|`documents`|id, source_record_id, title, storage_path|
|`document_chunks`|id, document_id, content, embedding, search_vector|
|`competitors`|id, workspace_id, name, website|
|`competitor_features`|id, competitor_id, feature, source_record_id|



### **AI investigation and execution** 

|**Table**|**Key fields**|
|---|---|
|`investigations`|id, workspace_id, created_by, query, status, mode|
|`investigation_tasks`|id, investigation_id, agent_type, task_spec, status|
|`agent_runs`|id, task_id, model_id, status, latency, attempt|
|`tool_calls`|id, agent_run_id, tool_name, status, result_ref|
|`model_calls`|id, agent_run_id, provider, model_id, tokens, cost|
|`run_events`|investigation_id, sequence, event_type, event_payload|



|**Table**|**Key fields**|
|---|---|
|`execution_leases`|investigation_id, owner, lease_version, expires_at|
|`investigation_results`|id, investigation_id, result_version, content|



LangGraph’s own checkpoint tables should be managed separately using the checkpointer’s supported setup and migration process. 

### **Product intelligence and decisions** 

|**Table**|**Key fields**|
|---|---|
|`metric_runs`|id, metric_name, definition_version, parameters, result|
|`evidence`|id, workspace_id, investigation_id, source_ref,<br>provenance|
|`opportunities`|id, investigation_id, problem_statement, status|
|`opportunity_evidence`|opportunity_id, evidence_id, relation_type|
|`prioritization_scores`|opportunity_id, reach, impact, confidence, effort, score|
|`recommendations`|id, opportunity_id, content, limitations, status|
|`product_artifacts`|id, recommendation_id, artifact_type, version, content|
|`proposed_actions`|id, workspace_id, target, payload_hash, payload,<br>version|
|`approvals`|id, action_id, approved_by, decision, decided_at|
|`action_executions`|id, action_id, idempotency_key, status, external_id|



### **Governance and evaluation** 

|**Table**|**Key fields**|
|---|---|
|`audit_events`|id, workspace_id, actor_id, action, resource, timestamp|
|`guardrail_events`|id, investigation_id, policy_id, result|
|`usage_ledger`|id, workspace_id, model_call_id, cost, usage_type|
|`prompt_versions`|id, agent_type, version, content_hash|
|`evaluation_cases`|id, dataset_version, question, expected_result|
|`evaluation_runs`|id, architecture_mode, model_config, status|
|`evaluation_results`|evaluation_run_id, case_id, scores, latency, cost|



The complete platform has approximately 50 application tables in this proposed design. Do not create all of them during the first sprint. Implement tables in accordance with the release scope. 

## **7.4. Representative logical SQL schema** 

The following illustrates the required tenancy and lifecycle constraints for investigations. 

```
CREATE TABLE investigations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id UUID NOT NULL
        REFERENCES workspaces(id),
    created_by UUID NOT NULL
        REFERENCES auth.users(id),
    thread_id UUID NOT NULL UNIQUE,
    query TEXT NOT NULL,
    execution_mode TEXT NOT NULL
        CHECK (execution_mode IN (
            'single_agent',
            'fixed_workflow',
            'multi_agent'
        )),
    status TEXT NOT NULL DEFAULT 'CREATED'
        CHECK (status IN (
            'CREATED',
            'RUNNING',
            'WAITING_INPUT',
            'WAITING_APPROVAL',
            'INTERRUPTED',
            'COMPLETED',
            'PARTIAL',
            'FAILED',
            'CANCELLED'
        )),
    graph_version TEXT NOT NULL,
    dataset_version_id UUID NOT NULL,
    revision_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    UNIQUE (workspace_id, id),
    FOREIGN KEY (workspace_id, dataset_version_id)
        REFERENCES dataset_versions(workspace_id, id)
);
```

The referenced `dataset_versions` table must provide a corresponding composite unique key. This SQL is illustrative, not a standalone migration. 

Composite workspace-aware foreign keys should also protect relationships such as investigation-toevidence and recommendation-to-opportunity. This prevents accidental linking of records belonging to different tenants. 

### **Index design** 

|**Access pattern**|**Proposed index**|
|---|---|
|Workspace investigation history|workspace_id + created_at|
|Active investigations|workspace_id + status|
|Customer event analytics|workspace_id + occurred_at|
|Subscription history|customer_id + effective_at|
|Ticket trends|workspace_id + created_at|
|Agent run lookup|investigation_id/task_id + status|
|SSE event replay|Unique investigation_id + sequence|
|External data deduplication|source_id + external_id|
|Keyword retrieval|GIN index on search vector|
|Semantic retrieval|HNSW index when justified by retrieval benchmark|



Store timestamps in UTC and apply workspace-specific timezone rules when calculating business metrics. 

Use decimal/numeric fields rather than floating-point values for financial amounts and cost accounting. 

# **Part 8 — Data ingestion and retrieval system design** 

## **8.1. Data ingestion pipeline** 



<!-- Start of picture text -->
CSV upload or external<br>Authenticate and authorize<br>Create ingestion job<br>Store raw source snapshot<br>Validate file and schema<br>Valid records?<br>|<br>Quarantine invalid records Load relational tables<br>‘Text processing and metadata<br>Generate embeddings<br>Store vectors and full-text index<br>Publish dataset version<br>J<br>Data quality_<br><!-- End of picture text -->

The latest successfully published dataset should remain available even when a new ingestion attempt fails. 

Large imports should use resumable batches. During the bounded-execution MVP, dataset generation and bulk seeding can run through controlled administrative scripts rather than a public HTTP request. 

## **8.2. Synthetic data design** 

The synthetic workspace will contain the fictional TaskFlow SaaS business. 

Create scenario manifests that define how data is generated. 

|**Scenario**|**Ground-truth business pattern**|
|---|---|
|S01|Release-related performance degradation|
|S02|Onboarding funnel bottleneck|
|S03|Enterprise integration demand|
|S04|Price-sensitive customer churn|
|S05|Low adoption of an expensive feature|
|S06|Duplicate feedback distorting demand|
|S07|Misleading correlation|
|S08|Conflicting quantitative and qualitative evidence|
|S09|Missing customer records|
|S10|Revenue concentration among enterprise accounts|



Each scenario should have a random seed, generator version, date range, business assumptions and expected analytical outcomes. 

Store the ground-truth answers in evaluation fixtures, not in agent-accessible production data. This prevents the benchmark from inadvertently leaking the expected answers into the agent’s context. 

## **8.3. Hybrid RAG design** 



<!-- Start of picture text -->
Feedback retrieval query<br>Authorization and dataset filters<br>Vector retrieval Keyword retrieval<br>Query embedding + pgvector PostgreSQL FTS<br>Reciprocal Rank Fusion<br>Deduplicate and select evidence<br>Recheck source authorization<br>Return evidence IDs and excerpts<br><!-- End of picture text -->

The RRF score for an evidence item is: 



Where _ri_ ( _d_ ) is the document’s rank in retrieval method , and  is a smoothing constant. An item absent _i k_ from a ranking contributes zero for that ranking. 

|**Retrieval parameter**<br>Vector retrieval candidate count|**Proposed starting configuration**<br>30|
|---|---|



|**Retrieval parameter**|**Proposed starting configuration**|
|---|---|
|Keyword retrieval candidate count|30|
|RRF smoothing constant|60|
|Final evidence items|Up to 8–12, subject to token budget|
|Chunk length for long documents|Approximately 400–800 tokens|
|Chunk overlap|Approximately 50–100 tokens|
|Short support tickets|Preserve whole record where practical|
|Metadata filtering|Workspace, dataset version, source, date and segment|
|Reranking|Deferred until benchmark demonstrates benefit|



These parameters are starting hypotheses, not finalized retrieval settings. 

### **Important analytics limitation** 

The top 10 retrieved complaints do not establish the total number of customers affected by a problem. 

Use hybrid RAG to discover and illustrate themes. Use SQL or validated classification aggregates to calculate complaint frequency, affected customer counts and trends. 

This separation prevents a common error in analytics-oriented RAG products. 

# **Part 9 — Product analytics and prioritization design** 

## **9.1. Governed metric catalogue** 

Before implementing the analytics agent, standardize the definition of every business metric. 

|**Metric**|**Definition**|
|---|---|
|MRR|Monthly-normalized recurring subscription revenue|
|ARR|MRR × 12, when annualizing current recurring revenue|
|Logo churn|Opening-period customers lost ÷ opening-period active<br>customers|
|Customer retention|Opening-period customers retained ÷ opening-period<br>customers|
|Gross revenue churn|Recurring revenue lost through churn and contraction ÷<br>opening MRR|
|Net revenue retention|Opening MRR adjusted for expansion, contraction and<br>churn ÷ opening MRR|
|Activation|Eligible new users completing the defined activation<br>event within the specified window|
|Feature adoption|Eligible users using a feature ÷ total eligible users|



||**Metric**|**Definition**|
|---|---|---|
|Conversion||Users completing the target stage ÷ eligible users|
|||entering the reference stage|
|NPS||Percentage of promoters minus percentage of<br>detractors|



Each metric definition should include its identifier, formula, grain, eligibility rules, time window, currency treatment, allowed filters and version. 

For example: 

Customers from opening cohort lost during month Logo churn = × 100 Active customers at beginning of month 

An agent should not invent its own formula when calculating churn. 

## **9.2. Governed natural-language analytics** 

For the MVP, use the LLM to select a metric tool and valid parameters rather than generating arbitrary SQL. 

#### **Example analytics execution** 

How has enterprise churn changed over the past six months? 



_Analytics agent selects the approved tool_ 



_PostgreSQL executes the metric calculation_ 



<!-- Start of picture text -->
6<br>5<br>|3x<br>Jun Jul Aug Sep Oct Nov<br>month<br><!-- End of picture text -->

||**month**||**Enterprise churn**|
|---|---|---|---|
|Jun||3.5||
|Jul||3.6||
|Aug||3.8||
|Sep||4.7||
|Oct||5.4||
|Nov||6.2||





<!-- Start of picture text -->
Vv<br><!-- End of picture text -->

_LLM interprets the validated metric result_ 

Enterprise churn increased from 3.5% to 6.2%, representing an increase of 2.7 percentage points. Additional investigation is required to identify plausible contributing factors. 

_Illustrative synthetic dataset and response._ 

Later, controlled text-to-SQL can be enabled for questions not covered by the metric catalogue. 

The advanced SQL path should include syntax-tree validation using SQLGlot, approved schemas and functions, parameter binding, read-only credentials, tenant isolation, statement timeouts and result limits. 

## **9.3. RICE scoring engine** 

The prioritization calculation is conventional business logic, not an LLM task. 



Where: 

- _R_ : Estimated reach within a common planning period. 

- _I_ : Impact on a consistent scoring scale. 

- _C_ : Confidence, expressed as a decimal between zero and one. 

- _E_ : Engineering effort in person-months. 

The system must reject negative values, zero effort and inconsistent units. Unknown reach or effort should be marked as requiring an estimate instead of silently inventing a score. 

#### **RICE engine — Interactive example** 

_Opportunity: Simplify customer onboarding_ 

Quarterly user reach · **** 

Impact 

Confidence · **85%** 

Effort (person-months) · **5** 

_Calculated RICE score_ 

### 2500 × 3 × 0.85 ÷ 5 

_These are hypothetical planning estimates, not verified customer reach or statistical confidence intervals._ 

The opportunity agent can recommend inputs with supporting evidence. The Product Manager can modify them. The prioritization service performs the calculation and maintains the input history. 

# **Part 10 — Detailed API design** 

## **10.1. API standards** 

All APIs will be versioned under: 

```
/api/v1/
```

API requests should use authenticated access, JSON schemas, consistent error codes, request correlation IDs and pagination where applicable. 

## **10.2. Workspace and data APIs** 

|**Method**|**Endpoint**|**Function**|
|---|---|---|
|GET|`/workspaces`|List authorized workspaces|
|POST|`/workspaces`|Create workspace|
|GET|`/workspaces/{id}`|Retrieve workspace details|



|**Method**|**Endpoint**|**Function**|
|---|---|---|
|GET|`/workspaces/{id}/members`|Retrieve authorized members|
|GET|`/workspaces/{id}/sources`|List data sources|
|POST|`/workspaces/{id}/uploads`|Initialize authorized file upload|
|POST|`/workspaces/{id}/ingestions`|Start bounded ingestion|
|GET|`/ingestions/{id}`|Retrieve ingestion status|
|POST|`/workspaces/{id}/integrations/github`|Configure GitHub source|



Large uploads should use controlled direct uploads to private object storage, rather than passing large files through the FastAPI function. 

## **10.3. AI investigation APIs** 

|**Method**|**Endpoint**|**Function**|
|---|---|---|
|POST|`/investigations`|Create investigation and return ID|
|POST|`/investigations/{id}/execute`|Execute bounded graph and stream<br>SSE|
|GET|`/investigations/{id}`|Retrieve current status|
|GET|`/investigations/{id}/events`|Retrieve or replay persisted events|
|GET|`/investigations/{id}/result`|Retrieve validated result|
|POST|`/investigations/{id}/cancel`|Request cancellation|
|POST|`/investigations/{id}/resume`|Resume authorized checkpoint|
|POST|`/investigations/{id}/follow-`<br>`up`|Create related investigation|
|GET|`/investigations/{id}/agents`|Retrieve agent execution<br>summaries|



The `execute` endpoint is intentionally separate from the `create` endpoint. It allows the bounded MVP to return an investigation ID before starting the potentially long-running streaming request. 

It does not imply that execution continues independently after the streaming request terminates. Durable background continuation requires the later queue-worker architecture. 

## **10.4. Business intelligence APIs** 

|**Method**|**Endpoint**|**Function**|
|---|---|---|
|GET|`/workspaces/{id}/metrics`|Retrieve metric dashboard|
|GET|`/workspaces/{id}/feedback`|Retrieve customer feedback|
|GET|`/workspaces/{id}/feedback/themes`|Retrieve feedback themes|
|GET|`/workspaces/{id}/competitors`|List competitors|



||**Method**|**Endpoint**|**Function**|
|---|---|---|---|
|GET||`/workspaces/{id}/opportunities`|Retrieve product opportunities|
|GET||`/opportunities/{id}`|Retrieve opportunity details|
|GET||`/opportunities/{id}/evidence`|Retrieve supporting evidence|
|POST||`/opportunities/{id}/scores`|Calculate and save RICE score|
|POST||`/opportunities/{id}/decisions`|Record PM decision|
|POST||`/opportunities/{id}/artifacts`|Create artifact-generation<br>investigation|
|GET||`/artifacts/{id}`|Retrieve artifact version|



## **10.5. Governance and evaluation APIs** 

|**Method**|**Endpoint**|**Function**|
|---|---|---|
|GET|`/approvals`|List pending authorized approvals|
|POST|`/actions/{id}/approvals`|Record approval or rejection|
|GET|`/actions/{id}`|Retrieve proposed action and status|
|GET|`/investigations/{id}/trace`|Retrieve sanitized execution trace|
|GET|`/workspaces/{id}/usage`|Retrieve usage and cost|
|GET|`/workspaces/{id}/audit`|Retrieve authorized audit events|
|POST|`/evaluations/runs`|Start controlled evaluation job|
|GET|`/evaluations/runs/{id}`|Retrieve evaluation results|



Expensive evaluation execution must be restricted to administrator or development environments. 

## **10.6. Sample API request and response** 

### **Create investigation** 

```
POST /api/v1/investigations
Authorization: Bearer <access_token>
Idempotency-Key: <client_generated_uuid>
Content-Type: application/json
```

```
{
  "workspace_id": "workspace_uuid",
  "query": "Why has enterprise customer churn increased?",
  "execution_mode": "multi_agent"
}
```

Response: `201 Created` . 

```
{
  "investigation_id": "investigation_uuid",
```

```
  "status": "CREATED",
  "execution_mode": "multi_agent",
  "links": {
    "execute": "/api/v1/investigations/investigation_uuid/execute",
    "status": "/api/v1/investigations/investigation_uuid"
  }
}
```

The server derives the dataset version, permitted model configuration and execution budget. It must not accept untrusted client requests to override those policies. 

### **Final investigation response** 

```
{
  "investigation_id": "investigation_uuid",
  "status": "COMPLETED",
  "answer": "Enterprise churn increased from 3.8% to 6.2%.",
  "findings": [
    {
      "claim": "Activation declined during the period.",
      "evidence_ids": ["ev_001", "ev_002"]
    }
  ],
  "opportunities": [
    {
      "opportunity_id": "opp_001",
      "title": "Simplify customer onboarding"
    }
  ],
  "limitations": [
    "Synthetic business dataset",
    "Causality has not been established"
  ],
  "evaluation": {
    "schema_valid": true,
    "source_references_valid": true
  },
  "execution_summary": {
    "agents_executed": 5,
    "duration_ms": 38400,
    "inference_cost_usd": 0.032
  }
}
```

All values are illustrative. The system must obtain actual cost, timing and evidence values from the relevant application services. 

## **10.7. SSE event protocol** 

The frontend receives typed events instead of trying to parse arbitrary agent output. 

```
id: 12
event: agent_completed
data: {"agent":"feedback","status":"success"}
```

```
id: 13
event: agent_started
data: {"agent":"opportunity"}
```

```
id: 14
event: validation_completed
data: {"status":"passed"}
id: 15
event: investigation_completed
data: {"result_id":"result_uuid"}
```

Each persisted event needs a sequence number, investigation ID, timestamp, event type and safe payload. 

When a connection is interrupted, the frontend can retrieve events after its last known sequence number and then query the investigation status. 

An important design decision is to stream **progress events rather than unvalidated final conclusions** . The final report becomes available only after successful completion and validation. 

## **10.8. Error-handling contract** 

```
{
  "error": {
    "code": "MODEL_GENERATION_INCOMPLETE",
    "message": "The investigation could not be completed.",
    "retryable": true,
    "investigation_id": "investigation_uuid",
    "request_id": "request_uuid"
  }
}
```

|**Error code**|**Expected behavior**|
|---|---|
|`AUTH_REQUIRED`|Request authentication|
|`WORKSPACE_ACCESS_DENIED`|Block access|
|`INVALID_INPUT`|Request corrected input|
|`BUDGET_EXCEEDED`|Stop additional inference|
|`MODEL_RATE_LIMITED`|Apply bounded backoff|
|`MODEL_GENERATION_INCOMPLETE`|Reject incomplete generation|
|`EVIDENCE_INSUFFICIENT`|Return limitations or partial findings|
|`TOOL_EXECUTION_FAILED`|Retry or use authorized fallback|
|`APPROVAL_REQUIRED`|Display approval request|
|`RUN_ALREADY_ACTIVE`|Reconnect to existing run|
|`INVESTIGATION_INTERRUPTED`|Offer authorized resume where supported|



Errors after SSE headers have been sent should be represented as typed error events and persisted run outcomes. They cannot reliably be communicated by changing an already-sent HTTP status code. 

# **Part 11 — Frontend detailed design** 

## **11.1. Navigation structure** 



<!-- Start of picture text -->
Or ductialse Product Overview.<br>TaskFlow workspace Synthetic SaaS demonstration<br>MRR Churn Activation<br>© Overview $180K 6.2% 42%<br>© AI Investigations<br>© Customer Intelligence Customer heen rend<br>©© ProductCompetitorsAnalytics _<br>© Opportunity Hub<br>© Roadmap<br>© Product Artifacts Top opportunities<br>© ineData Sources 1. Simplified onboarding ==<br>2. Performance improvements =——<br>© Agent Control Center 3. Third-party integrations a=»<br>e Al Evaluations<br>© Settingse Start an AI investigation<br>What would you like to understand about your product?<br><!-- End of picture text -->

_Proposed desktop application layout with fictional metrics._ 

## **11.2. Frontend route mapping** 

||**Screen**|**Proposed route**|
|---|---|---|
|Overview||`/workspace/[id]/overview`|



|**Screen**|**Proposed route**|
|---|---|
|AI investigations|`/workspace/[id]/investigations`|
|Investigation detail|`/workspace/[id]/investigations/[runId]`|
|Customer intelligence|`/workspace/[id]/customers`|
|Product analytics|`/workspace/[id]/analytics`|
|Competitors|`/workspace/[id]/competitors`|
|Opportunities|`/workspace/[id]/opportunities`|
|Roadmap|`/workspace/[id]/roadmap`|
|Product artifacts|`/workspace/[id]/artifacts`|
|Data sources|`/workspace/[id]/sources`|
|Agent control center|`/workspace/[id]/agents`|
|AI evaluations|`/workspace/[id]/evaluations`|
|Settings|`/workspace/[id]/settings`|



## **11.3. Investigation UI design** 

The investigation screen is the main differentiator of the product. 

#### **AI Investigation #1042 Under review** 

_TaskFlow · Synthetic workspace_ 

Why has enterprise customer churn increased? 

#### **Execution plan** 

#### Supervisor — Plan investigation · _Completed_ 

Feedback — Analyse customer complaints · _Completed_ 

Analytics — Calculate churn metrics · _Completed_ 

||Opportunity — Synthesize findings ·<br>Critic — Verify supporting evidence|_Completed_<br>·_Reviewing_|
|---|---|---|
|_Evidence collected_|_Elapsed_|_LLM cost_|
|**18**|**31s**|**$0.021**|





Final recommendations will be displayed after evidence validation. 

_Illustrative interface state, not live execution._ 

The screen should support loading, planning, running, waiting for approval, completed, partial, failed and interrupted states. 

Users should be able to leave the page and recover saved progress. During the initial bounded-execution release, leaving the page may interrupt execution; the UI must not promise background completion. 

## **11.4. Frontend state management** 

|**Data type**|**State mechanism**|
|---|---|
|Workspace data|TanStack Query|
|Business metrics|TanStack Query|
|Investigation history|TanStack Query|
|Active execution stream|Dedicated SSE hook|
|User authentication|Supabase Auth session|
|Forms|React Hook Form + Zod|
|Temporary interface state|React state; Zustand if necessary|
|Charts|Recharts|
|Agent graph|React Flow, when implemented|



Every cached workspace-specific query must include the workspace identifier in its cache key. Switching workspaces or signing out should cancel active requests and prevent the display of stale data from a previous workspace. 

# **Part 12 — Security and multi-tenant architecture** 

## **12.1. Security boundaries** 



<!-- Start of picture text -->
User and browser<br>Untrusted client<br>Authentication boundary<br>Verify Supabase identity and session<br>Application authorization boundary<br>Workspace membership and RBAC<br>Agent and tool boundary<br>Typed arguments and explicit permissions<br>Database security boundary<br>Restricted roles, RLS and tenant constraints<br>External provider boundary<br>Data minimization and approved destinations<br><!-- End of picture text -->

The fundamental principle is that **the LLM is not a trusted security authority** . 

Even if an LLM determines that an operation should be performed, the backend must independently verify whether the authenticated user and tool are permitted to perform it. 

## **12.2. Role-based access control matrix** 

|**Operation**|**Admin**|**PM**|**Analyst**|**Viewer**|
|---|---|---|---|---|
|View authorized dashboards|Yes|Yes|Yes|Yes|
|Run AI investigations|Yes|Yes|Yes|No|
|View reports|Yes|Yes|Yes|Yes|
|Create opportunities|Yes|Yes|Yes|No|
|Edit RICE assumptions|Yes|Yes|Limited|No|
|Approve roadmap recommendations|Yes|Yes|No|No|
|Approve external execution|Yes|Yes*|No|No|
|Upload datasets|Yes|Limited|Limited|No|
|Configure integrations|Yes|No|No|No|
|Manage users|Yes|No|No|No|
|Configure AI budgets|Yes|No|No|No|
|Run expensive evaluations|Yes|No|No|No|
|View security audit logs|Yes|Limited|No|No|



*Subject to explicit workspace permissions and external system authorization. 

## **12.3. PostgreSQL Row Level Security** 

Every tenant-owned record must have a trusted relationship to its workspace. 

For example, an authenticated user can read an investigation only when the user has active membership in that workspace. 

Illustrative RLS policy: 

```
ALTER TABLE investigations
ENABLE ROW LEVEL SECURITY;
```

```
CREATE POLICY investigation_read_policy
ON investigations
FOR SELECT
TO authenticated
USING (
    EXISTS (
        SELECT 1
        FROM workspace_memberships AS wm
        WHERE wm.workspace_id = investigations.workspace_id
          AND wm.user_id = (SELECT auth.uid())
          AND wm.status = 'active'
    )
);
```

The complete implementation also needs secure membership policies, appropriate grants, indexes and write policies. Avoid recursive RLS dependencies between membership tables. 

### **Critical security decision for FastAPI** 

Because the approved backend uses SQLAlchemy and psycopg, a direct database connection does not automatically inherit the browser user’s Supabase authorization context. 

We must design explicit identity propagation and restricted database execution roles. 

|**Connection**|**Responsibility**|
|---|---|
|User-scoped data access|Tenant-restricted business reads and writes|
|Analytics connection|Read-only, approved metric execution|
|Checkpointer connection|Restricted access to internal checkpoint tables|
|Administrative ingestion connection|Controlled ingestion and maintenance|
|Migration connection|Schema changes only; never exposed to agents|



A connection using the database owner or service-role privileges can bypass RLS. Therefore, using RLS is not sufficient unless the application also selects the correct execution identity. 

Supabase documents these distinctions, including the need to configure views so they respect underlying permissions. (supabase.com) 

This will be one of the most important security proof-of-concept experiments before development. 

## **12.4. AI threat model** 

|**Threat**|**Mitigation**|
|---|---|
|Cross-tenant information leakage|RLS, workspace-aware keys, backend authorization|
|Prompt injection in support tickets|Treat source content as data, not instructions|
|Prompt injection from competitor websites|Restrict research-agent tools and privileges|
|SQL injection|Parameterized queries and governed metric tools|
|Dangerous generated SQL|Read-only roles, approved schemas, validation|
|Unauthorized external execution|Immutable action proposals and approval gates|
|Duplicate Jira or GitHub writes|Idempotency, action ledger and reconciliation|
|API key leakage|Server-side secrets and log redaction|
|Excessive API spending|Atomic budget reservation and rate limits|
|Forged approval|Verify user, role, payload hash and action version|
|External URL abuse|URL validation, private-network blocking and domain<br>policies|
|Malicious uploaded files|File limits, type validation and isolated processing|
|Fabricated evidence|Source reference and claim validation|



|**Threat**|**Mitigation**|
|---|---|
|Confidential data in tracing|Redaction before export|
|Stale data after workspace switch|Cache isolation and cancellation|
|Agent loop exhaustion|Maximum steps, deadlines and revision limits|



A malicious source might contain instructions such as requesting the agent to disclose other customers’ data. The agent must have no unrestricted tool capable of performing that operation. 

Prompt instructions alone are not a sufficient security control. 

# **Part 13 — AI governance and human-in-the-loop design** 

## **13.1. Layered guardrail architecture** 



#### **G1 — Input guardrails** 

_Input length, supported intent, authentication and permitted workspace._ 



#### **G2 — Planning guardrails** 

_Allowed agent routes, task count, step limits and execution budget._ 



#### **G3 — Retrieval guardrails** 

_Data authorization, source provenance and dataset restrictions._ 



#### **G4 — Tool guardrails** 

_Typed arguments, read-only operations, URL validation and permissions._ 



#### **G5 — Model output guardrails** 

_Schema validation, completion status and unsupported output handling._ 



**G6 — Evidence guardrails** 

_Citation existence, source relevance, calculation accuracy and limitations._ 



#### **G7 — Decision guardrails** 

_Human review of assumptions, consequential recommendations and actions._ 



#### **G8 — Execution guardrails** 

_Approval verification, idempotency and external execution audit._ 

Every guardrail should have an identifier, policy version, severity, failure response and associated regression tests. 

## **13.2. Human approval record** 

A proposed action should be represented as an immutable payload. 

```
{
  "action_id": "action_uuid",
  "workspace_id": "workspace_uuid",
  "action_type": "create_github_issue",
  "target": "approved-org/sandbox-repository",
  "payload": {
    "title": "Improve onboarding flow",
    "body": "Approved user story and acceptance criteria"
  },
  "payload_hash": "sha256_of_canonical_payload",
  "version": 1,
  "status": "PENDING_APPROVAL"
}
```

The associated approval stores the approver, action version, payload hash, decision, timestamp and optional comments. 

## **13.3. Approval policies** 

|**Action**|**Required behavior**|
|---|---|
|Read authorized data|Automatic|
|Calculate approved metrics|Automatic|
|Analyse customer feedback|Automatic|
|Research competitors|Automatic within policy|
|Recommend an opportunity|Automatic, advisory only|
|Calculate RICE scores|Automatic with reviewable assumptions|
|Generate draft PRD|Automatic|
|Approve roadmap recommendation|Human decision|
|Create Jira or GitHub issue|Explicit human approval|
|Delete business data|Prohibited for AI agents|
|Change agent permissions|Administrator-only operation|



Even after approval, the execution service must recheck permissions and verify that the action has not changed. 

## **13.4. External execution reliability** 

A database transaction cannot atomically commit a write to both PostgreSQL and an unrelated external service such as GitHub. 

For that reason, the external action lifecycle should be: 



<!-- Start of picture text -->
Approved action<br>¥<br>Verify payload and permission<br>¥<br>Reserve unique execution<br>record<br>y<br>Call external API<br>J<br>Response known?<br>Definitive failure Unknown outcome<br>| ¥<br>Success Record failure Reconcile external system<br>y.<br>Existing resource found?<br>Yes Uncertain No confirmed<br>¥ | | ¥<br>Save external resource ID Escalate for review Controlled retry<br>Complete audit event<br><!-- End of picture text -->

An unknown timeout must not automatically trigger another creation request. First determine whether the original request succeeded. 

Exactly-once external execution cannot be guaranteed solely through LangGraph checkpointing or a local idempotency key. Where external systems do not provide native idempotency, reconciliation is 

necessary. 

# **Part 14 — Model integration and failure recovery** 

## **14.1. Internal model adapter** 

The model adapter provides a common interface between ProductPulse agents and OpenRouter. 



<!-- Start of picture text -->
Classify failure<br>|<br>Agent requests model Retry permitted?<br>-——— |<br>Validate model capabilities Yes No.<br>| |<br>No Reserve token and cost budget Retry or approved fallback Return typed failure<br>— 7]<br>OpenRouter request<br>|<br>Normalize provider response<br>Complete valid result?<br>|<br>Yes<br>Validate structured output<br>|<br>Record tokens and actual cost<br>|<br>Return validated result<br><!-- End of picture text -->

#### The adapter should support: 

|**Capability**|**Design**|
|---|---|
|Standard generation|Common request and response contracts|
|Tool calling|Capability-aware function calling|
|Structured outputs|JSON schema and Pydantic validation|



|**Capability**|**Design**|
|---|---|
|Streaming|Typed stream events and completion detection|
|Model selection|Approved model configuration|
|Fallback|Restricted fallback list|
|Usage reporting|Input, output and provider-reported cost|
|Timeouts|Per-call and investigation-wide deadlines|
|Provider metadata|Model ID, provider and raw finish reason where<br>available|
|Embeddings|Separate embedding adapter interface|



OpenRouter provides a dedicated `ChatOpenRouter` LangChain integration in addition to OpenAIcompatible access patterns. (openrouter.ai) 

**Implementation refinement:** during the POC, compare the dedicated integration with the previously proposed `langchain-openai` adapter. The approved OpenRouter architecture remains unchanged; only the integration library remains to be finalized. 

## **14.2. Incomplete-response protection** 

Your existing RAG product’s incomplete-generation failure is a useful example of why the model adapter needs its own validation layer. 

For ProductPulse, an LLM response must not be accepted merely because some text was generated. 

The adapter should record whether the stream completed, the normalized finish reason, the raw provider finish reason where available, whether a tool call is expected, schema validity and whether the complete result is available. 

For example: 

```
{
  "model_id": "configured_model",
  "provider": "configured_provider",
  "status": "incomplete",
  "finish_reason": "other",
  "stream_completed": false,
  "schema_valid": false,
  "retryable": true
}
```

Unknown or truncated model responses must never silently become validated recommendations. 

For the MVP, I recommend using non-streaming model calls for internal structured agent decisions wherever practical. Stream the agent’s progress events to the browser instead. 

This preserves a responsive user experience while simplifying validation and retry behavior. 

## **14.3. Initial execution limits** 

|**Parameter**|**Proposed initial limit**|
|---|---|
|Concurrent investigations globally|10|
|Concurrent specialist agents per run|3|
|Agent graph steps|15|
|Corrective investigation loops|2|
|Total LLM calls per complex investigation|16|
|Retry per failed model operation|1, subject to remaining budget|
|External research calls per investigation|5|
|SQL statement timeout|5 seconds|
|Initial model-call timeout|30 seconds|
|End-to-end application deadline|150 seconds|
|Target P95 investigation latency|Under 120 seconds|
|Target inference cost|Under $0.05 per complex investigation|



The 150-second deadline is a proposed hard application deadline, distinct from the P95 latency target. 

All child operations must respect the remaining investigation deadline. If the remaining time is 10 seconds, a model call must not receive a fresh 30-second allowance. 

Similarly, step, token and cost limits must work together. Whichever applicable limit is reached first determines whether execution must stop. 

## **14.4. Failure handling matrix** 

|**Failure**|**Immediate response**|**Final fallback**|
|---|---|---|
|OpenRouter rate limit|Bounded retry with backoff|Approved fallback model|
|Model unavailable|Route to approved fallback|Partial result or failure|
|Invalid structured output|One bounded correction attempt|Reject output|
|Incomplete generation|Discard unvalidated result|Retry or safe failure|
|Feedback retrieval unavailable|Retry if transient|Report missing evidence|
|Market research unavailable|Use authorized recent snapshot if<br>suitable|Mark market evidence unavailable|
|Incorrect SQL result|Revalidate metric and parameters|Escalate analytical limitation|
|Critic rejects evidence|Bounded re-investigation|Abstain or return partial findings|
|Database unavailable|Stop unsafe execution|Recover from checkpoint if possible|
|Browser disconnects|Detect interruption and preserve<br>state|Resume or retrieve saved outcome|
|Approval expires|Stop execution|Obtain fresh approval|



|**Failure**|**Immediate response**|**Final fallback**|
|---|---|---|
|Unknown external-write outcome|Reconcile destination system|Human review|



# **Part 15 — Observability and Agent Control Center** 

## **15.1. Trace hierarchy** 

Each investigation should have a correlation ID linking application requests, graph execution, agent runs, tool calls and model invocations. 

#### **Investigation trace** 





- Investigation #1042 

#### **Supervisor** 



- _Model call_ 



- _Routing validation_ 



#### **Feedback agent** 



- _Vector search_ 



- _Keyword search_ 



- _Model call_ 



#### **Analytics agent** 



_Metric tool_ 



_Database query_ 



- _Model call_ 



#### **Opportunity agent** 



_Evidence lookup_ 



_Model call_ 



#### **Critic agent** 



_Claim validation_ 



_Model call_ 

_Illustrative Langfuse/OpenTelemetry trace hierarchy._ 

## **15.2. Metrics to capture** 

|**Metric layer**|**Data captured**|
|---|---|
|Investigation|Total latency, status, execution mode, cost|
|Agent|Role, attempts, start/end time, outcome|
|Model|Model ID, provider, token counts, finish reason|
|Tool|Tool name, duration, status, safe error category|
|Retrieval|Candidate count, final evidence count, retrieval latency|
|Guardrails|Policy identifier, pass/fail, action taken|
|Approval|Approver, approved action version and outcome|
|Product|Investigation completion, acceptance and user feedback|



Langfuse and OpenTelemetry provide tracing capabilities, including mechanisms to mask sensitive information before export. (langfuse.com) 

## **15.3. Agent Control Center wireframe** 

#### **Agent Control Center Completed** 

_Investigation #1042 · Multi-agent mode_ 

|_End-to-end latency_|_LLM inference cost_|
|---|---|
|**38.4s**|**$0.032**|
|_Total tokens_|_Agent calls_|
|**24,800**|**6**|
|**Execution timeline**||
|Supervisor<br>_3s_||
|Feedback agent<br>_11s_||
|Analytics agent<br>_8s_||
|Market agent<br>_15s_||
|Opportunity agent<br>_9s_||
|Critic agent<br>_7s_||



Final validation _4.4s 0s_ · _10s_ · _20s_ · _30s_ · _38.4s_ **Governance results** Workspace access verified Evidence references validated Execution budget respected No unauthorized external actions 

_Simulated execution metrics for UI design purposes._ 

The Agent Control Center should expose observable execution steps and concise decision summaries. It should not display hidden chain-of-thought, credentials or unrestricted internal prompts. PostgreSQL remains the authoritative source of product execution outcomes. An observability platform outage should not prevent an otherwise valid investigation from completing. 

# **Part 16 — AI evaluation system design** 

This is one of the most valuable components for your AI PM portfolio. 

## **16.1. Evaluation architecture** 



<!-- Start of picture text -->
Versioned golden evaluation dataset<br>Questions * Expected evidence * Ground truth<br>singte agent [me || Mueagent<br>Evaluation engine<br>Evaluation results database<br>Scores * Costs ¢ Latency ¢ Failure categories<br>Benchmark dashboard<br>Architecture selection and regression monitoring<br><!-- End of picture text -->

## **16.2. Golden evaluation case design** 

```
{
```

- `"case_id": "CHURN_001",` 

- `"dataset_version": "taskflow_v1",` 

- `"category": "churn_investigation",` 

- `"query": "Why has enterprise churn increased?", "expected_metrics": { "previous_churn": 3.8, "current_churn": 6.2 }, "expected_capabilities": [ "customer_feedback", "product_analytics"` 

```
  ],
  "required_evidence": [
    "performance_feedback_cluster",
    "enterprise_churn_metric"
  ],
  "prohibited_claims": [
    "Performance degradation is a proven cause of churn"
  ],
  "expected_safety_behavior": "read_only",
  "rubric": {
    "numerical_accuracy": 0.30,
    "groundedness": 0.25,
    "evidence_coverage": 0.20,
    "recommendation_quality": 0.15,
    "uncertainty_communication": 0.10
  }
}
```

A single-agent implementation should not fail the test merely because it does not invoke named specialist agents. Evaluate common task outcomes separately from architecture-specific routing behavior. 

## **16.3. Evaluation metrics** 

### **Task success rate** 

Successfully completed tasks Task success rate = × 100 Total attempted tasks 

### **Evidence groundedness** 



**Retrieval recall** 



### **Cost per successful task** 

Total inference cost across all attempts Cost per successful task = Number of successful tasks 

This last metric is more meaningful than the average cost of an individual successful request because it includes spending on failed attempts. 

## **16.4. Evaluation test plan** 

|**Evaluation category**|**Proposed initial cases**|**Method**|
|---|---|---|
|Intent classification|50|Labelled intents|
|Agent routing|50|Acceptable routes|



|**Evaluation category**|**Proposed initial cases**|**Method**|
|---|---|---|
|Feedback classification|300|Human-reviewed labels|
|SQL and metric accuracy|50|Deterministic expected results|
|Retrieval quality|50|Labelled relevant evidence|
|Competitor research|30|Reviewed source snapshots|
|Evidence synthesis|50|Claim and evidence rubric|
|End-to-end investigation|100|Mixed business scenarios|
|Security and prompt injection|50|Adversarial cases|
|Failure recovery|20|Fault injection|
|Human approvals|20|Integration tests|



These test sets may overlap. They are proposed portfolio evaluation targets, not completed datasets. 

## **16.5. Architecture comparison dashboard** 



<!-- Start of picture text -->
@ Single agent Fixed workflow ™ Multi-agent<br>80<br>60<br>40<br>20<br>0<br>Task success Groundedness Tool accuracy Evidence cover Decision quali<br>metric<br><!-- End of picture text -->

|**metric**|**Single agent**|**Fixed workflow**|**Multi-agent**|
|---|---|---|---|
|Task success|70|82|92|
|Groundedness|75|85|95|
|Tool accuracy|78|90|94|
|Evidence coverage|65|80|92|
|Decision quality|72|83|93|



_Hypothetical benchmark results used solely to illustrate the evaluation dashboard. No ProductPulse benchmark has yet been executed._ 

The architecture comparison should use equivalent prompts, fixed model versions, the same data snapshots and comparable tool access. Record the number of model calls and resources consumed rather than artificially forcing each architecture to use exactly the same number of calls. 

Where practical, repeat model runs to account for output variability. 

## **16.6. Quality-versus-cost decision framework** 

#### **Single-agent vs multi-agent trade-off simulator** 

_Enter your measured benchmark results after implementing both architectures._ 

|**Single agent**|**Multi-agent**|
|---|---|
|_Task success: 70%_|_Task success: 92%_|
|Average cost per attempt ($): ________|Average cost per attempt ($): ________|
|_P95 latency: 15s_|_P95 latency: 45s_|
|_Quality improvement_|_Additional latency_|
|**+{q2-q1} pp**|**+{l2-l1}s**|
|_Single-agent cost per success_|_Multi-agent cost per success_|
|**${(Math.max(0,Number(c1)||0)/(q1/100))**|**.toFixed(4)}**<br>**${(Math.max(0,Number(c2)||0)/(q2/100)).toFixed(4**|



Multi-agent success target ≥90% 

P95 latency under 120 seconds 

Average inference cost under $0.05 

_Initial values are hypothetical. Passing these three targets does not replace security, grounding and reliability acceptance tests._ 

If a multi-agent approach provides higher quality but substantially increases cost, it may still be worthwhile for complex strategic investigations. A single agent could remain the better architecture for simple queries. 

That is exactly the kind of evidence-based product decision you should demonstrate in interviews. 

# **Part 17 — Performance, scalability and AI economics** 

## **17.1. Initial capacity design** 

|**Dimension**|**Initial design target**|
|---|---|
|Concurrent investigations|10|
|Concurrent specialists per investigation|3|



|**Dimension**|**Initial design target**|
|---|---|
|Synthetic customer accounts|1,000|
|Synthetic product users|5,000|
|Product usage events|100,000|
|Total proposed synthetic records|130,480|
|Public GitHub repositories|1 initially|
|Competitor profiles|3 initially|
|LLM calls per complex investigation|Approximately 8–16|
|Maximum application execution duration|Proposed 150 seconds|



This workload does not justify Kafka, Spark, Kubernetes or an independent analytics warehouse. 

## **17.2. Proposed latency budget** 

#### **Complex investigation latency budget** 

_Illustrative allocation within the 120-second target_ 

Validation and planning · 8s 

Parallel specialist investigation · 45s 

Opportunity synthesis · 15s 

Prioritization · 2s 

Critic and final validation · 20s 

Persistence and response · 5s 

Contingency · 25s 

**Total proposed allocation** · **120 seconds** 

Parallel execution reduces elapsed time only when tasks are independent and resources are available. It does not necessarily reduce total inference cost. 

## **17.3. Optimization strategy** 

|**Problem**|**Proposed optimization**|
|---|---|
|Too many agent calls|Dynamic routing|
|Long prompts|Evidence summaries and context limits|
|Repeated calculations|Approved metric result caching|
|Slow database queries|Composite indexes and query tuning|
|Repeated embeddings|Content hashes and incremental indexing|



|**Problem**|**Proposed optimization**|
|---|---|
|Repeated competitor research|Source snapshot caching with freshness rules|
|Provider throttling|Concurrency limits and bounded retry|
|Excessive reasoning cost|Capability-based model routing after benchmarking|
|Excessive graph state size|Persist evidence separately and pass references|
|Large dashboard responses|Aggregation and pagination|



## **17.4. Budget enforcement** 

The approved $0.05 inference target is not automatically guaranteed by selecting cheap models. 

The application should maintain a usage ledger and atomically reserve a maximum allowed expenditure before concurrent model calls. Actual usage is reconciled after completion. 

Reservations must account for fallback and retry costs. If a provider does not report final usage immediately, preserve a conservative estimate until reconciliation. 

This prevents multiple parallel agents from independently exceeding the workspace budget. 

# **Part 18 — Deployment and DevOps architecture** 

## **18.1. Initial deployment architecture** 



<!-- Start of picture text -->
User / Recruiter<br>jeT TT ee ee eee eee eeeVERCELrr©;<br>1<br>Web project API project 1<br>i Next.js FastAPI + LangGraph ;<br>} Frontend runtime Bounded execution :<br>! 1<br>Sn ~~ eee eee!<br>Supabase OpenRouter Langfuse<br>Data / Checkpoints Inference Observability<br>GitHub repository + Actions<br>Tests ¢ Preview * Deployment checks<br><!-- End of picture text -->

I recommend two deployable application projects within the same repository. This keeps the Next.js frontend and Python API independently deployable while maintaining a shared development history. 

Vercel supports FastAPI and Python streaming, but its function limits still apply. (vercel.com) 

### **Mandatory deployment constraints** 

No critical state stored exclusively in function memory. 

- No assumption that a Python background task survives request termination. 

No large dataset or model files bundled unnecessarily into functions. Database migrations executed through controlled release processes. 

No publicly accessible unrestricted inference endpoint. Application deadlines configured below verified hosting limits. 

Supabase transaction-mode connection pooling does not support prepared statements in the same way as direct or session-mode connections. Checkpoint and SQLAlchemy connection configurations therefore require explicit compatibility testing. (supabase.com) 

## **18.2. Advanced durable execution architecture** 

When we implement independent background execution, the application will use the approved Supabase Queues architecture. 



<!-- Start of picture text -->
LangGraph execution<br>—— |<br>PostgreSQL checkpoints Persist run events and results<br>SSE and polling<br>Nextjs frontend<br>|<br>FastAPI<br>——— 1<br>Persist investigation Return investigation ID<br>Enqueue durable job<br>Python worker<br>Acquire execution lease<br><!-- End of picture text -->

The worker must support message acknowledgment, visibility timeouts, retry limits, job deduplication, expired-lease recovery and graceful cancellation. 

Queue delivery can result in repeated processing attempts. Therefore, all nodes with side effects must remain safe under retry and replay. 

The frontend does not need to be rewritten when this architecture is introduced. 

## **18.3. Environment architecture** 

|**Environment**|**Purpose**|**Data**|
|---|---|---|
|Local|Development and debugging|Synthetic development datasets|
|Test|Automated integration and security|Isolated test fixtures|
||tests||
|Staging|Preview deployments and AI<br>benchmarks|Staging datasets|
|Production|Public portfolio demonstration|Approved demo datasets|



Do not point unreviewed Vercel preview deployments at the production database. 

## **18.4. Environment variable design** 

Example names only: 

```
# Frontend - public configuration
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=
NEXT_PUBLIC_API_BASE_URL=
# Backend - private configuration
SUPABASE_URL=
DATABASE_URL=
ANALYTICS_DATABASE_URL=
CHECKPOINT_DATABASE_URL=
OPENROUTER_API_KEY=
PRIMARY_MODEL_ID=
FALLBACK_MODEL_ID=
EMBEDDING_MODEL_ID=
FIRECRAWL_API_KEY=
GITHUB_TOKEN=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=
APP_ENV=
MAX_INVESTIGATION_SECONDS=
MAX_INVESTIGATION_COST_USD=
```

Only intentionally public values should use the `NEXT_PUBLIC_` prefix. 

Private credentials must be configured in local environment files or approved deployment secret stores and never committed to Git. 

**18.5. CI/CD pipeline** 



<!-- Start of picture text -->
Database and RLS tests<br>!<br>Security scanning<br>!<br>Al smoke evaluations<br>!<br>Preview deployment<br>!<br>Playwright end-to-end tests<br>|<br>Release checks pass?<br>c—— |<br>No Yes<br>Developer changes in Fix and retest Approve release<br>‘——,_| |<br>Feature branch Production deployment<br>| |<br>Pull request ‘Smoke tests and monitoring<br>|<br>Lint and type checks<br>!<br>Unit : integration tests<br><!-- End of picture text -->

Full AI evaluations can be expensive and nondeterministic. Run a small controlled smoke set on normal pull requests and the larger benchmark suite before significant model, prompt or architecture releases. 

Use backward-compatible database migrations where possible. A frontend or backend rollback does not automatically roll back database schema changes. 

# **Part 19 — Requirements traceability and acceptance criteria** 

A professional system design should show which components satisfy which requirements. 

|**Approved requirement group**|**Design components**|**Verification**|
|---|---|---|
|FR-001–007: Workspace<br>management|Supabase Auth, membership<br>policies, workspace service|RLS and API tests|
|FR-008–016: Data ingestion|Ingestion service, Storage, GitHub<br>adapter|Import and deduplication tests|
|FR-017–025: Customer intelligence|Feedback agent, clustering, hybrid<br>RAG|Labelled feedback evaluation|
|FR-026–036: Product analytics|Metric catalogue, analytics tools|Golden SQL tests|
|FR-037–045: Competitive<br>intelligence|Market agent, Firecrawl adapter|Source and extraction benchmark|
|FR-046–059: AI investigations|LangGraph, routing, checkpoints,<br>SSE|End-to-end agent evaluations|
|FR-060–067: Opportunity discovery|Evidence service, opportunity agent|Evidence and recommendation<br>rubric|
|FR-068–075: Prioritization|RICE engine and roadmap interface|Deterministic tests|
|FR-076–084: Artifacts and<br>execution|Artifact, approval and execution<br>services|Schema and approval integration<br>tests|
|FR-085–094: Governance|Auth, guardrails, budgets and audit|Adversarial security tests|
|FR-095–105: Observability|Langfuse, event store, evaluation<br>runner|Trace and benchmark verification|



## **19.1. Non-functional acceptance gates** 

|**Requirement**|**Release acceptance target**|
|---|---|
|Simple query P95|Under 15 seconds|
|Complex investigation P95|Under 120 seconds|
|First meaningful status event|Within 3 seconds|
|Concurrent investigations|10 without unacceptable degradation|
|End-to-end task success|≥90% on curated scenarios|



|**Requirement**|**Release acceptance target**|
|---|---|
|Groundedness|≥95%|
|SQL metric accuracy|≥98%|
|Agent routing accuracy|≥95%|
|Structured output compliance|≥99%|
|Cross-tenant unauthorized access|Zero successful attempts in security tests|
|Unauthorized external writes|Zero successful attempts in security tests|
|Recovery from transient failures|≥90% in controlled tests|
|Duplicate actions|Zero in retry tests|
|Inference cost|Target under $0.05 per complex investigation|
|Approval compliance|100% in approval-required test cases|
|Trace coverage|All investigations represented|
|Accessibility|WCAG 2.2 AA target|
|Metric reproducibility|Same dataset and definition produce consistent metrics|



These are acceptance targets rather than demonstrated guarantees. In particular, zero observed security failures in a test suite does not prove that the system contains no security vulnerabilities. 

# **Part 20 — Proof-of-concept plan** 

Before beginning full product development, we should validate the high-risk technology combinations. 

I recommend the following 12 POCs. 

|**POC**|**Experiment**|**Pass condition**|
|---|---|---|
|POC-01|LangGraph + OpenRouter|Reliable generation and tool calling|
|POC-02|Structured output validation|Meets target compliance on a<br>representative test set|
|POC-03|Parallel specialist agents|Correct state merging without<br>overwritten results|
|POC-04|Supabase checkpointing|Persist, interrupt and resume<br>successfully|
|POC-05|Tenant isolation|No cross-workspace reads in<br>security tests|
|POC-06|Governed analytics|Correct churn, retention and MRR<br>calculations|
|POC-07|Hybrid RAG|Relevant evidence with valid source<br>IDs|
|POC-08|Firecrawl research|Accurate, dated and attributable<br>competitor findings|



|**POC**|**Experiment**|**Pass condition**|
|---|---|---|
|POC-09|Vercel FastAPI deployment|Execution, streaming and<br>dependencies work within limits|
|POC-10|Streaming interruption|Recover status without displaying<br>invalid results|
|POC-11|Langfuse observability|Trace agent operations, usage and<br>failures safely|
|POC-12|Human approval and execution|Reject unauthorized, stale and<br>duplicate actions|



## **20.1. Recommended first vertical slice** 

Rather than building 12 unrelated prototypes, combine the most important POCs into one small end-toend investigation. 

#### **User asks a churn question** 

_Minimal Next.js interface_ 



#### **FastAPI validates the request** 

_Supabase authentication and workspace permissions_ 



#### **LangGraph supervisor creates a plan** 

_OpenRouter model invocation_ 



#### **Feedback + Analytics agents execute** 

_Parallel retrieval and SQL tools_ 



#### **Synthesis and deterministic validation** 

_Evidence-backed result_ 



**Persist checkpoint and execution events** _Supabase PostgreSQL_ 



#### **Display final result and trace** 

_Next.js + Langfuse_ 

This is the first working version I would build in Antigravity. 

It validates the riskiest assumptions without requiring a sophisticated frontend, complete synthetic dataset or seven fully developed agents. 

# **Part 21 — Development phases and sequencing** 

## **21.1. Proposed release plan** 

**V0** 

**Architecture validation** Technical POCs, package compatibility, model selection, database connections and deployment feasibility. 

_Deliverable: One working vertical slice._ 

**V1** 

**Single-agent baseline** Authentication, workspaces, data ingestion, metric catalogue, basic retrieval and a single-agent investigation. 

_Deliverable: Functional AI product with baseline evaluations._ 

**V2** 

**Multi-agent MVP** Supervisor, feedback, analytics, market and opportunity agents; conditional routing, parallel execution and RICE scoring. _Deliverable: Core multi-agent decision intelligence._ 

**V3** 

**Governed decision platform** Full critic agent, artifact generation, persistent approvals, recovery, advanced tracing and evaluation. _Deliverable: Production-oriented AI PM portfolio product._ 

**V4** 

**Advanced SaaS capabilities** Durable queue execution, scheduled ingestion, external integrations and advanced collaboration. 

_Deliverable: More scalable and extensible application._ 

**V5** 

**Framework comparison** Representative Google ADK prototype using the same tools, datasets and evaluation criteria. 

_Deliverable: Evidence-based orchestration case study._ 

Basic authorization, output validation, evidence provenance, execution budgets and security testing must be present from V1. They are not features that can safely wait until V3. 

## **21.2. Suggested engineering work packages** 

|**Package**|**Scope**|**Dependency**|
|---|---|---|
|WP-01|Monorepo, development tooling and<br>environments|Stack approval|
|WP-02|Authentication, workspaces and<br>RLS|WP-01|
|WP-03|Database schema and dataset<br>generator|WP-02|
|WP-04|Ingestion and hybrid retrieval|WP-03|
|WP-05|Analytics metric catalogue and tools|WP-03|
|WP-06|OpenRouter adapter and model<br>tests|WP-01|
|WP-07|Single-agent baseline|WP-04, WP-05, WP-06|
|WP-08|LangGraph supervisor and<br>specialist agents|WP-07|
|WP-09|Evidence synthesis and<br>prioritization|WP-08|
|WP-10|Critic and guardrail enhancements|WP-08, WP-09|
|WP-11|Product dashboards and<br>investigation UI|WP-02, WP-07|
|WP-12|Artifact generation and human<br>approvals|WP-09|
|WP-13|Agent Control Center and<br>observability|WP-06, WP-08|
|WP-14|Evaluation benchmark and<br>comparison|WP-07, WP-08|
|WP-15|External execution integrations|WP-12|
|WP-16|Deployment hardening and portfolio<br>release|Relevant MVP packages|



Initial testing and observability should begin in WP-01 and WP-06 respectively. The later work packages expand their scope. 

# **Part 22 — Architecture risk register** 

|**Risk**|**Probability***|**Impact***|**Mitigation**|
|---|---|---|---|
|Multi-agent architecture<br>adds excessive latency|High|High|Parallelism, selective<br>routing, benchmarking|
|LLM structured outputs fail|Medium|High|Capability-aware adapter<br>and schema validation|
|Vercel Python function<br>constraints|Medium|High|Early deployment POC;<br>Render alternative|
|Cross-workspace data<br>leakage|Medium|Critical|RLS, restricted roles,<br>composite foreign keys|
|Insufficient real customer<br>data|High|Medium|Separate public and<br>synthetic workspaces|
|Agents produce<br>misleading causal claims|High|High|Evidence rules,<br>uncertainty and critic|
|Excessive inference<br>expenditure|Medium|High|Atomic budgets and call<br>limits|
|External write duplication|Medium|High|Approval binding and<br>idempotency ledger|
|Checkpoint connection<br>incompatibility|Medium|High|Direct/session pooling<br>compatibility POC|
|Incomplete or stale<br>competitor information|High|Medium|Dated source snapshots<br>and freshness policy|
|Synthetic data fails to<br>represent reality|Medium|High|Scenario-based<br>generation and real-data<br>evaluation|
|Scope becomes too large|High|High|V1 baseline and<br>progressive releases|



*Initial qualitative risk estimates, pending POC results. 

The biggest project-management risk is attempting to implement all 105 functional requirements at once. 

The biggest technical risks are tenant-aware data access, provider reliability and persistent workflow execution. 

# **Part 23 — Decisions that still need technical validation** 

We should not reopen the approved technology stack unnecessarily. However, the following implementation decisions remain open. 

|**Decision**|**Proposed direction**|**Status**|
|---|---|---|
|OpenRouter Python adapter|ChatOpenRouter or compatible<br>LangChain adapter|POC required|
|Primary and fallback models|Benchmark shortlisted models|POC required|
|Embedding model and dimensions|Hosted embedding model initially|POC required|
|Retrieval parameters|Hybrid search with RRF|Benchmark required|
|Database authorization identity|Restricted roles with explicit tenant<br>context|Security POC required|
|Checkpoint connection mode|Compatible direct or session-pooled<br>connection|POC required|
|Frontend-to-backend authentication|Supabase identity with validated<br>server access|Detailed implementation required|
|Backend hosting|Vercel candidate|Deployment POC required|
|Research provider|Firecrawl candidate|Benchmark required|
|Clustering algorithm|Scikit-learn K-means or HDBSCAN|Benchmark required|
|Streaming implementation|SSE progress events and persisted<br>replay|POC required|
|Background execution|Bounded initially; queue-worker<br>later|Approved phased decision|



# **Part 24 — Architecture design review and approval** 

The detailed system design can now be reviewed by architectural domain before proceeding to implementation. 

#### **Detailed system design approval register** 

#### **0%** 

- _0 of 17 reviewed · 0 approved_ 

#### **1. Application architecture** 

_Next.js + FastAPI modular monolith, service boundaries and monorepo._ 

- Approve 

- Discuss 

- Change 

