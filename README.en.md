<div align="center">
  <img src="./assets/cs-agent-banner.webp" alt="A customer asks a question, the AI assistant drafts a reply with a reference, and a support agent reviews it" width="100%">
  <h1>CS Agent</h1>
  <p><strong>An open-source, production-minded multi-domain AI customer support and human-agent collaboration framework</strong></p>
</div>

<div align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python"></a>
  <a href="services/ai_runtime/graph.py"><img src="https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C" alt="LangGraph"></a>
  <a href="frontend/workbench"><img src="https://img.shields.io/badge/Workbench-Vue_3_+_TypeScript-42B883?logo=vuedotjs&amp;logoColor=white" alt="Vue 3"></a>
  <a href="compose.yaml"><img src="https://img.shields.io/badge/Deploy-Docker_Compose_One--Line-2496ED?logo=docker&amp;logoColor=white" alt="Docker"></a>
</div>

<div align="center">

[简体中文](README.md) | **English**

[Highlights](#key-highlights) · [Roadmap](#evolution-and-roadmap) · [Architecture](#architecture) · [Boundaries](#core-engineering-boundaries) · [Quick Start](#5-minute-quick-start) · [Development](#repository-layout-and-development) · [Production](#security-and-production-checklist)

</div>

---

> Most AI support demos are just a chat box wrapped around an LLM API—and break immediately under real operational constraints: **hallucinated policies that cannot be safely released, high latency and cost from routing every turn to an LLM, broken handoffs between bots and human agents, and zero audit trail or rollback when something goes wrong**.
>
> **CS Agent** is engineered from day one for **controllability, auditability, rollback safety, and seamless human-AI collaboration**. It delivers a complete end-to-end stack—**Customer Chat & Agent Workbench + BFF Security Gateway + Stateful LangGraph Runtime + Content Review & Publication + Queue Dispatch & Agent Copilot**—with industry-private knowledge and customer records stripped out so you can plug in your own data adapter, approved content, and model providers across e-commerce, SaaS, telecom, or enterprise support.

---

## Key Highlights

| Area | Engineering Design & Value |
| --- | --- |
| **3-Tier Intent Routing Funnel** | **Deterministic rules / Redis exact lookup → Milvus dual-threshold vector retrieval → LLM structured fallback + clarification**. Frequent standard questions resolve in milliseconds without invoking an LLM; multi-intent, underspecified, or low-confidence queries trigger controlled clarification instead of guessing. |
| **Dual-Mode Human-AI Collaboration & Live Diff Copilot** | In **automated mode**, AI orchestrates FAQ, SOP, RAG, clarification, and escalation. Once a **human agent takes over**, automatic replies pause immediately. Agents can request a stateless **AI Copilot** suggestion on demand, compare live character-level **edit diffs** while revising in the composer, and record the original AI draft plus adoption/edit status in the **辅助与小结** tab for QA feedback. |
| **Mandatory Human Approval & Output Gate** | Knowledge-grounded **RAG answers always stop as agent drafts** and must pass human review (approve / edit / reject) and unified output guardrails before reaching the customer. Protected SOP write actions also pause at explicit human approval gates so LLMs never mutate business facts directly. |
| **Versioned Content Governance & Rollback** | PostgreSQL stores authoritative content and version history while Redis and Milvus serve as rebuildable online projections. Every FAQ, intent, SOP, and RAG release follows **Draft → Review → Publish → Active Pointer Switch**, enabling instant rollback. |
| **Checkpointed Recovery & Self-Healing** | LangGraph persists multi-turn state and human interrupts in PostgreSQL checkpoints. A dedicated `bff-recovery` worker reconciles timed-out or unknown-outcome runs and automatically reclaims expired dispatch offers for reassignment. |
| **Zero Host Dependencies One-Line Startup** | Only **Docker** is required on the host—no local Python, uv, Node.js, or OpenSSL needed. The backend image bundles Python dependencies and `Qwen/Qwen3-Embedding-0.6B`; the web image compiles the frontend and auto-generates local dev TLS certs. One `docker compose up -d --build --wait` brings up the entire stack. |

---

## Evolution and Roadmap

CS Agent follows a deliberate progression: **build an auditable core loop first → harden platform governance and human-agent collaboration → add a visual operations & model control plane**.

### Phase 1: Auditable AI Support Core (Completed ✅)
Focused on making every customer message traceable, safe, and recoverable end to end:
- **Dual Workbench & BFF Gateway**: Vue 3 customer chat and agent workspace behind Nginx TLS, with authentication, object-level authorization, idempotent message intake, authoritative chat history, and SSE event streaming.
- **3-Tier Routing & Execution Engines**: Rules / Redis exact lookup → Milvus semantic search → LLM structured classification; versioned FAQ answer packages; stateful multi-turn SOP slot filling with approval gates; citation-checked RAG drafts with mandatory agent review.
- **Context Governance & Recovery**: LangGraph Postgres checkpoints, token budgeting and rolling summarization, `bff-recovery` timeout reconciliation, asynchronous quality logging, and optional **Jev shadow decision comparison**.

### Phase 2: Platform Foundation, Content Governance & Human Collaboration (Completed ✅)
Focused on real team workflows, account security, and zero-friction deployment:
- **Dispatch Queue & Human Takeover**: Agent presence, concurrent capacity limits, customer queuing, timed dispatch offers, automatic timeout reclamation, release, and transfer with immutable audit events; silent AI during takeover paired with an on-demand stateless **AI Copilot** (dedicated right-rail panel, live edit diff highlighting, and automatic preservation of original AI drafts + adoption status in **辅助与小结**).
- **Structured Wrap-Up**: Closing a conversation releases active assignments and generates an editable, confirmable structured service summary.
- **Hardened Identity & Sessions**: Server-side customer profile matching for self-registration (clients cannot supply arbitrary customer IDs); short-lived access tokens with refresh token rotation, revocation, and reuse detection; signing out takes agents off duty automatically.
- **Containerized Cold-Start Safety**: Independent content and index version tracking, empty-database bootstrap guards to prevent partial-state corruption, and fully containerized web builds + local TLS generation.

### Phase 3: Governance Console & Model Center (Planned 🚧)
Focused on visual operations, hot configuration, and deep observability:
- [ ] **Agent Operations Console & Unified Work-Item Routing**: Identity/role administration, customer authorization bindings, live capacity and queue dashboards; extend the dispatch core with a dedicated `REVIEW_TASK` queue (routing single-turn RAG/SOP reviews with claim locking and timeout reassignment without consuming full live-chat seats) plus a one-click escalation bridge into full human takeover.
- [ ] **Content & Hot-Config Release Center**: Visual authoring, review workflows, version diffing, one-click publishing, and rollback for FAQs, intent catalogs, SOP definitions, and RAG knowledge bases (strictly backed by server-side state machines—no UI bypass of review gates).
- [ ] **Model Center & Cost Observability**: Multi-provider routing configuration, prompt versioning, token usage and prefix-cache hit-rate dashboards, plus offline evaluation and shadow comparison orchestration.
- [ ] **Quality Feedback Flywheel**: Connect agent ratings, copilot edit deltas, and asynchronous quality reviews into an auditable continuous-improvement pipeline.

---

## Architecture

### Runtime Topology

![Runtime topology showing how the browser, Nginx, application services, data stores, and model providers communicate](assets/runtime-topology.en.svg)

### Layered Architecture

![Seven application layers and the access, safety, audit, and recovery controls that apply across them](assets/architecture-layers.en.svg)

### Core Components & Code Entry Points

Want to read the code before running containers? Start with **[message intake](services/bff/messages.py) → [runtime graph](services/ai_runtime/graph.py) → [agent dispatch](services/bff/dispatch.py)**—no local build required:

| Component | Responsibility | Source |
| --- | --- | --- |
| **Workbench** | Customer chat and support agent workspace (queues, dispatch, review, live chat, and Copilot) | [`frontend/workbench`](frontend/workbench) |
| **Nginx** | TLS termination, static asset serving, and reverse proxy | [`infra/docker/nginx`](infra/docker/nginx) |
| **BFF** | Auth, object authorization, idempotency, message & wrap-up storage, dispatch, SSE, and output gate | [`services/bff`](services/bff) |
| **AI Runtime** | LangGraph orchestration, context governance, 3-tier routing, FAQ, SOP, RAG, and safety checks | [`services/ai_runtime`](services/ai_runtime) |
| **Customer Data** | Generic adapter for customer profiles and service records (primary extension point for your backend) | [`services/customer_data`](services/customer_data) |
| **Content** | Review, publication, and active version pointers for FAQs, intents, SOPs, and RAG documents | [`services/content`](services/content) |
| **Quality** | Asynchronous quality evaluation records and completed-run analysis | [`services/quality`](services/quality) |

**Three-Store Separation**:
- **PostgreSQL**: Authoritative source for application records, customer profiles, published content versions, dispatch/review audits, and LangGraph checkpoints (schema defined in [`0002_business_core.py`](infra/db/migrations/versions/0002_business_core.py) and [`models.py`](services/customer_data/infrastructure/models.py)).
- **Redis**: Active release version pointers, exact FAQ lookup tables, and short-lived caches (rebuildable at any time).
- **Milvus** (backed internally by `etcd` and `MinIO`): Rebuildable vector indexes for intents, FAQs, and RAG chunks.

---

## Core Engineering Boundaries

CS Agent enforces strict invariants so automation never slips past operational controls:

- **Exact Policy First with Scope Checks**: FAQ hits load the published answer package and validate version and applicability scope. Document retrieval (RAG) is allowed only when FAQ lookup returns no candidates and eligibility checks pass.
- **Mandatory Human Gate for Generated Knowledge**: RAG is off by default and no domain documents are bundled. When enabled, generated drafts go exclusively to the agent review panel and cannot bypass the output gate. Insufficient or conflicting evidence falls back safely rather than fabricating certainty.
- **Protected Stateful Procedures**: SOP workflows handle multi-turn slot collection, confirmation, and approval pauses; bundled examples never perform writes against external systems.
- **Strict Separation Between Single-Turn Review and Live Takeover**: RAG draft review and SOP write approval are lightweight **HITL review gates** where AI retains session control and returns to automated handling immediately after review without consuming live-chat seats. Human takeover (`CONVERSATION_HANDOFF`) transfers full session control through the dispatch queue with concurrency limits, pausing automatic AI replies while Copilot suggestions remain opt-in and never auto-send; closing a conversation releases the slot and generates an editable wrap-up.
- **Non-Intrusive Shadow Evaluation**: Optional Jev intent scoring runs strictly in shadow mode for side-by-side comparison and does not alter live routing by default.
- **Strict Identity & Session Hygiene**: Self-registration requires matching an existing server-side customer profile; access tokens are short-lived while refresh tokens enforce rotation, revocation, and reuse detection; signing out takes agents off duty.

---

## 5-Minute Quick Start

> **UI Language Note**: The workbench UI and bundled generic sample FAQs use Chinese. Step 4 below provides the exact UI labels and a sample question you can paste directly.

### 1. Requirements

Install **Docker Desktop**, or Docker Engine with a Docker Compose version supporting `include` and `--wait`. Run all commands from the **repository root**.

> No local Python, uv, Node.js, or OpenSSL installation is required: [`Dockerfile`](Dockerfile) installs Python dependencies and downloads `Qwen/Qwen3-Embedding-0.6B`, while [`Dockerfile.web`](Dockerfile.web) builds the frontend and generates local dev TLS certificates automatically.

### 2. Configure `.env`

```bash
cp -n .env.example .env
```

Edit `.env` for your environment (`.env` is git-ignored; never commit real secrets):

| Group | Settings | Notes |
| --- | --- | --- |
| **Auth & Internal Secrets (Required)** | `BFF_JWT_SECRET`, `AI_RUNTIME_INTERNAL_TOKEN` | Generate independent random secrets for token signing and service-to-service auth |
| **Storage (Required)** | `POSTGRES_PASSWORD`, `MINIO_ROOT_PASSWORD`, `DATABASE_URL` | Use a long random hexadecimal password for PostgreSQL (Compose embeds it in the connection URL) and match it in `DATABASE_URL` |
| **Language Model (Recommended)** | `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | OpenAI-compatible endpoint; note that a rule or exact FAQ match does not verify your LLM connection |
| **Optional Providers** | `DASHSCOPE_API_KEY` / `TYPESAFE_API_KEY` | Cloud RAG reranking and Jev shadow intent comparison (both off by default) |

<details>
<summary>Expand: Multi-instance deployments, upgrades, and session token lifetimes</summary>

- **Project name & volumes**: New deployments default to `COMPOSE_PROJECT_NAME=cs-agent-community`. For an existing deployment, check `docker compose ls` and retain its original project name to avoid attaching to empty volumes. Assign distinct host ports when running multiple instances on one machine (update ports in `DATABASE_URL`, `REDIS_URL`, and `MILVUS_URI` only when running host-side dev scripts).
- **MinIO image updates**: If an existing `.env` points to an unpullable legacy MinIO tag, compare `MINIO_IMAGE` against [`.env.example`](.env.example) and back up data before upgrading.
- **Enabling RAG**: In addition to configuring generation and reranking keys, publish approved documents and build their Milvus indexes before turning RAG on.
- **Session lifetimes**: `BFF_JWT_TTL_SECONDS` sets access token lifetime; `BFF_REFRESH_TTL_SECONDS` and `BFF_REFRESH_IDLE_SECONDS` cap total duration and inactivity. The browser keeps refresh tokens only in the current tab's `sessionStorage`, while the database stores a one-way digest.

</details>

### 3. Build, Initialize, and Start

```bash
docker compose up -d --build --wait
```

This single command:
1. Loads [`infra/docker/compose.yaml`](infra/docker/compose.yaml) via [`compose.yaml`](compose.yaml) and starts PostgreSQL, Redis, etcd, MinIO, and Milvus;
2. Runs the one-time [`bootstrap`](scripts/bootstrap_all.py) job to apply migrations and—**only when PostgreSQL content tables, Redis, and Milvus are all empty**—publish generic sample FAQs, policy answers, intents, and SOPs and build local embedding indexes (existing complete installations are reused safely);
3. Starts all 11 long-running services, with Nginx generating a self-signed dev certificate into a named volume on first start.

> Initial vector indexing typically takes 1–3 minutes; follow progress in another terminal via `docker compose logs -f bootstrap`. Verify with `docker compose ps -a`: expect 10 `healthy` services, a running `bff-recovery` worker (no HTTP health port), and `bootstrap` at `Exited (0)`.  
> **URL**: <https://localhost:8443> (accept the self-signed dev certificate warning; <http://localhost:8080> redirects to HTTPS).

#### Routine Operations

| Operation | Command |
| --- | --- |
| Start services or apply updated config | `docker compose up -d` |
| Rebuild and start after source changes | `docker compose up -d --build --wait` |
| Stop services (keep containers & data) | `docker compose stop` |
| Remove containers & network (keep volumes) | `docker compose down` |

> ⚠️ If initialization fails due to partial or conflicting state, inspect `bootstrap` logs, project name, and storage consistency—**avoid `docker compose down -v`**, which deletes named volumes.

### 4. Create Sample Profiles & Accounts and Verify End-to-End

Fresh installations have **no default login credentials**. Self-registration links to an existing server-side customer profile:

**Step 1: Insert a fictional local customer profile** (local dev database only; production deployments sync from your own CRM/business system)

```bash
docker compose exec -T postgres \
  sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
INSERT INTO business.customer
    (customer_id, display_name, contact_last4, service_level, status)
VALUES
    ('example_person', '示例用户', '4821', 'STANDARD', 'ACTIVE')
ON CONFLICT (customer_id) DO NOTHING;
SQL
```

**Step 2: Create a customer account (choose A or B) and an agent account**
- **Option A (Self-registration UI)**: Open <https://localhost:8443>, switch to Registration, enter name `示例用户`, last 4 digits `4821`, choose a username/password, and complete the local dev verification code (replace with a real verification channel in production).
- **Option B (CLI provisioning)**: Prompts interactively for passwords (reusing `--subject-id` updates credentials; pass multiple `--customer-id` flags to bind multiple customers to one agent):

```bash
# Customer account (skip if you already registered via Option A)
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_customer_user \
  --username example_customer \
  --role CUSTOMER \
  --customer-id example_person

# Agent account bound to the sample customer
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_support_user \
  --username example_support \
  --role AGENT \
  --customer-id example_person
```

**Step 3: 1-Minute Two-Window Walkthrough**
1. Sign in as the customer and the agent in two separate browser sessions (normal + incognito). In the agent workspace under **人工接待**, click **开始接待** to go on duty.
2. **Test automated FAQ**: Start a new customer conversation and paste `忘记登录密码怎么办？` — confirm the reply guides the user to reset the password via official channels.
3. **Test dispatch, takeover & Copilot Diff**: Request human support as the customer → accept the offer as the agent → click **✦ 生成参考建议** to view the Copilot suggestion in the right-rail **AI建议** tab, fill it into the composer, edit a few words to observe live Diff highlighting, and send the reply. Check **辅助与小结** to see the preserved original AI draft with its adoption status, then end the conversation to review the structured wrap-up.

---

## Repository Layout and Development

<details>
<summary>Expand: Repository tree & bundled default content</summary>

```text
cs-agent/
├── assets/                 Architecture diagrams (ZH & EN)
├── compose.yaml            Root Docker Compose entry point
├── Dockerfile              Unified backend image (Python + Qwen3-Embedding-0.6B)
├── Dockerfile.web          Frontend build and Nginx TLS image
├── data/knowledge/         Generic sample FAQ variants (faq_variants.json)
├── frontend/workbench/     Vue 3 customer chat and agent workspace
├── infra/
│   ├── db/                 Alembic database migrations
│   └── docker/             Local Compose, Nginx, and infrastructure configs
├── prompts/                Centralized controlled prompts
├── scripts/
│   ├── bootstrap/          Empty-environment review, publish, and index helpers
│   ├── bootstrap_all.py    Unified cold-start entry point
│   ├── maintenance/        Index rebuild and operational utilities
│   └── runtime/            Start/stop helper scripts
├── services/               BFF / AI Runtime / Customer Data / Content / Quality
└── shared/                 Cross-service Pydantic contracts and shared utilities
```

**Bundled content**: Only generic sample FAQs ([`faq_variants.json`](data/knowledge/faq_variants.json)) and cold-start bootstrap scripts are included—no customer records, default credentials, or domain knowledge bases.

</details>

### Common Checks & Troubleshooting

```bash
# 1. Inside containers (no local Python / Node required)
docker compose ps -a                                            # Inspect service health
docker compose run --rm --no-deps bootstrap -m alembic heads    # Check Alembic migration head

# 2. Source development (requires local uv / Node.js)
uv run ruff check services shared prompts scripts infra/db/migrations
npm --prefix frontend/workbench ci && npm --prefix frontend/workbench run build
```

> **Troubleshooting tip**: Always cross-check BFF, AI Runtime, Customer Data, Quality, PostgreSQL, Redis, and Milvus rather than relying on UI messages alone. A "waiting for agent" status does not necessarily mean dispatch failed—check customer-agent authorization bindings, agent online status, remaining slot capacity, or pending offer timeouts.

### Branch Workflow

- `dev` is the active development branch; commit and push feature changes to `dev` first.
- Merge into `main` only through Pull Requests or reviewed controlled merges after verification.
- Keep `main` deployable and release-ready; never commit credentials, logs, or local caches to any branch.

---

## Security and Production Checklist

Local Docker Compose is built for evaluation and single-host development, **not production deployment**. Before going live:

- [ ] Replace local secrets and self-signed certs with a KMS/secrets manager, CA-issued TLS certificates, network isolation, and least-privilege DB accounts.
- [ ] Establish authorization, audit logging, and data-egress approvals for customer data, external LLMs, and decision services.
- [ ] Set up monitoring, alerts, backup/restore drills, capacity planning, canary rollouts, and rollback runbooks.
- [ ] Recalibrate vector retrieval thresholds, reranking gates, and safety guardrails against your own approved corpus and traffic.
- [ ] Add idempotency keys, status reconciliation, compensation flows, and human review gates before connecting real write APIs.

---

## License

Licensed under the [Apache License 2.0](LICENSE).
