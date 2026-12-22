![factorai](docs/legal.png)

# ⚖️ Factor AI - Agentic AI Legal Due Diligence Platform 🔍

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-blue.svg)](https://python.org)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.5-blue.svg)](https://typescriptlang.org)
[![AWS](https://img.shields.io/badge/AWS-Bedrock%20%7C%20AgentCore%20%7C%20Strands-orange.svg)](https://aws.amazon.com/bedrock/)
[![Dataset](https://img.shields.io/badge/Dataset-Taylor658%2Fsynthetic--legal-yellow.svg)](https://huggingface.co/datasets/Taylor658/synthetic-legal)
[![Contact](https://img.shields.io/badge/Contact-Get%20In%20Touch-green.svg)](https://ataylor.getform.com/5w8wz)

**Autonomous AI agents that batch analyze legal contracts for missing provisions, unusual terms, and risk flags - built with the AWS Strands Agents SDK and hosted on Amazon Bedrock AgentCore (Runtime, Memory, Gateway, and Policy).**

> 🚧 **Status:** Core agents stable · Dashboard live · AgentCore Runtime, Memory, Gateway and Policy defined in CDK and tested locally · first deployment to an AWS account still to be run

---

## 🤔 The Problem

M&A and financing due diligence requires reviewing 10–100+ contracts to identify missing clauses, non-standard terms, and cross-document inconsistencies. Manual review is slow, expensive, and error-prone.

---

## 💡 The Solution

Factor AI deploys a system of **autonomous AI agents** that collaboratively analyze batches of legal documents:

- **Ingest** PDF, DOCX, and TXT files, extracting and chunking provisions (unreadable files are skipped with a reason, never silently dropped)
- **Classify** each contract (NDA, lease, loan, merger, employment, license, supply) to select the right checklist
- **Detect** provision types using pattern matching and AI classification
- **Score** risk levels against configurable rubrics
- **Identify** missing critical clauses via gap analysis
- **Compare** provisions across documents for inconsistencies
- **Generate** structured risk reports with Excel and HTML export
- **Guard** every reasoning step with a financial circuit breaker and Arize Phoenix telemetry

---

## 🏛️ Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    FACTOR AGENT SYSTEM                   │
│                                                         │
│  ┌───────────────────────────────────────────────────┐  │
│  │  AMAZON BEDROCK AGENTCORE                          │  │
│  │  Runtime  hosts the Coordinator (one microVM per   │  │
│  │           session)                                 │  │
│  │  Memory   stores each session's conversation       │  │
│  │  Gateway  MCP tools for the corpus (Lambda target) │  │
│  │  Policy   Cedar rules allow/deny each tool call    │  │
│  │  Observability → CloudWatch                        │  │
│  └─────────────────────────┬─────────────────────────┘  │
│                            │                             │
│  ┌─────────────────────────▼─────────────────────────┐  │
│  │            Coordinator Agent                       │  │
│  │  Receives document batch, plans analysis strategy, │  │
│  │  delegates to specialist agents, assembles report  │  │
│  └──────────┬──────────┬──────────┬─────────────────┘  │
│             │          │          │                      │
│    ┌────────▼──┐ ┌─────▼─────┐ ┌─▼──────────┐         │
│    │ Ingestion │ │ Analysis  │ │ Knowledge  │         │
│    │   Agent   │ │   Agent   │ │   Agent    │         │
│    │ • Parse   │ │ • Detect  │ │ • RAG      │         │
│    │ • Chunk   │ │ • Score   │ │ • Classify │         │
│    │ • Extract │ │ • Gaps    │ │ • Citations│         │
│    └───────────┘ │ • Compare │ └────────────┘         │
│                  └───────────┘                          │
│    ┌─────────────┐                                      │
│    │  Reporting   │                                     │
│    │    Agent     │                                     │
│    │ • Reports   │                                     │
│    │ • Excel     │                                     │
│    │ • HTML      │                                     │
│    └─────────────┘                                      │
│                                                         │
│  ┌───────────────────────────────────────────────────┐  │
│  │  FINANCIAL-GUARDRAIL & TELEMETRY HARNESS           │  │
│  │  Circuit Breaker │ Budget Tracker │ Loop Detector  │  │
│  │  GuardedBedrockModel → audits token I/O per step   │  │
│  │  OpenTelemetry/OTLP → Arize Phoenix (traces UI)    │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  ┌───────────────────────────────────────────────────┐  │
│  │  CONTRACT CORPUS & HALLUCINATION MONITORING        │  │
│  │  Bedrock Knowledge Bases: S3 Vectors (default)     │  │
│  │  and Aurora pgvector (hierarchical, images)        │  │
│  │  Bedrock Evaluation Jobs → drift policy            │  │
│  │  EventBridge → CloudWatch audit log │ SNS alerts   │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Amazon Bedrock (Foundation Models)                │  │
│  │  S3 │ DynamoDB │ CloudWatch │ Cognito │ Lambda     │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
```

---

## 🤖 Agent System

| Agent | Role | Tools | Status |
|-------|------|-------|--------|
| 🎯 **Coordinator** | Orchestrates pipeline, delegates tasks, assembles results. This is the agent hosted on AgentCore Runtime | `ingest_documents`, `analyze_provisions`, `search_knowledge`, `generate_report`; on AgentCore also `fetch_deal_documents` and the Gateway tools | ✅ Stable |
| 📄 **Ingestion** | Parses PDF/DOCX, chunks into provisions | `parse_pdf`, `parse_docx`, `chunk_provisions` | ✅ Stable |
| 🔍 **Analysis** | Detects types, scores risk, finds gaps, compares | `detect_provision_type`, `score_risk`, `find_gaps`, `compare_across_documents` | ✅ Stable |
| 📚 **Knowledge** | Searches synthetic KB and the contract corpus, classifies domains, extracts citations | `search_synthetic_knowledge`, `search_contract_corpus`, `classify_domain`, `extract_citations` | ✅ Stable |
| 📊 **Reporting** | Builds reports, exports Excel/HTML | `build_risk_report`, `export_excel`, `export_html` | ✅ Stable |

---

## ✨ Core Capabilities

- 🔍 **Provision Detection** - 14 provision types identified via anchor patterns; section headings (`GOVERNING LAW.`, `Section 5.`, `ARTICLE VII`) stay attached to their clause
- 🏷️ **Contract-Type Detection** - Whole-word signals pick the NDA / lease / loan / merger / employment / license / supply checklist for each document
- 📊 **Risk Scoring** - Configurable rubrics with weighted signals (0–10 scale)
- ⚠️ **Gap Analysis** - Standard checklists for NDAs, leases, loans, mergers, employment, license, and supply agreements
- 🔄 **Cross-Document Comparison** - Inconsistency detection across governing law, liability caps, termination terms, compared **document-to-document** (never clause-to-clause within one file)
- 🗂️ **Per-Document Attribution** - Every risk score and gap names its source file, clause type, and a text excerpt, in the dashboard and in exports
- 🧯 **Resilient Batches** - Corrupt, password-protected, or scanned (image-only) files are reported as *not analyzed* while the rest of the batch completes
- 📚 **RAG Knowledge Search** - Synthetic legal knowledge base (Taylor658/synthetic-legal)
- 🩺 **Hallucination & Drift Monitoring** - Bedrock evaluation jobs check the contract Knowledge Base on demand (or on an optional EventBridge schedule); hallucinated answers are logged for review and reviewers are alerted when the drift policy is breached
- ⚡ **Hosted on Bedrock AgentCore** - The Coordinator runs on AgentCore Runtime with session Memory, Gateway tools over MCP, and a Cedar policy engine on every tool call
- 🗄️ **Managed Contract Corpus** - Contracts in S3 indexed by Bedrock Knowledge Bases: Amazon S3 Vectors today, with an Aurora PostgreSQL (pgvector) knowledge base beside it that adds hierarchical chunking and searchable image content (no OpenSearch)
- 📋 **Structured Reports** - Executive summary, risk assessment, gap analysis, comparison results
- 📥 **Export** - One-click download of Excel (with disclaimer tab) and HTML (with disclaimers on every page)
- ⚡ **SSE Streaming** - Real-time, per-document progress via Server-Sent Events; parsing and scoring run off the event loop so the server stays responsive
- 💰 **Financial Circuit Breaker** - Per-session token budget enforced at every LLM reasoning step; agents are hard-halted before runaway cost
- 🔁 **Reasoning Loop Detection** - Sliding-window detector halts agents stuck in repetitive, high-cost cycles
- 📡 **Phoenix Telemetry** - OpenTelemetry traces exported to a self-hosted Arize Phoenix instance for per-step token auditing
- 🛡️ **Session Isolation** - Cedar policies enforce per-user data access
- 🔒 **Upload Validation** - File type enforcement (PDF, DOCX, TXT) with size limits enforced while streaming to disk
- 🌐 **Production CORS** - Explicit origin allow-list; a wildcard (`*`) is honoured in development only and is **never** applied in production, and credentials are never paired with a wildcard
- 🧹 **Automatic Cleanup** - Uploads are removed after analysis; sessions, reports, and exports expire automatically or on `DELETE`
- 🚀 **Non-Blocking Telemetry** - Token auditing runs synchronously on each span (so the breaker can still halt the agent), while OTLP export to Phoenix is batched off the agent's call path — an unreachable Phoenix never stalls analysis
- 🧵 **Thread-Safe Knowledge Base** - Vector-store initialisation is lock-guarded, so concurrent first requests in FastAPI's threadpool can't open duplicate ChromaDB clients
- 🏎️ **Hot-Path Efficiency** - Detection and chunking regexes are compiled once at import; per-clause logging is `DEBUG`-level; parsers hold the document text once (per-page detail is opt-in via `include_details=True`)
- 🔤 **Portable Exports** - HTML reports are always written as UTF-8, independent of the host's locale

---

## 📁 Repository Layout

```
factor/
├── src/factor/              # Python backend
│   ├── agents/              # Strands Agent definitions
│   ├── harness/             # Financial-guardrail & Phoenix telemetry harness
│   ├── tools/               # @tool decorated functions + contract-type detection
│   ├── knowledge/           # ChromaDB vector store + dataset loader
│   ├── models/              # Pydantic data models
│   ├── runtime/             # AgentCore Runtime entrypoint (the hosted Coordinator)
│   ├── aws/                 # AgentCore Runtime/Memory/Gateway clients, Bedrock, Knowledge Base, S3, Cognito
│   ├── evaluation/          # Scheduled hallucination & drift monitor (Bedrock evaluation jobs)
│   ├── reporting/           # HTML report templates
│   ├── db/                  # Session store (thread-safe)
│   ├── app.py               # FastAPI + SSE streaming
│   └── config.py            # pydantic-settings
├── src/frontend/            # React 18 + TypeScript + Vite
│   ├── nginx.conf           # Production proxy: dashboard + /api → factor-api
│   └── src/
│       ├── components/      # Upload, Analysis, Report, shared
│       ├── hooks/           # useUpload, useAnalysis, useAgentStream
│       ├── api/             # API client
│       └── types/           # TypeScript types
├── tests/                   # pytest test suite
├── scripts/                 # Seed KB, corpus specs + sync, samples, deploy, benchmark
├── policies/                # Cedar policy files
├── data/                    # Provision definitions, risk rubric, samples, corpus specs
├── infra/                   # AWS CDK stacks
├── docker-compose.yml       # Self-hosted Arize Phoenix (telemetry)
└── docker/                  # API + Frontend Dockerfiles, docker-compose
```

---

## 💰 Financial-Guardrail & Telemetry Harness

When agents autonomously batch-analyze 100+ legal documents, the loop of reading, extracting, and comparing can lead to runaway token consumption. The harness wraps Bedrock AgentCore execution to **audit token input/output at every discrete reasoning step** and acts as a **financial circuit breaker** — ensuring the operating cost of the AI never outpaces the value of the analysis.

### How it works

```
Agent step → GuardedBedrockModel → CircuitBreaker.check()
                                       ├── SessionBudget   (token cost accounting)
                                       └── LoopDetector    (repetitive-cycle detection)
                                       ↓ trip → BudgetExceededError / ReasoningLoopError

OpenTelemetry span (gen_ai.usage.*) ─┬→ GuardrailSpanProcessor  (sync: feeds the breaker, no I/O)
                                     └→ BatchSpanProcessor      (async: OTLP export → Arize Phoenix)
```

The two span processors are deliberately separate: guardrail accounting must run **synchronously** on span end so a tripped breaker propagates up the agent's call stack, whereas the network export is **batched on a background thread** so an unreachable Phoenix endpoint can never block a reasoning step.

| Component | Responsibility |
|-----------|----------------|
| `SessionBudget` | Accumulates input/output token cost per session at the configured price (defaults $3 / $15 per 1M; set them to your model's current Bedrock price) |
| `LoopDetector` | Sliding-window detection of repeated reasoning actions |
| `CircuitBreaker` | Combines budget + step-limit + loop checks; raises to **hard-halt** the agent |
| `GuardedBedrockModel` | Proxy around `BedrockModel` that checks the breaker before every invocation |
| `FinancialGuardrail` | Singleton registry of per-session circuit breakers |
| `GuardrailSpanProcessor` | Extracts token counts from OTel spans and feeds the breaker — synchronous, no network I/O |
| `BatchSpanProcessor` + `OTLPSpanExporter` | Queues spans and ships them to Phoenix in the background |

When a breaker trips, the `/api/v1/analyze` SSE stream emits a `guardrail_halt` event with the session's cost, step count, and trip reason.

> 💡 **What counts as a step:** the breaker meters **LLM reasoning steps** (model calls and their token spend). The deterministic `/api/v1/analyze` pipeline — parsing, regex detection, and rubric scoring — makes no model calls, so it is never counted against `GUARDRAIL_MAX_STEPS`. A batch of 100 contracts with thousands of clauses runs to completion.

### Start Phoenix (self-hosted)

```bash
# Launch the Phoenix telemetry UI + OTLP collector
docker compose up -d phoenix

# Phoenix UI:        http://localhost:6006
# OTLP gRPC:         localhost:4317
```

### Configuration

| Env Var | Default | Description |
|---------|---------|-------------|
| `PHOENIX_ENABLED` | `true` | Enable OTLP export to Phoenix |
| `PHOENIX_OTLP_ENDPOINT` | `http://localhost:6006/v1/traces` | Phoenix trace collector endpoint |
| `GUARDRAIL_ENABLED` | `true` | Enable the financial circuit breaker |
| `GUARDRAIL_SESSION_BUDGET_USD` | `5.0` | Hard cost ceiling per analysis session |
| `GUARDRAIL_MAX_STEPS` | `200` | Maximum LLM reasoning steps per session |
| `GUARDRAIL_LOOP_WINDOW` | `10` | Sliding window size for loop detection |
| `GUARDRAIL_LOOP_THRESHOLD` | `5` | Repeat count within window that trips a loop |
| `GUARDRAIL_INPUT_COST_PER_1M` | `3.0` | Input token price (USD per 1M) |
| `GUARDRAIL_OUTPUT_COST_PER_1M` | `15.0` | Output token price (USD per 1M) |

---

## ⚡ Running on Amazon Bedrock AgentCore

The Coordinator agent runs on **Amazon Bedrock AgentCore**. It does not use classic Bedrock Agents (`AWS::Bedrock::Agent` / `InvokeAgent`); a test fails if that API ever appears in the code.

| AgentCore service | What Factor uses it for | Where |
|-------------------|-------------------------|-------|
| **Runtime** | Hosts the Coordinator as an arm64 container. Each session ID gets its own isolated microVM; responses stream back as events | `src/factor/runtime/app.py`, `docker/Dockerfile.agentcore` |
| **Memory** | Each turn is written as an event and read back at the start of the next invocation, so a conversation can be resumed | `src/factor/aws/memory.py` |
| **Gateway** | An MCP endpoint that serves two shared tools, `list_deal_documents` and `search_contract_corpus`, implemented by a Lambda target | `src/factor/aws/gateway.py`, `infra/lambda/corpus_tools/` |
| **Policy** | A Cedar policy engine attached to the Gateway. It is default-deny: a tool call succeeds only if a `permit` matches and no `forbid` does | `policies/gateway_tools.cedar` |
| **Observability** | The container starts under `opentelemetry-instrument` (AWS Distro for OpenTelemetry), which sends traces to CloudWatch; Runtime logs and metrics are automatic | `docker/Dockerfile.agentcore` |

### Request flow

```
POST /api/v1/agent/invoke            Factor API (FastAPI)
        │  InvokeAgentRuntime (bedrock-agentcore, SigV4)
        ▼
AgentCore Runtime                    factor.runtime.app  →  Coordinator agent (Strands)
        ├── AgentCore Memory         load earlier turns · store this turn
        ├── AgentCore Gateway (MCP)  corpus tools → Lambda   (Cedar policy engine decides)
        ├── S3 corpus                fetch_deal_documents downloads a deal room
        ├── Financial guardrail      every model call and tool call is metered
        └── Amazon Bedrock           Claude Sonnet 5.5
        ▼
text · tool · result  (or guardrail_halt)   streamed back as server-sent events
```

The financial guardrail runs inside the Runtime: token usage from every model call is charged to the session budget, identical repeated tool calls trip the loop detector, and a tripped breaker ends the stream with a `guardrail_halt` event.

`POST /api/v1/analyze` is a separate path. It runs the deterministic detection and scoring pipeline inside the API process and does not call a model or AgentCore.

### Deploy

```bash
# 1. Provision storage, the Knowledge Base, and the AgentCore resources.
#    CDK builds the arm64 agent image (Docker with buildx required) and pushes it to ECR.
cd infra && cdk deploy FactorStorage FactorKnowledgeBase FactorAgentCore

# 2. Write the stack outputs to .env.agentcore, then list the Gateway tools
#    and invoke the agent once
python scripts/deploy_agentcore.py --smoke-test

# 3. Analyze a deal room from the S3 corpus
curl -N -X POST localhost:8000/api/v1/agent/invoke \
  -H 'content-type: application/json' -d '{"deal_id": "deal_001"}'
```

Whatever runs the API needs permission to invoke the Runtime; the stack outputs a managed policy for that (`InvokeAgentPolicyArn`). To trial a policy change without blocking tool calls, deploy with `-c gateway_policy_mode=LOG_ONLY`.

Run the agent locally, without deploying, with `python -m factor.runtime.app` (serves `POST /invocations` and `GET /ping` on port 8080, the same contract AgentCore Runtime calls).

| Env Var | Default | Description |
|---------|---------|-------------|
| `AGENTCORE_RUNTIME_ARN` | *(empty)* | Runtime to invoke; `/api/v1/agent/invoke` returns 503 while empty |
| `AGENTCORE_RUNTIME_QUALIFIER` | `DEFAULT` | Runtime endpoint to call |
| `AGENTCORE_MEMORY_ID` | *(empty)* | Memory resource; conversation memory is off while empty |
| `AGENTCORE_GATEWAY_URL` | *(empty)* | Gateway MCP endpoint; Gateway tools are off while empty |

### What is and is not in place

- **Tested locally:** the Runtime entrypoint, including the `/ping` and `/invocations` contract and a run with a real Strands agent on a scripted model; the Memory, Gateway and Runtime clients against the real `bedrock-agentcore` API shapes; the Lambda tools; and the synthesized CloudFormation for every AgentCore resource.
- **Not yet done:** the stack has not been deployed to an AWS account from this repository, so the first `cdk deploy` is the real test of the IAM permissions and the Cedar policies.
- **Inbound auth is IAM.** The Runtime and the Gateway accept SigV4-signed calls. End users are authenticated by the API (Cognito), not by AgentCore Identity.
- **Memory is short-term only.** Turns are kept for 30 days; no long-term extraction strategy is configured.
- **Only the Coordinator is hosted.** The four specialist agents are defined with Strands but are not deployed as separate Runtimes; the Coordinator calls their tools directly.

---

## 🗄️ Managed Bedrock Path: Contract Corpus Knowledge Bases

The contract corpus is served through the managed Bedrock path. Documents live in S3, a Bedrock Knowledge Base parses and embeds them, and agents retrieve passages through a tool.

```
s3://<documents-bucket>/corpus/      contract corpus (PDF, DOCX, TXT)
        │  ingestion job
        ▼
Bedrock Knowledge Base               default parser · fixed-size chunks (512 tokens, 15% overlap)
        │  Titan Text Embeddings V2 (1024 dimensions)
        ▼
Amazon S3 Vectors index              cosine · float32
        │  bedrock:Retrieve
        ▼
search_contract_corpus tool          Knowledge Agent
```

### The vector store is S3 Vectors or Aurora, and cannot become OpenSearch

OpenSearch Serverless bills by the hour even when idle, and the Bedrock console's quick-create flow selects it. This repo never uses the console flow, and three things keep it that way:

| Safeguard | Where | What it does |
|-----------|-------|--------------|
| Explicit storage type | `infra/stacks/knowledge_base_stack.py` | Each Knowledge Base declares its storage type: `S3_VECTORS` with a vector bucket and index, or `RDS` with the Aurora cluster |
| Synth-time guard | `infra/stacks/guards.py` | `infra/app.py` calls `enforce_allowed_vector_stores(app)` before synthesis; it raises, so no template is written, if any Knowledge Base uses a storage type other than S3 Vectors or Aurora, or any OpenSearch resource appears in any stack |
| Tests in CI | `tests/test_infra/`, `tests/test_aurora_knowledge_base.py` | Assert the synthesized templates use only `S3_VECTORS` and `RDS`, contain no OpenSearch resource, and that the guard rejects an OpenSearch-backed Knowledge Base |

The application code only queries the Knowledge Base and starts ingestion jobs. It never creates one, so it cannot create one with a different vector store.

### Deploy and load the corpus

```bash
# 1. Provision the bucket, the Aurora cluster, and both Knowledge Bases
cd infra && cdk deploy FactorStorage FactorAurora FactorKnowledgeBase

# 2. Copy the stack outputs into the environment
export FACTOR_S3_BUCKET=<BucketName>
export BEDROCK_KNOWLEDGE_BASE_ID=<ActiveKnowledgeBaseId>
export BEDROCK_KB_DATA_SOURCE_ID=<ActiveDataSourceId>

# 3. Upload the corpus and run ingestion
python scripts/sync_corpus.py path/to/corpus --wait
```

Titan Text Embeddings V2 must be available to the account in the deployment Region. The S3 Vectors knowledge base uses the default text parser, so it has no parsing charge; the Aurora one uses a model to parse every document, which is charged per token (see below).

| Env Var | Default | Description |
|---------|---------|-------------|
| `BEDROCK_KNOWLEDGE_BASE_ID` | *(empty)* | Knowledge Base ID from the `FactorKnowledgeBase` stack (`ActiveKnowledgeBaseId`, or a specific one) |
| `BEDROCK_KB_DATA_SOURCE_ID` | *(empty)* | Data source ID, needed to start ingestion jobs |
| `BEDROCK_KB_NUMBER_OF_RESULTS` | `15` | Results requested per query. With hierarchical chunking, fewer can come back |
| `BEDROCK_KB_SEARCH_TYPE` | *(empty)* | `HYBRID` or `SEMANTIC`; empty lets Bedrock choose. Hybrid needs the Aurora knowledge base |
| `BEDROCK_KB_RETRY_BUDGET_SECONDS` | `75` | How long a call keeps retrying while a paused Aurora cluster resumes |
| `FACTOR_CORPUS_PREFIX` | `corpus/` | S3 prefix the Knowledge Base ingests from |

The synthetic legal reference dataset (Taylor658/synthetic-legal) still uses local ChromaDB; only the contract corpus goes through the Knowledge Base.

### Aurora knowledge base: hierarchical chunks and searchable images

A second knowledge base sits beside the S3 Vectors one, over the same documents. A knowledge base's storage and a data source's chunking cannot be changed after creation, so this is a new one, not a modification.

```
Ingestion   S3 corpus → Knowledge Bases (model parser, hierarchical chunks, Titan embeddings) → Aurora
            images extracted by the parser → multimodal storage bucket
Query       application → Knowledge Bases (Retrieve) → Aurora → parent chunks with S3 source references
```

| Part | Detail |
|------|--------|
| Vector store | Aurora PostgreSQL 16 Serverless v2 with pgvector, reached only through the RDS Data API. Isolated subnets, no public access, no NAT gateway, encrypted storage |
| Scaling | 0 to 4 ACU; pauses after 300 seconds idle, so an idle database bills storage only |
| Chunking | Hierarchical: 1,500-token parents, 300-token children, 60-token overlap. Search matches children and returns their parents |
| Parser | A foundation model reads each page, including charts and diagrams. Bedrock Data Automation can be selected instead |
| Images | Extracted images go to a separate multimodal bucket; results carry their locations in `image_uris` |
| Credentials | The admin password is managed by Secrets Manager; `bedrock_user` has its own generated secret. Neither is in the repository or the logs |
| Database setup | An idempotent migration (`infra/lambda/kb_schema`) creates the extension, schema, role, table and indexes before the knowledge base is created |

Every value is a setting in the `context` block of `infra/cdk.json`, overridable with `cdk deploy -c name=value`:

| Setting | Default | Meaning |
|---------|---------|---------|
| `active_knowledge_base` | `s3vectors` | Which knowledge base the agents and evaluation jobs use: `s3vectors` or `aurora` |
| `kb_parsing_strategy` | `BEDROCK_FOUNDATION_MODEL` | Or `BEDROCK_DATA_AUTOMATION` |
| `kb_parsing_model_id` | `us.anthropic.claude-sonnet-5-5` | Model that parses pages; must be one AWS supports for parsing in the Region |
| `kb_parent_chunk_tokens` / `kb_child_chunk_tokens` / `kb_chunk_overlap_tokens` | `1500` / `300` / `60` | Fixed once the data source is created |
| `kb_embedding_model_id` / `kb_embedding_dimension` / `kb_embedding_data_type` | `amazon.titan-embed-text-v2:0` / `1024` / `FLOAT32` | The table's vector size is created from the same setting |
| `kb_number_of_results` | `15` | Results the Gateway tool and evaluation jobs request |
| `kb_search_type` | *(empty)* | `HYBRID` to turn on hybrid search for the Gateway tool |
| `kb_retry_budget_seconds` / `kb_tool_timeout_seconds` | `75` / `90` | Retry budget for a paused database, and the tool Lambda timeout above it |
| `kb_metadata_filtering` | `false` | `true` applies the pgvector iterative-scan settings for filtered queries |
| `aurora_min_capacity_acu` / `aurora_max_capacity_acu` / `aurora_auto_pause_seconds` | `0` / `4` / `300` | Serverless v2 scaling and auto-pause |
| `aurora_engine_version` | `16.11` | Must be 16.3 or later, with pgvector 0.8.0 or later |
| `aurora_database_name` / `aurora_table_name` | `factor_kb` / `bedrock_integration.bedrock_kb` | |
| `aurora_deletion_protection` | `false` | Set `true` for production |

**A paused database.** The first query after a pause can fail while the cluster resumes. `Retrieve` and `StartIngestionJob` are retried with exponential backoff and jitter for up to 75 seconds, in the application and in the Gateway tool. Evaluation jobs call `RetrieveAndGenerate` inside Bedrock, where a retry cannot be added, so the monitor wakes the knowledge base with a retried `Retrieve` before it starts a job. Nothing in the application holds a database connection or polls it, because that would stop it from pausing.

**Load, verify, switch over, roll back.**

```bash
# Load the Aurora knowledge base (it ingests separately from the S3 Vectors one)
export BEDROCK_KNOWLEDGE_BASE_ID=<AuroraKnowledgeBaseId>
export BEDROCK_KB_DATA_SOURCE_ID=<AuroraDataSourceId>
python scripts/sync_corpus.py path/to/corpus --wait

# Check it: row count and vector size, a text answer, an image-only answer,
# extracted images, parent-sized chunks, auto-pause, and the first query after a pause
python scripts/verify_knowledge_base.py \
  --text-query "<a question answered in document text>"   --text-source <part of that file name> \
  --image-query "<a question answered only in an image>"  --image-source <part of that file name>

# Switch the agents and evaluation jobs over, or back
cd infra && cdk deploy --all -c active_knowledge_base=aurora
cd infra && cdk deploy --all -c active_knowledge_base=s3vectors
```

The image check matters: if the parser fails on a file, Bedrock falls back to text-only parsing, so ingestion can succeed while the image content is missing.

**Status.** The stacks synthesize and are covered by tests, and the parts of the migration that do not need pgvector were run against PostgreSQL 16. Nothing has been deployed, so ingestion, image search and auto-pause are unverified until `verify_knowledge_base.py` is run against a real account. The S3 Vectors knowledge base, its vector store and its permissions all remain in place.

### The corpus: 200 synthetic contracts in 20 deal rooms

The tooling for the corpus this path serves is described in [`data/corpus/`](data/corpus/README.md). Each document has a spec stating its type, parties, governing law, liability cap, present and deliberately missing provisions, and planted risk signals, so the specs are also the answer key for measuring detection, gap analysis, scoring, and cross-document comparison.

| Dimension | Mix |
|-----------|-----|
| Deal rooms | 20 × 10 documents |
| Document types | NDA, lease, loan, merger, employment, license, supply |
| Formats | 100 PDF · 70 DOCX · 30 TXT |
| Difficulty | 120 clean · 50 paraphrased · 20 decoy · 10 stress |
| Embedded images | 10 documents (5%), PDF and DOCX only |
| Cross-document conflicts | 16 deal rooms with planted conflicts · 4 consistent controls |

**Status:** the corpus has been built, and this repository publishes the tooling for it, not the corpus.

> 📌 **No corpus is distributed.** The contract documents, and the specs and question sets that act as their answer key, are maintained privately. They are not part of this repository and are not available on request. To use this path, **bring your own documents**: generate your own specs and build documents from them as described in [`data/corpus/`](data/corpus/README.md) (every run of the generator produces a different corpus), or load any folder of contracts you are entitled to use with `scripts/sync_corpus.py`.

---

## 🩺 Hallucination & Drift Monitoring

A legal assistant has to stay accurate after it ships. Factor checks itself with **Amazon Bedrock evaluation jobs**, with **Amazon EventBridge** handling the collection, logging, and alerting. Jobs run **on demand by default**, so they cost nothing until you start one, and can be put on a schedule when you want continuous coverage. In each run Bedrock asks the contract Knowledge Base a fixed set of questions with known answers, a judge model scores each answer, and anything that looks like a hallucination or a slide in quality is logged and sent to a reviewer.

### How it works

```
python scripts/run_evaluation.py        ──► Lambda  {"action": "start"}
  (or an optional EventBridge schedule)
                                             └─► Bedrock RAG evaluation job
                                                   • RetrieveAndGenerate on the Knowledge Base for each golden-set question
                                                   • judge model scores Faithfulness, Correctness, Completeness, citations
                                                   • results written to s3://<bucket>/evaluation/results/

EventBridge schedule (every 30 min)    ──► Lambda  {"action": "collect"}
                                             ├─► applies the drift policy to each finished job
                                             ├─► hallucinated answers ─► s3://<bucket>/evaluation/findings/<job>.jsonl
                                             ├─► run summary          ─► s3://<bucket>/evaluation/summaries/
                                             ├─► CloudWatch metrics   (namespace Factor/Evaluation)
                                             └─► event on the EventBridge bus (source factor.evaluation)

EventBridge rule: every event            ──► CloudWatch Logs  /aws/events/factor/hallucination-monitoring  (audit log, 1 year)
EventBridge rule: detections + failures  ──► SNS topic ──► reviewers (email)
```

> ℹ️ Bedrock does not publish an EventBridge event when an evaluation job finishes (it does for model-customization and batch-inference jobs), so a second schedule collects finished jobs instead of a state-change rule.

### On demand or scheduled

| Mode | How to choose it | Cost |
|------|------------------|------|
| 🖐️ **On demand** (default) | `cdk deploy FactorEvaluation`, then `python scripts/run_evaluation.py` whenever you want a check | Only the runs you start |
| 🗓️ Monthly | `cdk deploy FactorEvaluation -c evaluation_schedule=monthly` | 1 run a month (1st, 06:00 UTC) |
| 🗓️ Weekly | `-c evaluation_schedule=weekly` | 1 run a week (Monday, 06:00 UTC) |
| 🗓️ Daily | `-c evaluation_schedule=daily` | 1 run a day (06:00 UTC) |

A run costs one generator call plus several judge calls for each of the 120 golden-set questions. Everything else stays in place in every mode: the collector still runs every 30 minutes (a single list call when there is nothing to collect), so findings are logged and reviewers alerted automatically after an on-demand run too. Good moments for an on-demand run are after a model or prompt change, after re-ingesting the corpus, and before a release.

```bash
python scripts/run_evaluation.py             # start a run now
python scripts/run_evaluation.py --collect   # process a finished run immediately instead of waiting
```

### What counts as a hallucination, and what counts as drift

Bedrock only returns scores. The definition of drift lives in one place, the **drift policy** in `src/factor/evaluation/hallucination_monitor.py`, and its values are set as parameters of the `FactorEvaluation` stack:

| Policy setting | Default | Meaning |
|----------------|---------|---------|
| `faithfulness_threshold` | `0.75` | An answer scoring below this on Bedrock's `Builtin.Faithfulness` (0–1) is a **hallucination** |
| `max_hallucination_rate` | `0.05` | A run **breaches** when more than 5% of its answers are hallucinations |
| `min_faithfulness` | `0.85` | A run **breaches** when its mean faithfulness is below this floor |
| `drift_metrics` | Faithfulness, Correctness | Metrics compared against their baseline |
| `max_metric_drop` | `0.05` | A metric has **drifted** when it falls more than this below the mean of the previous 7 completed runs |

Each run gets a verdict, stored with the policy that produced it:

| Verdict | When | What happens |
|---------|------|--------------|
| ✅ `pass` | No hallucinated answers, no violations | Logged to the audit log only |
| 🔎 `review` | Some hallucinated answers, but within every limit | Logged, findings written, reviewers notified |
| 🚨 `breach` | Hallucination rate, faithfulness floor, or drift limit violated | Logged, findings written, reviewers notified |
| ❌ job failed | The Bedrock job failed or was stopped | Logged, reviewers notified |

Drift is measured against earlier runs, so it can only be judged from the second completed run onward. The baseline is the previous seven runs however far apart they were, so with on-demand runs it reflects your last seven checks.

### Where the logs go

| Record | Location | Contents |
|--------|----------|----------|
| Findings | `s3://<bucket>/evaluation/findings/<job>.jsonl` | One line per hallucinated answer: question, generated answer, reference answer, scores, and the judge's explanation |
| Run summary | `s3://<bucket>/evaluation/summaries/<job>.json` and `latest.json` | Scores, baseline, drift, violations, verdict, policy |
| Audit log | CloudWatch Logs `/aws/events/factor/hallucination-monitoring` | Every monitoring event, written by EventBridge |
| Metrics | CloudWatch namespace `Factor/Evaluation` | `HallucinationRate`, `Faithfulness`, `Correctness`, `FaithfulnessDrift`, `CorrectnessDrift`, `PolicyViolations`, `EvaluationJobFailures` |
| API | `GET /api/v1/evaluation/hallucination` and `/findings` | The latest summary and its findings |

### Deploy

```bash
# 1. Deploy with the reviewers who should be alerted (each confirms the SNS email subscription)
cd infra && cdk deploy FactorEvaluation -c alert_emails=reviewer@example.com

# 2. Build the golden question set from your own specs and upload it
export FACTOR_S3_BUCKET=<BucketName>
python scripts/generate_corpus_specs.py      # skip if you already have specs for your corpus
python scripts/build_eval_dataset.py --upload
```

The golden set (120 questions by default) is generated from your corpus specs, which are the answer key: governing law, liability caps, and clauses that were deliberately left out, where the only grounded answer is "it is not there". The generator and judge models are parameters of the stack (`generator_model`, `evaluator_model`); both must be enabled in the account, and the judge must be a model Bedrock supports as an evaluator.

> ⚠️ **Prerequisite:** the evaluation queries the contract Knowledge Base, so it produces meaningful scores only after you have loaded and ingested your own documents (see the corpus section above). No golden set is published here: it is an answer key, so it is written to a git-ignored folder. If your documents were not built from generated specs, write a golden set for them by hand in the same format. Run it once the corpus is loaded.

### When an alert arrives

1. Open the findings file named in the alert, or call `GET /api/v1/evaluation/hallucination/findings`, and read the flagged answers with the judge's explanations.
2. **Unsupported claims with good retrieval** point at the generator: check for a model or prompt change since the last clean run.
3. **Wrong or missing passages** point at retrieval: check that the last Knowledge Base ingestion succeeded (`scripts/sync_corpus.py --wait`) and that the corpus has not changed underneath the golden set.
4. **A golden answer that is itself out of date** means the corpus changed on purpose: regenerate and re-upload the golden set.
5. After a fix, run `python scripts/run_evaluation.py` to confirm it.

---

## 🏁 Getting Started

### Prerequisites

- ✅ Python 3.11+
- ✅ Node.js 20+
- ✅ AWS account with Bedrock access
- ✅ AWS CLI configured (`aws configure`)

### Installation

```bash
# Clone the repository
git clone https://github.com/ATaylorAerospace/Factor-AI.git
cd Factor-AI

# Create virtual environment
python -m venv .venv && source .venv/bin/activate

# Install Python dependencies
pip install -r requirements.txt

# …or install Factor as an editable package (with dev extras)
pip install -e ".[dev]"

# Seed the knowledge base
python scripts/seed_knowledge_base.py

# Start the API server
uvicorn factor.app:app --app-dir src --reload --port 8000
```

### Frontend

```bash
cd src/frontend
npm install
npm run dev
```

### Run Tests

```bash
pytest tests/ -v --cov=src/factor
```

---

## 🛠️ Technology Stack

| Layer | Technology | Purpose |
|-------|-----------|---------|
| 🤖 **Agent Framework** | Strands Agents SDK | Model-driven agents with @tool |
| 🧠 **Foundation Model** | Amazon Bedrock — Claude Sonnet 5.5 (`us.anthropic.claude-sonnet-5-5`, US geo inference profile) | Reasoning + tool-use |
| ⚡ **Agent Runtime** | Bedrock AgentCore Runtime (`bedrock-agentcore` SDK, arm64 container) | Hosts the Coordinator; one isolated session per conversation |
| 💾 **Agent Memory** | Bedrock AgentCore Memory (short-term events) | Conversation turns survive across invocations |
| 🔧 **Agent Gateway** | Bedrock AgentCore Gateway (MCP) + Lambda target | Shared corpus tools for agents |
| 🛡️ **Agent Policy** | AgentCore Policy engine (Cedar) on the Gateway | Allows or denies each tool call |
| 📊 **Observability** | AgentCore Observability (AWS Distro for OpenTelemetry → CloudWatch) | Traces, logs, metrics for the hosted agent |
| 📡 **AI Telemetry** | Arize Phoenix (OTLP, self-hosted) | Per-step token auditing + trace UI |
| 💰 **Cost Guardrail** | Custom circuit breaker harness | Budget + loop-detection hard halt |
| 🔐 **Identity** | IAM (SigV4) for Runtime and Gateway · Cognito for API users | Authentication |
| 🔢 **Embeddings** | sentence-transformers | Vector embeddings |
| 📚 **Vector Store (reference data)** | ChromaDB (local) | Synthetic legal dataset indexing |
| 🗄️ **Contract Corpus RAG** | Bedrock Knowledge Bases + Titan Text Embeddings V2, on Amazon S3 Vectors (default) or Aurora PostgreSQL Serverless v2 with pgvector | Managed ingestion, embedding, retrieval |
| 🩺 **Hallucination & Drift Monitoring** | Bedrock Evaluation Jobs + Amazon EventBridge + AWS Lambda | Judge-scored faithfulness checks, on demand or scheduled |
| 🔔 **Audit & Alerts** | CloudWatch Logs + CloudWatch Metrics + Amazon SNS | Findings log, metrics, reviewer notifications |
| ☁️ **Storage** | Amazon S3 | Document storage |
| 🗄️ **Metadata** | Amazon DynamoDB | Session + results |
| 📄 **Doc Parsing** | PyMuPDF + python-docx + pdfplumber | Text extraction |
| 🖥️ **Frontend** | React 18 + TypeScript + Vite + Tailwind | Dashboard |
| 📋 **Export** | openpyxl + Jinja2 | Reports |
| 🏗️ **IaC** | AWS CDK (Python) | Infrastructure |
| 🔄 **CI/CD** | GitHub Actions | Quality + deploy |

---

## ⚠️ Synthetic Dataset Disclaimer

> **⚠️ CRITICAL: THIS IS A SYNTHETIC DATASET - ALL CONTENT IS ARTIFICIALLY GENERATED**
>
> Factor's knowledge base is powered by the **Taylor658/synthetic-legal** dataset on HuggingFace (140,000 rows, MIT License).
>
> **ALL text in this dataset is synthetically generated and IS NOT legally accurate.** All citations, statutes, case references, legal problems, verified solutions, and pairings are synthetic constructs created through template-based randomization. **No citations, statutes, or case references in this dataset are real.**
>
> This dataset exists for **research, experimentation, and model training only.**

---

## 📊 API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/analyze` | Upload documents (PDF, DOCX, TXT) + stream the analysis (deterministic pipeline, runs in the API process) |
| `POST` | `/api/v1/agent/invoke` | Run the Coordinator agent on AgentCore Runtime and stream its events (`prompt`, optional `deal_id`, `session_id`) |
| `GET` | `/api/v1/agent/status` | Which AgentCore services this API is configured to use |
| `GET` | `/api/v1/sessions/{id}` | Session status (`processing` · `completed` · `halted` · `failed` · `cancelled`) + results |
| `DELETE` | `/api/v1/sessions/{id}` | Delete a session, its report, and exported files |
| `GET` | `/api/v1/sessions/{id}/trace` | Agent reasoning trace |
| `GET` | `/api/v1/reports/{session_id}` | Structured report |
| `GET` | `/api/v1/reports/{session_id}/export?format=excel\|html` | Download Excel/HTML as a file attachment |
| `GET` | `/api/v1/sessions/{id}/budget` | Real-time guardrail budget + token status |
| `GET` | `/api/v1/guardrail/status` | Guardrail config + all active sessions |
| `GET` | `/api/v1/evaluation/hallucination` | Latest hallucination/drift evaluation: scores, verdict, violations, and the policy applied |
| `GET` | `/api/v1/evaluation/hallucination/findings` | Hallucinated answers flagged for review (latest run, or `?job_name=`) |
| `GET` | `/api/v1/knowledge/search` | Search synthetic KB |
| `GET` | `/api/v1/knowledge/domains` | List legal domains |
| `GET` | `/api/v1/health` | Health check |

### 📡 Analysis Event Stream

`POST /api/v1/analyze` answers with a Server-Sent Events stream. Events are separated by a blank line (`\r\n\r\n`); a single event — especially the `report` — can span many network reads, so clients must buffer until the blank line before parsing.

| Event | When | Key fields |
|-------|------|------------|
| `session` | First event | `session_id` |
| `status` | Stage changes | `stage`: `ingestion` → `analysis` → `reporting` |
| `progress` | After each document in each stage | `stage`, `document`, `provisions_found` / `provisions_scored`, `gaps_found` |
| `document_skipped` | A file could not be read (corrupt, encrypted, or scanned with no text) | `document`, `reason` |
| `guardrail` | Breaker initialized / completed | budget and step status |
| `report` | Analysis finished | full report incl. `documents` and `skipped_documents` |
| `done` | Stream complete | `session_id` |
| `guardrail_halt` | Circuit breaker tripped | `reason`, `steps`, `total_cost_usd` |
| `error` | Unexpected failure (session marked `failed`) | `message`, `detail` |

### ⚙️ Session Settings

| Env Var | Default | Description |
|---------|---------|-------------|
| `FACTOR_SESSION_TTL_HOURS` | `24` | Sessions, reports, and exports older than this are removed |
| `FACTOR_MAX_SESSIONS` | `500` | Oldest sessions are evicted beyond this count |
| `FACTOR_MAX_UPLOAD_MB` | `50` | Per-file upload limit |
| `FACTOR_MAX_BATCH_SIZE` | `100` | Files per analysis batch |
| `FACTOR_ENV` | `development` | `development` · `staging` · `production` — controls CORS strictness |
| `FACTOR_ALLOWED_ORIGINS` | `*` | Comma-separated CORS origins. `*` is accepted only outside production; a production deployment must list explicit origins or no cross-origin requests are allowed |

---

## 🧪 Testing

```bash
# Run all tests with coverage
pytest tests/ -v --cov=src/factor

# Run specific test modules
pytest tests/test_tools/ -v          # Tool tests
pytest tests/test_agents/ -v         # Agent tests
pytest tests/test_knowledge/ -v      # Knowledge base tests
```

Tests cover:
- ✅ Each `@tool` function independently with assertions
- ✅ Agent creation with mocked Bedrock responses
- ✅ Synthetic dataset loading and metadata
- ✅ ChromaDB vector store operations
- ✅ Provision detection, scoring, and gap analysis
- ✅ Cross-document comparison and inconsistency detection
- ✅ Domain classification across 13 legal domains
- ✅ Citation extraction (cases, statutes, regulations)
- ✅ Report building, Excel export, and HTML export
- ✅ Financial guardrail: budget accounting, loop detection, circuit breaker trips
- ✅ Batch pipeline regressions: 250-clause batches, same-name uploads, unreadable and scanned files, unexpected-error events, file download, and session deletion
- ✅ Chunking of all-caps, `Section N.`, and `ARTICLE` headings; whole-word contract-type detection
- ✅ Session expiry and eviction
- ✅ Hallucination monitor: the Bedrock job request validated against boto3's API model, drift policy verdicts, findings log, EventBridge events, idempotent collection, and the EventBridge/SNS/IAM resources in the synthesized stack
- ✅ CORS settings: wildcard allowed in development, dropped in production, credentials never paired with `*`
- ✅ HTML export is byte-for-byte UTF-8; parsers return per-page detail only when asked
- ✅ Guardrail span processor feeds the breaker without performing any export
- ✅ Citation regex: party names never swallow the preceding sentence; linear-time on long capitalised prose
- ✅ AgentCore: the Runtime entrypoint over its real `/ping` and `/invocations` contract, a run with a real Strands agent on a scripted model, Memory events, SigV4-signed Gateway access, the Lambda tools, and every AgentCore resource in the synthesized stack
- ✅ No classic Bedrock Agents: the code never calls `InvokeAgent` and the stack has no `AWS::Bedrock::Agent`
- ✅ Aurora knowledge base: cluster, scaling, auto-pause, private networking and scoped permissions in the synthesized stacks; hierarchical chunking and the multimodal parser; the migration SQL; retries with backoff and jitter for a paused database; fewer results than requested; image references; and the one-setting switch between knowledge bases
- ✅ All outputs label synthetic content

> 🧮 **341 tests** run in CI on Python 3.11 and 3.12.

---

## 🚀 Deployment

### Docker

```bash
# Start both API and frontend services
docker compose -f docker/docker-compose.yml up --build

# Dashboard: http://localhost:3000   (nginx proxies /api/* to the API container)
# API:       http://localhost:8000
```

> 🔌 The frontend container runs **nginx**, which serves the built dashboard and proxies `/api/*` to `factor-api` with response buffering disabled, so analysis progress streams live.

### AWS CDK (AgentCore)

```bash
# Deploy everything, including the AgentCore Runtime, Memory, Gateway and policy engine
cd infra && cdk deploy --all

# Write the AgentCore stack outputs to .env.agentcore and run a smoke test
python scripts/deploy_agentcore.py --smoke-test
```

See [Running on Amazon Bedrock AgentCore](#-running-on-amazon-bedrock-agentcore) for what gets deployed.

---

## 🩹 Reliability & Accuracy Fixes

The latest release hardens the batch pipeline end to end. Each fix below is covered by a regression test.

| # | Area | Before | After |
|---|------|--------|-------|
| 1 | 💰 **Guardrail** | Every clause scored counted as a reasoning step, so batches of ~10 contracts hit `GUARDRAIL_MAX_STEPS` and halted with no report; the halt message always said `steps=0` | Only LLM steps are metered; the halt message reports the real step count |
| 2 | 🖥️ **Dashboard streaming** | Reports larger than one network read were dropped, leaving a blank screen; progress vanished on the first event; halts and errors were never shown | Events are buffered until complete; live per-stage progress; clear error panel with *Start over* |
| 3 | 🧯 **Unreadable files** | One corrupt PDF or `.doc` aborted the whole batch; scanned PDFs were reported as **low risk** while "missing" every clause | Bad files are listed under *Not analyzed* with a reason and the batch continues; `.doc` is rejected up front; an all-unreadable batch reports `unknown` risk |
| 4 | 🔍 **Clause detection** | `Section 1.` headings were never split and all-caps headings were cut off, so real clauses showed up as gaps; "indemnity" wasn't recognised | Headings stay with their clause; `Section`/`Article` split in any case; `indemnity` detected |
| 5 | 🗂️ **Document attribution** | Same-name uploads overwrote each other; results showed random IDs, with no document column | Every upload is kept (`Agreement.txt (2)`); results name their file, clause type, and excerpt |
| 6 | ⚡ **Server responsiveness** | Parsing and scoring ran on the event loop — a `/health` check waited **2.4 s** during a 100-contract batch | Work runs in worker threads — worst `/health` latency **0.28 s** during the same batch |
| 7 | 🔄 **Comparison** | Two clauses in *one* document were reported as a cross-document inconsistency; comparisons never appeared in the dashboard | Documents are compared to each other by name; a new *Cross-Document Inconsistencies* table |
| 8 | 📥 **Export** | Wrote to the server's disk and showed the server path in a popup | Real Excel/HTML downloads, available from the dashboard |
| 9 | 🐳 **Docker** | The dashboard container couldn't reach the API | nginx serves the UI and proxies `/api` |
| 10 | 🏷️ **Contract types** | The API always used the generic checklist; the agent classified a lease mentioning "calendar" as an NDA | Whole-word type detection drives the NDA/lease/loan/... checklists |
| 11 | 🧹 **Retention** | Sessions and reports were kept in memory and on disk forever | TTL + size-capped eviction and `DELETE /api/v1/sessions/{id}` |

### 🔧 Round 2 — Packaging, Security & Efficiency

A follow-up code review swept the whole backend. Every item below is covered by a regression test, and the suite grew from 105 to **142** tests.

#### 🐛 Bugs fixed

| # | Area | Before | After |
|---|------|--------|-------|
| 12 | 📦 **Packaging** | `pyproject.toml` carried both a PEP 639 `license = "MIT"` expression *and* the legacy license classifier, so modern setuptools refused to build — `pip install -e .` failed outright | Classifier removed; the package builds and installs as `pip install -e ".[dev]"` |
| 13 | 🧪 **Orphaned tests** | `tests/test_tools/test_citations` had no `.py` extension, so its six tests were never collected | Renamed; all citation tests run in CI |
| 14 | 🌐 **CORS** | The production guard was dead code — with the default `FACTOR_ALLOWED_ORIGINS=*`, production still answered with `Access-Control-Allow-Origin: *`; credentials were paired with the wildcard in dev (invalid per spec) | `*` is honoured only outside production; `allow_credentials` is derived from the origin list and never combined with `*` |
| 15 | 🔤 **HTML export** | Written with the host's locale encoding while declaring UTF-8 and containing `⚠️` — `UnicodeEncodeError` on Windows | Always written as UTF-8 |
| 16 | 📄 **PDF parsing** | `doc.close()` was not in a `finally`; a malformed page leaked the PyMuPDF handle | Parsed inside a `with fitz.open(...)` context manager |
| 17 | 📚 **Vector store** | `get_collection()` had no lock; two first requests in the FastAPI threadpool could open two `PersistentClient`s on the same directory | Creation is lock-guarded |
| 18 | 📑 **Citation regex** | Open-ended party-name pattern swallowed the preceding sentence into the plaintiff and backtracked quadratically on capitalised prose | Party names are bounded runs of capitalised tokens; reporter matching is token-based |

#### ⚡ Efficiency

| # | Area | Before | After |
|---|------|--------|-------|
| 19 | 📡 **Telemetry** | `GuardrailSpanProcessor` extended `SimpleSpanProcessor`, performing a **blocking HTTP export per span** on the agent's hot path — with Phoenix enabled by default and unreachable, every span stalled | Guardrail accounting is a pure synchronous processor; export moved to a `BatchSpanProcessor` on a background thread |
| 20 | 🔍 **Detection & chunking** | ~50 regexes re-parsed via `re.findall` / `re.search` for every clause; anchor labels rebuilt per call | All patterns compiled once at import |
| 21 | 📝 **Logging** | Two `INFO` lines per clause — thousands of lines on a 100-contract batch | Per-clause logs are `DEBUG`; per-document summaries stay at `INFO` |
| 22 | 🧠 **Parser memory** | `page_details` / `paragraph_details` duplicated the entire document text even though the pipeline only reads `text` | Detail is opt-in (`include_details=True`), halving peak memory per upload |

#### 🧹 Cleanups

- FastAPI startup migrated from the deprecated `@app.on_event("startup")` to a **lifespan** handler (no more deprecation warning in test runs)
- Deleted the empty stray `docs/test.py`
- Removed the Coordinator's pass-through `_infer_doc_type` wrapper and the guardrail's no-op `try/except … raise`
- `search_synthetic_knowledge` now delegates to `vectorstore.query` instead of re-implementing hit construction
- `init_phoenix_tracing` keeps the guardrail processor across repeat calls instead of returning `None`

### 🧭 Round 3 — Guardrail, Accuracy & Monitoring

Later review passes ran the analysis tools on awkward inputs instead of only reading the code, which surfaced wrong results in the reports themselves. The suite now stands at **250** tests.

#### 🐛 Bugs fixed

| # | Area | Before | After |
|---|------|--------|-------|
| 23 | 💰 **Guardrail bypass** | Strands 1.x calls `model.stream()` and `structured_output()`, which the guarded model did not intercept, so a tripped session kept spending tokens | Every model entry point checks the circuit breaker |
| 24 | 📊 **Risk scoring** | "No cure period" also earned the mitigating "cure period"; "uncapped" counted as "capped" | Each phrase counts once; signals no longer match inside longer words |
| 25 | ⚠️ **Gap analysis** | A clause headed `ENTIRE AGREEMENT; SEVERABILITY` was credited as one provision and the other reported missing | Every provision named in a heading counts |
| 26 | 🔄 **Liability caps** | An *unlimited* liability clause read as capped because its heading says "limitation" | Unlimited and uncapped clauses are uncapped; a cap with a carve-out is still a cap |
| 27 | 🌎 **Governing law** | Only 12 jurisdictions were known (Ohio vs Nevada went unflagged) and West Virginia read as Virginia | All US states plus common foreign jurisdictions, whole-word and longest-first; identical law-and-venue pairs are not flagged |
| 28 | 📥 **Export** | Concurrent downloads could read a half-written file; HTML cells showed Python lists such as `['a', 'b']` | Files are written then swapped in atomically; lists are joined and booleans read Yes/No |
| 29 | 🔌 **Disconnects** | A client leaving mid-analysis left the session `processing` until it expired | The session is marked `cancelled` |
| 30 | 🖥️ **Dashboard** | Rejected uploads vanished silently; progress could not reach 100% when files were skipped; the report page repeated the disclaimer and export buttons | Rejections are listed with a reason; progress excludes skipped files; no duplicates |
| 31 | 🏁 **Start command** | `uvicorn src.factor.app:app` failed with `ModuleNotFoundError` | `uvicorn factor.app:app --app-dir src` |

#### ✨ Added

| # | Area | What |
|---|------|------|
| 32 | 🩺 **Hallucination & drift monitoring** | Bedrock evaluation jobs against the contract Knowledge Base, an explicit drift policy, a findings log, and EventBridge-routed audit logging and reviewer alerts. Runs on demand by default; daily, weekly, or monthly by option |
| 33 | 🐳 **Docker builds** | `.dockerignore` files keep `.git`, uploads, reports, local env files, and host `node_modules` out of the images |
| 34 | 🔐 **IAM** | The agent role drops `AmazonBedrockFullAccess` for the model-invocation actions it needs |
| 35 | 🔒 **No published answer key** | Corpus specs, manifest, and golden question set are no longer in the repository and are git-ignored; the spec generator picks a new seed on every run |

---

## 🙏 Contributing

Contributions are welcome! Please see the [issue templates](.github/ISSUE_TEMPLATE/) for bug reports and feature requests.

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'feat: add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

---

## 👤 Author

**A Taylor** · 2026
[![Contact](https://img.shields.io/badge/Contact-Get%20In%20Touch-green.svg)](https://ataylor.getform.com/5w8wz)

---

## 📄 License

MIT © 2026 A Taylor
See [LICENSE](LICENSE) for details.
