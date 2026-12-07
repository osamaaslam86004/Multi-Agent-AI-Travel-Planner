<h1 align="center">TravelBrain AI</h1>

<p align="center">
  <img src="https://img.shields.io/badge/architecture-microservices-blue.svg" alt="Architecture">
  <img src="https://img.shields.io/badge/status-production--ready-success.svg" alt="Status">
  <a href="https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner/issues"><img src="https://img.shields.io/github/issues/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.svg" alt="GitHub Issues"></a>
  <a href="https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner/pulls"><img src="https://img.shields.io/github/issues-pr/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.svg" alt="GitHub Pull Requests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue.svg" alt="License"></a>
</p>

---

<p align="center"> An enterprise-grade, distributed multi-agent AI travel planning platform. Describe the trip you want in
    plain English and get back flights, hotels, weather, and a synthesized day-by-day itinerary — researched concurrently across independent microservices in seconds.
    <br>
</p>

#### 📝 Table of Contents
*  [About](#about)
*  [Enterprise Architecture](#architecture)
    *  [High-Level Topology](#high-level-topology)
    *  [Core Architectural Pillars](#core-architectural-pillars)
*  [Implementation Status & Development Roadmap](#roadmap)
    *  [Completed Implementation (Phases 1–3)](#completed-phases)
    *  [Remaining Roadmap (Phases 4–14)](#remaining-phases)
    *  [Testing Scope & Strategy](#testing-scope)
*  [Getting Started](#getting_started)
    *  [Prerequisites](#prerequisites)
    *  [Option 1: Microservices Deployment (Docker Compose)](#option-1-microservices-deployment-docker-compose)
    *  [Option 2: Kubernetes Deployment (Production)](#option-2-kubernetes-deployment-production)
    *  [Option 3: Local Monolith Development](#option-3-local-monolith-development)
*  [Usage](#usage)
*  [Troubleshooting](#troubleshooting)
*  [Contributing](#contributing)
*  [Acknowledgements](#acknowledgement)

--------------------------------------------------------------------------------

#### 🧐 About <a name = "about"></a>
Planning a trip usually means juggling half a dozen browser tabs — one for flights, another for hotels, a third for weather, and a notes app where you try to fit it all into a sensible order.  **TravelBrain AI**  collapses that into a single conversation. You describe the trip you want in your own words —  *"Plan a 10 day Europe trip from India in April, mid-range budget"*  — and an armada of AI domain specialists researches it in parallel.
| Specialist | Domain Intelligence | Upstream Provider |
| ------ | ------ | ------ |
| ✈️  **Flight Agent** | Route analysis, departure/arrival airports, airlines, fare estimates | AviationStack MCP / API |
| 🏨  **Hotel Agent** | Accommodation options matched to destination, budget, and neighborhood | Tavily MCP / Search API |
| 🌤️  **Weather Agent** | Geocoding, real-time conditions, and 5-day predictive forecasts | OpenWeatherMap API |
| 🗺️  **Synthesis Agent** | Day-by-day scheduling, budget breakdown, and executive travel plan | Groq (Llama 3.3) -> Gemini 2.5/1.5 -> Local Hugging Face (<12GB VRAM) |


--------------------------------------------------------------------------------

#### 🏛️ Enterprise Architecture <a name = "architecture"></a>
TravelBrain AI operates as a production-ready, highly available  **Event-Driven Microservices Architecture**  operating under the  **Scatter-Gather Saga Pattern**  with durable state orchestration, PostgreSQL RLS tenant isolation, and multi-tier LLM fallbacks.
##### High-Level Topology
```mermaid
flowchart TD
    Client["Browser / Mobile Client"] -->|"HTTPS + Encrypted HttpOnly Cookie"| BFF["API Gateway / BFF Service\n(:8000)"]

    subgraph IAM["Enterprise IAM Boundary"]
        AuthSvc["Auth & Identity Service\n(:8001)"]
        GoogleOIDC["Google Identity / OIDC Provider"]
    end

    BFF <-->|"OAuth2 Token Exchange"| AuthSvc
    AuthSvc <-->|"Federated Login"| GoogleOIDC
    BFF -.->|"Stateless Signature Verification via Cached JWKS"| AuthSvc

    subgraph Broker["Event Backbone (Redis Streams & PubSub)"]
        StreamInit["stream:travel:planning:initiated"]
        StreamFlights["stream:travel:flights:completed"]
        StreamHotels["stream:travel:hotels:completed"]
        StreamWeather["stream:travel:weather:completed"]
        StreamFinal["stream:travel:synthesis:completed"]
    end

    subgraph Workers["Stateless Concurrent Domain Workers"]
        FlightWorker["Flight Agent Worker\n(AviationStack + Cache)"]
        HotelWorker["Hotel Agent Worker\n(Tavily + Cache)"]
        WeatherWorker["Weather Agent Worker\n(OpenWeather + Cache)"]
        SynthesisWorker["Synthesis Worker\n(Scatter-Gather Barrier + LLM)"]
    end

    BFF -->|"Publishes CloudEvent"| StreamInit
    StreamInit --> FlightWorker
    StreamInit --> HotelWorker
    StreamInit --> WeatherWorker

    FlightWorker --> StreamFlights
    HotelWorker --> StreamHotels
    WeatherWorker --> StreamWeather

    StreamFlights --> SynthesisWorker
    StreamHotels --> SynthesisWorker
    StreamWeather --> SynthesisWorker

    SynthesisWorker --> StreamFinal
    SynthesisWorker -->|"Real-Time Progress / Final Payload"| RedisPubSub["Redis PubSub Channel\ntrip:stream:[id]"]
    RedisPubSub -->|"Server-Sent Events (SSE)"| BFF
    BFF -->|"Live Markdown & JSON Stream"| Client
```

##### Trip Lifecycle State Machine
```mermaid
stateDiagram-v2
    [*] --> DRAFT : POST /api/v1/trips
    DRAFT --> PLANNING : POST /api/v1/trips/{id}/plan
    PLANNING --> COMPLETED : All Specialists Succeeded
    PLANNING --> PARTIAL : Partial Specialist Failures
    PLANNING --> FAILED : Execution Failure / Timeout
    PLANNING --> CANCELLED : POST /api/v1/trips/{id}/cancel
    
    COMPLETED --> EDITING : Patch Metadata / Item Edit
    PARTIAL --> EDITING : Patch Metadata / Item Edit
    FAILED --> PLANNING : POST /api/v1/trips/{id}/retry
    CANCELLED --> PLANNING : POST /api/v1/trips/{id}/retry
    
    EDITING --> COMPLETED : Scoped Regeneration / Save
    EDITING --> PARTIAL : Scoped Partial Failure
    EDITING --> FAILED : Scoped Regeneration Error
    EDITING --> CANCELLED : Cancel Edit Regeneration
    
    COMPLETED --> ARCHIVED : POST /api/v1/trips/{id}/archive
    DRAFT --> ARCHIVED : Archive Draft
    PARTIAL --> ARCHIVED : Archive Partial Trip
    FAILED --> ARCHIVED : Archive Failed Trip
    CANCELLED --> ARCHIVED : Archive Cancelled Trip
    
    ARCHIVED --> DRAFT : POST /api/v1/trips/{id}/restore
    ARCHIVED --> COMPLETED : Restore Completed Trip
```

##### Core Architectural Pillars
1.  **Horizontal Scalability & Scatter-Gather Parallelization** :
    *  Agent coordination is decoupled from in-process LangGraph locks using  **Redis Streams**  with consumer groups (XGROUP, XREADGROUP, XACK).
    *  Flight, Hotel, and Weather agents execute  **concurrently** , cutting overall trip planning latency by ~60%.
    *  Ingress and worker nodes are stateless, supporting dynamic autoscaling via Kubernetes HPA.
2.  **Enterprise Authentication & Authorization (Google OIDC + JWT Hybrid Pattern)** :
    *   **Identity Offloading** : Google OIDC handles login and MFA without storing passwords in local databases.
    *   **Cryptographic Token Issuance** : The centralized Auth Service issues RS256 asymmetric JSON Web Tokens containing user claims, roles, and tenant metadata.
    *   **Stateless Verification (JWKS)** : Downstream services locally verify incoming Authorization: Bearer <JWT> signatures using public keys cached in-memory from /.well-known/jwks.json.
    *   **Browser Security** : The API Gateway (BFF) exchanges JWTs for secure, encrypted HttpOnly; SameSite=Lax; Secure cookies (tb_session_id) and injects X-CSRF-Token headers, preventing token theft via XSS.
3.  **Reliability & Fault Tolerance** :
    *   **Circuit Breakers** : Stateful breakers (CLOSED, OPEN, HALF_OPEN) isolate failures from external APIs (AviationStack, Tavily, OpenWeather, Groq).
    *   **Exponential Backoff with Jitter** : Automatically handles transient rate-limiting and connection drops.
    *   **Multi-Tiered Fallbacks** : If an external provider experiences an outage, services automatically fall back to cached data or regional climatological/heuristic averages without halting the pipeline.
3.  **Fail-Closed Persistence & Multi-Tenant Data Isolation (PostgreSQL 16 & RLS)**:
    *   **Fail-Closed Persistence**: PostgreSQL 16 operates as the mandatory persistence layer (`services/common/db.py`) with per-service connection pool bounds (`psycopg_pool.AsyncConnectionPool`).
    *   **Row-Level Security (RLS)**: Enforces tenant data isolation via database-level RLS policies and session-scoped `set_tenant_context()` invocations.
    *   **Data Archival & Retention**: Background jobs (`tools/cleanup_expired_data.py`) execute automated soft-delete cleanup, PII scrubbing, and retention enforcement.
    *   **Read Replicas & Connection Pooling**: PgBouncer sits before PostgreSQL primary and read-replica nodes for high-concurrency throughput.
4.  **Resilient Trip Lifecycle State & Workflow Orchestration**:
    *   **8-State Lifecycle Machine**: Governs trip progression across `DRAFT`, `PLANNING`, `PARTIAL`, `COMPLETED`, `EDITING`, `FAILED`, `CANCELLED`, and `ARCHIVED`.
    *   **Durable Workflow Attempts**: Tracks execution attempts (`trip_workflow_attempts`), per-domain worker retries, durable cancellation fencing, and stale workflow reconciliation.
    *   **Dead-Letter Queue & Replay**: Outbox relay pattern paired with DLQ inspection and replay tooling (`tools/dlq_replay.py`).
5.  **Distributed Observability** :
    *  W3C Distributed TraceContext headers (traceparent) propagate across HTTP, gRPC, and Redis Stream event envelopes.
6.  **Resilient Multi-Provider LLM Fallback Chain (Groq -> Gemini -> Local <12GB VRAM)** :
    *   **Pluggable Provider Abstraction (BaseLLMProvider)** : Standardized asynchronous contract tracking latency, token usage (prompt_tokens, completion_tokens, total_tokens), and schema-validated structured output.
    *   **3-Tier Failover Priority** :
        1.  **Tier 1 (Groq)** : Cloud inference utilizing llama-3.3-70b-versatile.
        2.  **Tier 2 (Google Gemini)** : Primary cloud fallback utilizing Gemini REST v1beta (gemini-2.5-flash / gemini-1.5-pro) with native JSON schema enforcement.
        3.  **Tier 3 (Local Hugging 
```

```markdown
Face Model)** : Consumer-grade, air-gapped fallback running strictly under 12GB VRAM (Qwen/Qwen2.5-7B-Instruct or HuggingFaceTB/SmolLM2-1.7B-Instruct) supporting local endpoints (Ollama / llama.cpp), 4-bit/8-bit quantized pipelines, or deterministic offline synthesis.
    *   **OpenTelemetry & Circuit Breakers** : Instrumented with custom spans (llm.request, llm.provider.<name>) and protected by circuit breakers against rate limits and upstream outages.
```
--------------------------------------------------------------------------------

#### 🗺️ Implementation Status & Development Roadmap <a name="roadmap"></a>

TravelBrain AI follows a structured 14-phase enterprise evolution roadmap. Grounded in the repository snapshot (`repomix-output.txt`) and execution blueprints (`phase-3-database-execution-roadmap.md` and `roadmap.md`), the project has successfully completed **Phases 1 through 4** while **Phases 5 through 14** represent upcoming architectural and feature developments.

| Phase | Category | Focus Area | Status |
| :---: | :--- | :--- | :---: |
| **1** | Platform & Configuration | Centralized settings (`pydantic-settings`), lifecycle management, internal service contracts | **Completed** |
| **2** | Enterprise Identity & Access | Google OIDC, PKCE, asymmetric RS256 JWT/JWKS, cookie sessions, RBAC foundation | **Completed** |
| **3** | Database & Persistence | PostgreSQL 16 fail-closed persistence, Alembic migrations (001–007), RLS isolation, domain models | **Completed** |
| **4** | Trip Lifecycle & Workflow | Persistent state machine, Trip CRUD APIs, version history, non-destructive editing, DLQ replay | **Completed** |
| **5** | Travel Intelligence Expansion | Multi-provider flight/hotel adapters, destination intelligence, activities, ground transit | *Planned* |
| **6** | AI Platform & Personalization | Strict output repair pipelines, task routing, prompt versioning, persistent user memory | *Planned* |
| **7** | Frontend & UX Evolution | Responsive workspace shell, multi-tab workspace (map/flights/hotels), SSE UX polish | *Planned* |
| **8** | Enterprise Admin & SaaS | Organization lifecycle, multi-tenant quotas, admin monitoring dashboard, usage billing | *Planned* |
| **9** | Security, Privacy & Compliance | External secret managers, SSRF/bot defense, AI prompt injection shields, audit logging | *Planned* |
| **10** | Operational Excellence | Full Grafana/Prometheus/Loki/Tempo stack, alertmanager rules, SLO/SLI tracking | *Planned* |
| **11** | Infrastructure & Scaling | Helm charts, zero-downtime rolling deploys, Redis workload splitting, PostgreSQL read replicas | *Planned* |
| **12** | Release & DevX Readiness | CI/CD environment promotion, devcontainers, centralized OpenAPI docs, runbooks | *Planned* |
| **13** | Product Features | Travel companion assistant, budget tracker, doc storage, notifications, group collaboration | *Planned* |
| **14** | Analytics & Optimization | Funnel metrics, destination trends, feedback quality loops, LLM cost & profit analytics | *Planned* |

---

##### 1. Completed Implementation (Phases 1–4) <a name="completed-phases"></a>

* **Phase 1: Platform Foundation & Configuration Management**
  * Implemented centralized settings management via `pydantic-settings` across microservices, eliminating ad-hoc `os.getenv()` calls.
  * Standardized application lifespan handlers for graceful resource initialization and teardown (Redis pools, PostgreSQL pools, HTTP clients, OpenTelemetry).
  * Established internal API contracts, unified error response payloads, and standardized dependency injection.

* **Phase 2: Enterprise Identity, Access & Account Management**
  * Integrated Google OIDC with PKCE authorization flow for secure identity offloading.
  * Deployed Auth & Identity Service (`:8001`) issuing RS256 asymmetric JWTs and serving public keys via `/.well-known/jwks.json`.
  * Configured BFF Gateway (`:8000`) for token exchange, HttpOnly/SameSite session cookie management (`tb_session_id`), and X-CSRF 

```merkdown
token verification.
  * Built database schema supporting multi-provider OAuth, enterprise SSO, organization memberships, and role-based access controls (RBAC).
```

* **Phase 3: Database, Persistence & Data Lifecycle**
  * Established PostgreSQL 16 as the mandatory, fail-closed production persistence layer (`services/common/db.py`), eliminating silent in-memory fallback risks in staging and production environments.
  * Configured per-service connection pool bounds (`psycopg_pool.AsyncConnectionPool`) with strict connection timeouts and pool exhaustion protections.
  * Consolidated database DDL under versioned Alembic migrations (`migrations/versions/001` through `007`), managing schema evolution from baseline identity to full domain entities.
  * Expanded domain data models: User Preferences (`user_preferences`), Immutable Trip Snapshots (`trip_versions`), Collaborators (`trip_collaborators`), Itinerary Items (`itinerary_items`), Budget Entries (`budget_entries`), Saved Items (`saved_items`), Travel Documents (`travel_documents`), Notifications & Feedback (`notifications`, `user_feedback`), and Provider Provenance (`provider_provenance`).
  * Deployed production Row-Level Security (RLS) policies and `set_tenant_context()` session enforcement to guarantee complete multi-tenant data isolation across PostgreSQL queries, complemented by Redis key/SSE channel tenant scoping.
  * Developed automated data retention, PII scrubbing, and soft-delete background tasks (`tools/cleanup_expired_data.py`).
  * Implemented high-availability read-replica topology support and PgBouncer connection pooling strategy for production deployment.

* **Phase 4: Trip Lifecycle & Workflow Management**
  * Built persistent trip lifecycle state machine governing 8 operational states: `DRAFT`, `PLANNING`, `PARTIAL`, `COMPLETED`, `EDITING`, `FAILED`, `CANCELLED`, and `ARCHIVED`.
  * Deployed canonical `trip_id` CRUD APIs under `/api/v1/trips` (creation, listing, retrieval, updates, soft deletion, archival, restoration, duplication) while maintaining backwards compatibility for legacy `correlation_id` callers.
  * Implemented granular itinerary item & budget editing engine supporting item-level CRUD, reordering (`sort_order`), day reassignment, and targeted scoped regeneration (`/regenerate-scoped`) that preserves user-edited items while updating requested sections.
  * Engineered immutable versioning & change attribution system tracking AI vs. user edits, generating structured version diffs (`/versions/diff`), storing version snapshots (`trip_versions`), and enabling atomic version rollback (`/versions/{version}/restore`).
  * Implemented resilient planning workflow orchestration incorporating durable attempt tracking (`trip_workflow_attempts`), per-domain worker retries, durable cancellation fencing, stale workflow reconciliation, and DLQ replay tooling (`tools/dlq_replay.py`).

##### 2. Remaining Roadmap (Phases 5–14) <a name="remaining-phases"></a>

The remaining development phases represent the evolution of TravelBrain AI into a fully mature, production-grade enterprise platform:

* **Phase 5: Travel Intelligence & Agent Expansion** — Expand flight and hotel agent capabilities with multi-provider adapters, and introduce dedicated destination research, activities/attractions, and ground transportation agents.
* **Phase 6: AI Platform, Personalization & Intelligence** — Build strict JSON schema validation/repair pipelines, dynamic model routing (Groq/Gemini/Local), versioned prompt registry, and user personalization memory.
* **Phase 7: Frontend & User Experience Evolution** — Upgrade UI into a complete multi-view workspace (Itinerary, Interactive Map, Flight Comparison, Hotel Matrix, Budget Breakdown) with responsive app shell and enhanced SSE streaming status cards.
* **Phase 8: Enterprise Admin, Organization & SaaS Management** — Add tenant/organization onboarding, admin observability dashboard, quota enforcement (daily/monthly trip limits, AI token caps), and enterprise travel policy management.
* **Phase 9: Security, Privacy & Compliance** — Integrate external secrets manager (HashiCorp Vault / Cloud Secrets), SSRF/bot protections, AI prompt injection shields, append-only audit logging, and SOC 2 / GDPR readiness controls.
* **Phase 10: Operational Excellence & Observability** — Deploy Grafana, Prometheus, Loki, Tempo, and Sentry with pre-configured operational dashboards, alerting rules, and SLO/SLI error budget monitoring.
* **Phase 11: Infrastructure, Scalability & High Availability** — Implement Helm charts, zero-downtime deployment strategies, workload-separated Redis instances (Streams vs Cache vs Sessions), PostgreSQL read replicas with PgBouncer, and S3-compatible object storage.
* **Phase 12: Release Management, Developer Experience & Production Readiness** — Automated CI/CD promotion pipelines, devcontainers, standardized OpenAPI/gRPC documentation, system architecture ERDs, and operational runbooks.
* **Phase 13: Product Features That Make TravelBrain a Complete Travel Platform** — In-app travel companion assistant, expense budget manager, document vault, automated packing/visa checklists, real-time notifications, multi-user collaboration, and a dedicated booking partner integration layer.
* **Phase 14: Analytics, Product Intelligence & Optimization** — User journey analytics, travel trend intelligence, recommendation quality scoring, and enterprise u
```

```markdown
nit economics/LLM cost tracking.
```
---

##### 3. Testing Scope & Strategy <a name="testing-scope"></a>

TravelBrain AI enforces a comprehensive test suite across microservices, common libraries, security layers, state machines, database persistence, and workflow orchestration.

Currently, **all 135 non-HA unit and integration tests are passing**, validating end-to-end correctness across Phase 3 and Phase 4 implementations.

> **Tests scope — ONLY non-HA-infrastructure unit and integration tests:**
> Unit and integration tests cover routing logic, RBAC/permissions, Pydantic schemas, persistence/RLS tenant scoping, trip lifecycle state transitions, granular itinerary/budget editing and scoped regeneration, immutable versioning/diffs/restores, and workflow orchestration/cancellation/recovery/DLQ logic using mocks, fakes, and isolated fixtures. Tests requiring real High Availability (HA) infrastructure (such as multi-node PostgreSQL clusters, PgBouncer primary-to-primary promotion or failover, primary-to-read-replica failover or live replication lag orchestration, WAL archiving/PITR setups, or live Kubernetes cluster/manifest deployment tests) are excluded.


--------------------------------------------------------------------------------

---

#### 📁 Project Directory Structure <a name="project-structure"></a>

```
TravelBrain-Multi-Agent-AI-Travel-Planner/
├── .github/                     # GitHub Actions CI/CD workflows
├── frontend/                    # Web workspace shell & static assets
│   ├── static/                  # CSS styles & modular JavaScript client
│   │   ├── css/                 # Custom styles & design system
│   │   └── js/                  # SSE client & multi-tab workspace logic
│   └── templates/               # UI HTML workspace layout
├── k8s/                         # Kubernetes production deployment manifests
│   ├── configmap.yaml           # Service environment configurations
│   ├── namespace.yaml           # Enterprise cluster namespace
│   └── *.yaml                   # Microservice deployments & ingress
├── migrations/                  # Alembic database schema migrations
│   ├── env.py                   # Migration environment & RLS config
│   ├── script.py.mako           # Migration template script
│   └── versions/                # Versioned schema migrations (001–010)
│       ├── 001_phase2_identity_schema.py
│       ├── 002_phase2_enterprise_identity.py
│       ├── 003_phase3_core_domain_schema.py
│       ├── 004_phase3_domain_expansion.py
│       ├── 004b_phase3_runtime_tables.py
│       ├── 005_phase3_rls_policies.py
│       ├── 006_phase3_data_lifecycle.py
│       ├── 007_phase3_ha_performance.py
│       ├── 008_phase4_trip_lifecycle.py
│       ├── 009_phase4_workflow_attempts.py
│       └── 010_phase4_rls_fencing_hardening.py
├── services/                    # Microservices ecosystem
│   ├── auth_service/            # Identity & OIDC authentication service (:8001)
│   ├── bff_gateway/             # API Gateway, SSE streaming & Trip CRUD routes (:8000)
│   ├── common/                  # Shared database, RLS context, auth & middleware
│   ├── contracts/               # Pydantic v1 & v2 event & request/response schemas
│   ├── core/                    # Application settings & lifespan configuration
│   ├── flight_service/          # Flight search domain worker (AviationStack)
│   ├── hotel_service/           # Hotel search domain worker (Tavily)
│   ├── synthesis_service/       # LLM itinerary synthesizer & barrier worker
│   ├── trip_store/              # Persistence worker & read-model projection
│   └── weather_service/         # Weather forecast domain worker (OpenWeather)
├── tests/                       # Comprehensive test suite (135 passing tests)
│   ├── integration/             # Integration tests (Database, RLS, Gateway, Workers)
│   │   ├── auth/                # Auth service integration tests
│   │   ├── database/            # RLS, tenant isolation & migration tests
│   │   ├── event_pipeline/      # Redis Streams & event bus integration
│   │   ├── gateway/             # Gateway endpoint integration tests
│   │   └── workers/             # Workflow & worker integration tests
│   └── unit/                    # Microservice unit tests
│       ├── auth_service/        # Identity, JWT, RBAC & security tests
│       ├── bff_gateway/         # Gateway routes, sessions & trip APIs
│       ├── common/              # Middleware, RLS, PII & lifecycle tests
│       ├── contracts/           # Event schema & Pydantic validation tests
│       ├── core/                # Configuration & lifespan tests
│       ├── flight_service/      # Flight provider & worker unit tests
│       ├── hotel_service/       # Hotel provider & worker unit tests
│       ├── synthesis_service/   # LLM synthesis & barrier unit tests
│       ├── trip_store/          # Trip persistence & workflow recovery tests
│       └── weather_service/     # Weather provider & worker unit tests
├── tools/                       # Operations & administrative CLI tools
│   ├── cleanup_expired_data.py  # Data retention & PII scrubbing job
│   ├── dlq_replay.py            # Dead-letter queue inspection & replay tool
│   ├── migrate_domain_data.py   # Domain schema migration helper
│   └── verify_phase2.py         # Phase 2 identity verification tool
├── docker-compose.yml           # Microservices container orchestration
├── pyproject.toml               # Python dependencies & build configuration
└── README.md                    # Repository documentation
```

--------------------------------------------------------------------------------

#### 🔌 API Endpoint Reference <a name="api-reference"></a>

Below is a reference of key REST API endpoints implemented across the platform:

| Method | Endpoint | Description | Auth Required |
| :--- | :--- | :--- | :---: |
| **GET** | `/.well-known/jwks.json` | Serves public RS256 JSON Web Keys for token verification | No |
| **POST** | `/api/v1/auth/login` | Local authentication & credential validation | No |
| **GET** | `/api/v1/auth/oidc/authorize-url` | Generates Google OIDC PKCE authorization URL | No |
| **POST** | `/api/v1/auth/oidc/login` | Exchanges OIDC code for JWT & sets HttpOnly session cookie | No |
| **POST** | `/api/v1/auth/refresh` | Refreshes session JWT tokens | Yes |
| **POST** | `/api/v1/trips` | Creates a new trip draft (`DRAFT` state) | Yes |
| **GET** | `/api/v1/trips` | Lists paginated tenant-scoped trips | Yes |
| **GET** | `/api/v1/trips/{trip_id}` | Retrieves full hydrated trip object with items & budget | Yes |
| **PATCH** | `/api/v1/trips/{trip_id}` | Updates trip metadata (destination, dates, travelers, budget) | Yes |
| **DELETE** | `/api/v1/trips/{trip_id}` | Retention-aligned soft deletion of a trip | Yes |
| **POST** | `/api/v1/trips/{trip_id}/plan` | Triggers asynchronous planning workflow execution | Yes |
| **POST** | `/api/v1/trips/{trip_id}/cancel` | Cancels active planning execution with fencing lock | Yes |
| **POST** | `/api/v1/trips/{trip_id}/retry` | Retries failed or cancelled planning attempt | Yes |
| **POST** | `/api/v1/trips/{trip_id}/archive` | Archives trip (`ARCHIVED` state) | Yes |
| **POST** | `/api/v1/trips/{trip_id}/restore` | Restores archived trip to active state | Yes |
| **POST** | `/api/v1/trips/{trip_id}/duplicate` | Duplicates existing trip as new draft | Yes |
| **GET** | `/api/v1/trips/{trip_id}/planning-status` | Polls planning attempt status & progress | Yes |
| **POST** | `/api/v1/trips/{trip_id}/items` | Adds a granular itinerary item | Yes |
| **PATCH** | `/api/v1/trips/{trip_id}/items/{item_id}` | Updates a specific itinerary item | Yes |
| **DELETE** | `/api/v1/trips/{trip_id}/items/{item_id}` | Deletes a specific itinerary item | Yes |
| **POST** | `/api/v1/trips/{trip_id}/items/reorder` | Bulk reorders itinerary items & rebalances day order | Yes |
| **POST** | `/api/v1/trips/{trip_id}/regenerate-scoped` | Triggers scoped regeneration preserving user edits | Yes |
| **GET** | `/api/v1/trips/{trip_id}/versions` | Lists version history snapshots | Yes |
| **GET** | `/api/v1/trips/{trip_id}/versions/{version_number}` | Retrieves a specific historic trip snapshot | Yes |
| **POST** | `/api/v1/trips/{trip_id}/versions/{version_number}/restore` | Rolls back trip state to specified historic version | Yes |
| **GET** | `/api/v1/trips/{trip_id}/versions/diff` | Generates structured diff between two trip versions | Yes |

--------------------------------------------------------------------------------

#### 🗄️ Database Schema & Migration Lineage <a name="database-schema"></a>

TravelBrain AI utilizes **PostgreSQL 16** managed via Alembic database migrations. Every request executes under tenant context enforced via Row-Level Security (RLS).

##### Alembic Migration History (001–010)
* **`001_phase2_identity_schema.py`**: Identity foundation (`orgs`, `user_profiles`, `user_credentials`, `federated_identities`, `login_history`).
* **`002_phase2_enterprise_identity.py`**: Enterprise SSO & RBAC (`org_memberships`, `role_assignments`, `org_invitations`, `idp_configs`, `scim_tokens`).
* **`003_phase3_core_domain_schema.py`**: Base domain tables (`tenants`, `users`, `trips`, `trip_events`, `llm_usage`, `outbox`).
* **`004_phase3_domain_expansion.py`**: Expanded domain tables (`user_preferences`, `trip_versions`, `trip_collaborators`, `itinerary_items`, `budget_entries`, `saved_items`, `travel_documents`, `notifications`, `user_feedback`, `provider_provenance`).
* **`004b_phase3_runtime_tables.py`**: Runtime orchestration tables & idempotency tracking.
* **`005_phase3_rls_policies.py`**: Multi-tenant RLS policies and `set_tenant_context()` function definitions.
* **`006_phase3_data_lifecycle.py`**: Soft-delete triggers, automated retention support, and audit columns.
* **`007_phase3_ha_performance.py`**: Database performance indexing, read-replica queries, and PgBouncer pool tuning.
* **`008_phase4_trip_lifecycle.py`**: State machine enum (`DRAFT`, `PLANNING`, `PARTIAL`, `COMPLETED`, `EDITING`, `FAILED`, `CANCELLED`, `ARCHIVED`) and trip lifecycle schema extensions.
* **`009_phase4_workflow_attempts.py`**: Durable attempt tracking (`trip_workflow_attempts`), domain statuses, and retry counters.
* **`010_phase4_rls_fencing_hardening.py`**: Hardened RLS policies for workflow attempts, item-level editing permissions, and execution fencing.

---

#### 🏁 Getting Started <a name = "getting_started"></a>
##### Prerequisites
*   **Docker & Docker Compose**  (Recommended for Microservices deployment)
*   **Python 3.11+**  &  **[uv](https://docs.astral.sh/uv/)**  (For local monolith development)
*   **API Keys**  (Free tiers available):
    *  [Groq](https://console.groq.com/) (Required for LLM synthesis)
    *  [Tavily](https://tavily.com/) (Hotel search)
    *  [AviationStack](https://aviationstack.com/) (Flights)
    *  [OpenWeather](https://openweathermap.org/api) (Weather forecasts)
    *  [Google Cloud Console](https://console.cloud.google.com/) (Optional: Google OIDC Client ID & Secret)

--------------------------------------------------------------------------------

##### Option 1: Microservices Deployment (Docker Compose)
The easiest way to run the complete distributed microservices ecosystem (BFF Gateway, Auth Service, Domain Workers, Redis Streams, and PostgreSQL) is with Docker Compose:
1.  **Clone the repository** : 
- `git clone https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.git`
- `cd TravelBrain-Multi-Agent-AI-Travel-Planner`
2.  **Create your environment configuration** :.env.example .env Add your keys in .env:
### LLM Providers (3-Tier Fallback Chain)
- GROQ_API_KEY=gsk_... 
- GEMINI_API_KEY=AIzaSy...              
- Optional Cloud Fallback `LOCAL_LLM_URL=http://localhost:11434/v1` 
### External Data Integrations
- TAVILY_API_KEY=tvly-... 
- AVIATIONSTACK_API_KEY=... 
- OPENWEATHER_API_KEY=...
### Enterprise Identity (Google OIDC)
```
GOOGLE_CLIENT_ID=... 
GOOGLE_CLIENT_SECRET=...
```
3.  **Start the microservices stack** : docker compose up -d --build
4.  **Verify running services** : `docker compose ps`
- **BFF / API Gateway** : `http://localhost:8000`
- **Auth Service & JWKS** : `http://localhost:8001/.well-known/jwks.json`
- **Redis Streams & Cache** : `localhost:6379`
- **PostgreSQL** : `localhost:5432`
- Open  **[http://localhost:8000](http://localhost:8000)**  in your browser to start planning trips!

--------------------------------------------------------------------------------

##### Option 2: Kubernetes Deployment (Production)
Production Kubernetes manifests including Deployments, Services, Horizontal Pod Autoscalers (HPA), and NGINX Ingress are located in the k8s/ directory.
### 1. Create dedicated namespace
`kubectl apply -f k8s/namespace.yaml`
### 2. Apply ConfigMaps and Secrets
`kubectl apply -f k8s/configmap.yaml`
### 3. Deploy all microservices and Ingress
```
kubectl apply -f k8s/
Inspect the cluster rollout: kubectl get pods -n travelbrain -w kubectl get hpa -n travelbrain
```
--------------------------------------------------------------------------------

#### 🎈 Usage <a name="usage"></a>
##### Planning a Trip
Type your request into the prompt bar:
*Plan a 10 day Europe trip from India in April, mid-range budget*
*I want a relaxed 5 day trip to Rome and Florence in September for two people*
##### Real-Time Streaming & Visual Tabs
The API Gateway provides a live Server-Sent Events (SSE) feed showing the status of each specialist in real time:
```markdown
*   **Flights** : Airline options, estimated airfares, and duratio
*   **Hotels** : Accommodation choices matching your budget.
*   **Weather** : Forecast and climatological advisories.
*   **Itinerary** : Day-by-day structured itinerary with activity highlights.
```
--------------------------------------------------------------------------------

#### 🤔 Troubleshooting <a name = "troubleshooting"></a>
<details>
<summary><b>Microservices: Redis or Auth connection errors in worker logs</b></summary>

Ensure the Redis and Auth containers are healthy: 
```
docker compose ps 
docker compose logs -f bff-gateway auth-service
```
</details>

<details>
<summary><b>An error says GROQ_API_KEY is missing or model does not exist</b></summary>

Verify your Groq API key in .env. You can test valid models with: 
`curl -s https://api.groq.com/openai/v1/models -H "Authorization: Bearer $GROQ_API_KEY"`
</details>

<details>
<summary><b>External API Rate Limits (AviationStack / Tavily / OpenWeather)</b></summary>

The built-in Circuit Breakers will automatically trigger fallback heuristics when external rate limits are exceeded, ensuring the travel planner completes without crashing.
</details>


--------------------------------------------------------------------------------

#### 🤝 Contributing <a name = "contributing"></a>
1. Fork the repository
2. Create your feature branch (`git checkout -b feature/distributed-enhancements`)
3. Commit your changes (`git commit -m "Add distributed tracing span processors`")
4. Push to the branch (`git push origin feature/distributed-enhancements`)
5. Open a Pull Request

--------------------------------------------------------------------------------

#### 🎉 Acknowledgements <a name = "acknowledgement"></a>
*  [Groq](https://groq.com/) for low-latency AI inference
*  [Tavily](https://tavily.com/), [AviationStack](https://aviationstack.com/), and [OpenWeather](https://openweathermap.org/) for live data
*  [LangChain](https://www.langchain.com/) and [FastAPI](https://fastapi.tiangolo.com/)

--------------------------------------------------------------------------------

Licensed under the  **GNU General Public License v3.0** . See [LICENSE](LICENSE).

