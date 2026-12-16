# CS Agent

[简体中文](README.md) | **English**

CS Agent is a customer support framework for teams that combine automated answers with human service. A LangGraph workflow routes each message to a rule, a published FAQ, a guided procedure, or a knowledge search. It can also ask for clarification, hand the conversation to an agent, or decline a request when it cannot answer safely.

A published FAQ can go straight to the customer after the system checks its version and scope. **Answers generated from retrieved documents always go to an agent for review first.**

The repository includes the application source, database migrations, generic examples, and a local Docker Compose setup. You supply customer records, domain documents, and credentials. You can replace the customer data adapter, published content, and model providers independently.

## Getting started

- **Explore the code.** Start with [message intake](services/bff/messages.py), the [runtime graph](services/ai_runtime/graph.py), and [agent dispatch](services/bff/dispatch.py). You can read these without installing dependencies or building images.
- **Run locally.** Check the [requirements](#requirements), [configure the environment](#configuration), then [start the services](#initialize-and-start). A fresh installation has no default login. [Create a customer profile and accounts](#customer-profiles-and-accounts) before signing in.
- **Connect your own systems.** Provide customer data, business APIs, and approved support content. The bundled FAQs are enough to try the first conversation. Document retrieval requires a separately published knowledge base.

The workbench and sample FAQs use Chinese. The walkthrough below includes the exact labels and a sample question you can paste into the chat.

## Architecture

![Runtime topology showing how the browser, Nginx, application services, data stores, and model providers communicate](assets/runtime-topology.en.svg)

![Seven application layers and the access, safety, audit, and recovery controls that apply across them](assets/architecture-layers.en.svg)

| Component | Responsibility | Source |
| --- | --- | --- |
| Workbench | Customer chat and the support agent workspace | [`frontend/workbench`](frontend/workbench) |
| Nginx | TLS termination, static files, and reverse proxy | [`infra/docker/nginx`](infra/docker/nginx) |
| Backend for frontend (BFF) | Authentication, authorization, duplicate request handling, message storage, dispatch, human handoff, server-sent events (SSE), and final delivery checks | [`services/bff`](services/bff) |
| AI Runtime | LangGraph workflows, conversation context, intent routing, FAQ, SOP, RAG, and safety checks | [`services/ai_runtime`](services/ai_runtime) |
| Customer Data | Adapter for customer profiles and service records | [`services/customer_data`](services/customer_data) |
| Content | Review, publication, and active versions of FAQs, intents, procedures, and knowledge documents | [`services/content`](services/content) |
| Quality | Asynchronous quality records and analysis of completed runs | [`services/quality`](services/quality) |

PostgreSQL stores application records, published content, review decisions, and LangGraph checkpoints. Redis holds active version pointers and lookup tables for exact matches. Milvus stores the intent, FAQ, and document indexes, which can be rebuilt from the source content.

## How requests are handled

### Automated responses

- **FAQ.** A match selects a published answer. The runtime checks the version and whether the answer applies to the request.
- **Standard operating procedure (SOP).** A workflow collects required fields across turns, asks for confirmation, and pauses for human approval where required. The sample workflows do not write to external business systems.
- **Retrieval-augmented generation (RAG).** An FAQ lookup can fall back to document retrieval only when it returns no candidates and the request passes the eligibility checks. RAG is off by default. To enable it, publish approved documents and build their indexes. The agent reviews each draft before it reaches the customer.
- **Uncertainty and safety.** When evidence is insufficient or conflicting, the system can ask for clarification or stop safely. It must not claim that a protected action succeeded without a confirmed result.
- **Optional Jev comparison.** Jev can score the same intent candidates alongside the primary decision process. Its result is recorded for comparison and does not control routing by default.

### Human support

A request for a person enters the dispatch queue. The system tracks agent capacity, invitations, timeouts, reassignment, and release, and records changes for audit.

During a handoff, automatic replies pause. The agent can request a Copilot suggestion, edit it, and decide whether to send it. Closing the conversation releases the assignment and produces a structured summary the agent can edit and confirm.

### Accounts and sessions

Registration requires a match with an existing customer profile. The server verifies the match before activating the account. The browser cannot choose an arbitrary customer ID.

Access tokens are short-lived. The server rotates refresh tokens, detects reuse, and supports revocation. Signing out also takes the agent off duty.

## Requirements

Install Docker Desktop or Docker Engine with a Compose version that supports `include` and `--wait`. Run the commands below from the repository root. The first build needs access to the image, package, and model registries.

The [backend build](Dockerfile) installs Python dependencies and downloads `Qwen/Qwen3-Embedding-0.6B`. The [web build](Dockerfile.web) installs frontend dependencies and compiles the workbench. Deployment and account creation require no local Python, uv, Node.js, or OpenSSL installation.

## Configuration

```bash
cp -n .env.example .env
```

If you already have a `.env` file, compare it with the template and add missing settings. New deployments use the Compose project name `cs-agent-community`. For an existing deployment, check `docker compose ls` and keep its original `COMPOSE_PROJECT_NAME`. Changing it can start a separate instance with empty volumes.

If you run multiple instances on the same machine, assign distinct host ports. Containers use service names. Update the ports in `DATABASE_URL`, `REDIS_URL`, and `MILVUS_URI` only if you also run development scripts on the host.

If the MinIO image in an existing `.env` cannot be pulled, check `MINIO_IMAGE` against the [environment template](.env.example). Back up existing data before upgrading.

| Purpose | Settings |
| --- | --- |
| Authentication and internal requests | Generate separate random secrets for `BFF_JWT_SECRET` and `AI_RUNTIME_INTERNAL_TOKEN`. |
| Storage | Set `POSTGRES_PASSWORD` and `MINIO_ROOT_PASSWORD`. Use the same PostgreSQL password in `DATABASE_URL`. |
| Language model | Set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` for your provider. A successful rule or FAQ match does not verify the model connection. |
| Optional providers | Set `DASHSCOPE_API_KEY` for cloud reranking and `TYPESAFE_API_KEY` for Jev intent comparisons. |

Git ignores `.env`. Keep real credentials out of version control. To use RAG, configure generation and reranking in addition to publishing and indexing the documents.

`BFF_JWT_TTL_SECONDS` controls access token lifetime. `BFF_REFRESH_TTL_SECONDS` limits total session duration, and `BFF_REFRESH_IDLE_SECONDS` limits inactivity. The browser keeps the refresh token in the current tab's session storage. The database stores only a one-way digest.

## Initialize and start

After configuring `.env`, run the following command on first use and after source changes. For routine starts, use `docker compose up -d`.

```bash
docker compose up -d --build --wait
```

The [root Compose file](compose.yaml) loads the [service definitions](infra/docker/compose.yaml). Once the data services are ready, the one-time [bootstrap job](scripts/bootstrap_all.py) applies migrations. It publishes generic FAQs, policy answers, intents, and procedures and builds local embedding indexes only when PostgreSQL, Redis, and Milvus are empty. Migration records and built-in roles are exempt. The job reuses a complete installation.

Application services start after bootstrap succeeds. Run `docker compose ps -a` to see 11 long-running services and `bootstrap` with status `Exited (0)`. Follow progress in another terminal with `docker compose logs -f bootstrap`.

**If initialization fails**, check the logs, project name, and storage connections. Automatic import stops if existing data conflicts with release records, Redis pointers, or Milvus indexes. Back up the data and restore a consistent state before restarting. Avoid `down -v`, which removes named volumes.

Open <https://localhost:8443> and follow the next section to set up accounts. On first start, Nginx generates a self-signed certificate in a named volume. Expect a browser warning. <http://localhost:8080> redirects to the configured `NGINX_HTTPS_PORT`.

| Routine operation | Command |
| --- | --- |
| Start services or apply new runtime settings | `docker compose up -d` |
| Stop services and keep their containers and data | `docker compose stop` |
| Remove containers and networks but keep named volumes | `docker compose down` |

## Customer profiles and accounts

A **customer profile** identifies the person receiving support. A **login account** authenticates the person using the app. Registration links the two. If you try to register against an empty database, the server cannot find a matching profile.

The [database migration](infra/db/migrations/versions/0002_business_core.py) and [customer data models](services/customer_data/infrastructure/models.py) define the schema.

### 1. Create a local customer profile

Use this fictional example only in an isolated development database. For a deployment, import customer profiles from your own business system.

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

### 2. Create the customer login

Choose **one** of the following methods for this profile.

**Self-registration.** Select **客户注册** (Customer registration) on the login page. Choose a username and password, enter the exact display name `示例用户` and the last four digits `4821`, then follow the verification prompts. The profile must be active, unique, and unclaimed. The simulated verification code is for local development only. Use a separate verification channel in production.

**Administrator setup.** To create the account in advance, run this command instead.

```bash
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_customer_user \
  --username example_customer \
  --role CUSTOMER \
  --customer-id example_person
```

### 3. Create an agent and try a conversation

```bash
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_support_user \
  --username example_support \
  --role AGENT \
  --customer-id example_person
```

The identity commands prompt for a password. Repeat `--customer-id` to give an agent access to multiple customers. Reusing a subject ID updates the account and password.

1. Sign in as the customer and agent in separate browser sessions. In the agent workspace, open **人工接待** (Human support) and select **开始接待** (Go online).
2. As the customer, start a conversation and paste `忘记登录密码怎么办？` (“I forgot my password. What should I do?”). The published FAQ should direct you to the official password reset process.
3. Select **申请人工服务** (Request human support) and enter a reason. Accept the invitation as the agent and send a message. Check that it appears in the customer chat.

## Included content

- [`data/knowledge/faq_variants.json`](data/knowledge/faq_variants.json) contains alternative phrasings for the sample FAQs.
- [`scripts/bootstrap/`](scripts/bootstrap) contains the review, publication, and indexing steps.
- [`scripts/bootstrap_all.py`](scripts/bootstrap_all.py) runs those steps in order.

The default setup creates no customer records, logins, or domain knowledge base. Supply your own documents, parent passages, child chunks, and domain data when integrating RAG.

## Common checks

The first two checks run in containers. The optional source checks require uv and Node.js on the host.

```bash
# Check service status.
docker compose ps -a

# Check the database migration head.
docker compose run --rm --no-deps bootstrap -m alembic heads

# Check Python code.
uv run ruff check services shared prompts scripts infra/db/migrations

# Build the frontend.
npm --prefix frontend/workbench ci
npm --prefix frontend/workbench run build
```

For a failed request, check the BFF, AI Runtime, Customer Data, Quality, PostgreSQL, Redis, and Milvus logs and status together. The browser message alone may not identify the cause.

If a customer sees **等待接入** (Waiting for an agent), check the dispatch queue, current assignment, and event history. Verify that the agent has access to the customer, is online, and has capacity. An invitation may still be pending or may have expired and returned to the queue.

## Repository layout

```text
assets/                 Architecture diagrams
data/knowledge/         Sample FAQ phrasings
frontend/workbench/     Vue customer and agent interfaces
infra/db/               Alembic migrations
compose.yaml            Compose entry point
infra/docker/           Compose, Nginx, and local infrastructure
prompts/                Model prompts
scripts/bootstrap/      Content initialization
scripts/maintenance/    Maintenance and index rebuild tools
scripts/runtime/        Start and stop scripts
services/               Application services
shared/                 Shared contracts and utilities
```

## Branch workflow

Develop on `dev` and push changes there first. After review and verification, merge into `main` through a pull request or a controlled merge. Keep `main` ready for deployment or release. Do not commit secrets, runtime logs, or local caches to either branch.

## Production deployment

The local Compose setup is intended for development and single-host testing. Before deploying to production, take the following steps.

- Use managed secrets, trusted certificates, network isolation, and least-privilege accounts.
- Define access controls and audit requirements for customer data. Review which data may leave your environment when calling external model and decision providers.
- Set up monitoring, alerts, backups, recovery procedures, capacity planning, staged rollouts, and rollback.
- Calibrate retrieval thresholds and safety checks against your own content and traffic.
- For operations that change external systems, implement idempotency, status checks, compensating actions, and human review.

## License

[Apache License 2.0](LICENSE)
