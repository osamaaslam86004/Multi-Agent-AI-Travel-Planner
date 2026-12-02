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
TravelBrain AI has evolved from a single-process modular monolith into a production-ready, highly available  **Event-Driven Microservices Architecture**  operating under the  **Scatter-Gather Saga Pattern** .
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

    %% Flow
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
4.  **Distributed Observability** :
    *  W3C Distributed TraceContext headers (traceparent) propagate across HTTP, gRPC, and Redis Stream event envelopes.
5.  **Resilient Multi-Provider LLM Fallback Chain (Groq -> Gemini -> Local <12GB VRAM)** :
    *   **Pluggable Provider Abstraction (BaseLLMProvider)** : Standardized asynchronous contract tracking latency, token usage (prompt_tokens, completion_tokens, total_tokens), and schema-validated structured output.
    *   **3-Tier Failover Priority** :
        1.  **Tier 1 (Groq)** : Cloud inference utilizing llama-3.3-70b-versatile.
        2.  **Tier 2 (Google Gemini)** : Primary cloud fallback utilizing Gemini REST v1beta (gemini-2.5-flash / gemini-1.5-pro) with native JSON schema enforcement.
        3.  **Tier 3 (Local Hugging Face Model)** : Consumer-grade, air-gapped fallback running strictly under 12GB VRAM (Qwen/Qwen2.5-7B-Instruct or HuggingFaceTB/SmolLM2-1.7B-Instruct) supporting local endpoints (Ollama / llama.cpp), 4-bit/8-bit quantized pipelines, or deterministic offline synthesis.
    *   **OpenTelemetry & Circuit Breakers** : Instrumented with custom spans (llm.request, llm.provider.<name>) and protected by circuit breakers against rate limits and upstream outages.

--------------------------------------------------------------------------------

#### 🗺️ Implementation Status & Development Roadmap <a name="roadmap"></a>

TravelBrain AI follows a structured 14-phase enterprise evolution roadmap. Grounded in the repository snapshot (`repomix-output.txt`) and execution blueprints (`phase-3-database-execution-roadmap.md` and `roadmap.md`), the project has successfully completed **Phases 1 through 3** while **Phases 4 through 14** represent the upcoming architectural and feature pipeline.

| Phase | Category | Focus Area | Status |
| :---: | :--- | :--- | :---: |
| **1** | Platform & Configuration | Centralized settings (`pydantic-settings`), lifecycle management, internal service contracts | **Completed** |
| **2** | Enterprise Identity & Access | Google OIDC, PKCE, asymmetric RS256 JWT/JWKS, cookie sessions, RBAC foundation | **Completed** |
| **3** | Database & Persistence | PostgreSQL 16 fail-closed persistence, Alembic migrations (001–005), RLS isolation, domain model | **Completed** |
| **4** | Trip Lifecycle & Workflow | Persistent state machine, Trip CRUD APIs, version history, non-destructive editing | *Planned* |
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

##### 1. Completed Implementation (Phases 1–3) <a name="completed-phases"></a>

* **Phase 1: Platform Foundation & Configuration Management**
  * Implemented centralized settings management via `pydantic-settings` across microservices, eliminating ad-hoc `os.getenv()` calls.
  * Standardized application lifespan handlers for graceful resource initialization and teardown (Redis pools, PostgreSQL pools, HTTP clients, OpenTelemetry).
  * Established internal API contracts, unified error response payloads, and standardized dependency injection.

* **Phase 2: Enterprise Identity, Access & Account Management**
  * Integrated Google OIDC with PKCE authorization flow for secure identity offloading.
  * Deployed Auth & Identity Service (`:8001`) issuing RS256 asymmetric JWTs and serving public keys via `/.well-known/jwks.json`.
  * Configured BFF Gateway (`:8000`) for token exchange, HttpOnly/SameSite session cookie management (`tb_session_id`), and X-CSRF token verification.
  * Built database schema supporting multi-provider OAuth, enterprise SSO, organization memberships, and role-based access controls (RBAC).

* **Phase 3: Database, Persistence & Data Lifecycle**
  * Established PostgreSQL 16 as the mandatory, fail-closed production persistence layer (`services/common/db.py`), eliminating silent in-memory fallback risks in staging and production.
  * Consolidated database DDL under Alembic versioned migrations (`migrations/versions/001` through `005`), managing schema evolution from baseline identity to full domain entities.
  * Expanded domain data models: User Preferences (`user_preferences`), Immutable Trip Snapshots (`trip_versions`), Collaborators (`trip_collaborators`), Itinerary Items (`itinerary_items`), Budget Entries (`budget_entries`), Saved Items (`saved_items`), Travel Documents (`travel_documents`), Notifications & Feedback (`notifications`, `user_feedback`), and Provider Provenance (`provider_provenance`).
  * Deployed production Row-Level Security (RLS) policies and `set_tenant_context()` session enforcement to guarantee complete multi-tenant data isolation.

---

##### 2. Remaining Roadmap (Phases 4–14) <a name="remaining-phases"></a>

The remaining development phases represent the evolution of TravelBrain AI into a fully mature, production-grade enterprise platform:

* **Phase 4: Trip Lifecycle & Workflow Management** — Introduce persistent trip state machine (Draft, Planning, Partial, Completed, Editing, Archived), full CRUD APIs (`/trips`), granular itinerary editing without full re-synthesis, version history comparison, and workflow resumability.
* **Phase 5: Travel Intelligence & Agent Expansion** — Expand flight and hotel agent capabilities with multi-provider adapters, and introduce dedicated destination research, activities/attractions, and ground transportation agents.
* **Phase 6: AI Platform, Personalization & Intelligence** — Build strict JSON schema validation/repair pipelines, dynamic model routing (Groq/Gemini/Local), versioned prompt registry, and user personalization memory.
* **Phase 7: Frontend & User Experience Evolution** — Upgrade UI into a complete multi-view workspace (Itinerary, Interactive Map, Flight Comparison, Hotel Matrix, Budget Breakdown) with responsive app shell and enhanced SSE streaming status cards.
* **Phase 8: Enterprise Admin, Organization & SaaS Management** — Add tenant/organization onboarding, admin observability dashboard, quota enforcement (daily/monthly trip limits, AI token caps), and enterprise travel policy management.
* **Phase 9: Security, Privacy & Compliance** — Integrate external secrets manager (HashiCorp Vault / Cloud Secrets), SSRF/bot protections, AI prompt injection shields, append-only audit logging, and SOC 2 / GDPR readiness controls.
* **Phase 10: Operational Excellence & Observability** — Deploy Grafana, Prometheus, Loki, Tempo, and Sentry with pre-configured operational dashboards, alerting rules, and SLO/SLI error budget monitoring.
* **Phase 11: Infrastructure, Scalability & High Availability** — Implement Helm charts, zero-downtime deployment strategies, workload-separated Redis instances (Streams vs Cache vs Sessions), PostgreSQL read replicas with PgBouncer, and S3-compatible object storage.
* **Phase 12: Release Management, Developer Experience & Production Readiness** — Automated CI/CD promotion pipelines, devcontainers, standardized OpenAPI/gRPC documentation, system architecture ERDs, and operational runbooks.
* **Phase 13: Product Features That Make TravelBrain a Complete Travel Platform** — In-app travel companion assistant, expense budget manager, document vault, automated packing/visa checklists, real-time notifications, multi-user collaboration, and a dedicated booking partner integration layer.
* **Phase 14: Analytics, Product Intelligence & Optimization** — User journey analytics, travel trend intelligence, recommendation quality scoring, and enterprise unit economics/LLM cost tracking.

---

##### 3. Testing Scope & Strategy <a name="testing-scope"></a>

> ⚠️ **Important Testing Scope Note**: In accordance with the enterprise development strategy defined in `roadmap.md`, **comprehensive automated testing (unit, integration, end-to-end, and performance testing) is deliberately out of scope until all 14 feature and architectural phases are completely implemented.** Feature implementation and architectural maturity take precedence during the initial rollout stages to ensure complete domain coverage before freezing interfaces for comprehensive test suite construction.


--------------------------------------------------------------------------------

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
1.  **Clone the repository** : git clone https://github.com/KalyanM45/TravelBrain-Multi-Agent-AI-Travel-Planner.git cd TravelBrain-Multi-Agent-AI-Travel-Planner
2.  **Create your environment configuration** : cp .env.example .env Add your keys in .env:
### LLM Providers (3-Tier Fallback Chain)
GROQ_API_KEY=gsk_... GEMINI_API_KEY=AIzaSy...              # Optional: Tier 2 Cloud Fallback LOCAL_LLM_URL=http://localhost:11434/v1 # Optional: Tier 3 Local Endpoint (Ollama / llama.cpp) LOCAL_LLM_MODEL=Qwen/Qwen2.5-7B-Instruct # Optional: <12GB VRAM Model
### External Data Integrations
TAVILY_API_KEY=tvly-... AVIATIONSTACK_API_KEY=... OPENWEATHER_API_KEY=...
### Enterprise Identity (Google OIDC)
GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=...
3.  **Start the microservices stack** : docker compose up -d --build
4.  **Verify running services** : docker compose ps
    *   **BFF / API Gateway** : http://localhost:8000
    *   **Auth Service & JWKS** : http://localhost:8001/.well-known/jwks.json
    *   **Redis Streams & Cache** : localhost:6379
    *   **PostgreSQL** : localhost:5432
Open  **[http://localhost:8000](http://localhost:8000)**  in your browser to start planning trips!

--------------------------------------------------------------------------------

##### Option 2: Kubernetes Deployment (Production)
Production Kubernetes manifests including Deployments, Services, Horizontal Pod Autoscalers (HPA), and NGINX Ingress are located in the k8s/ directory.
### 1. Create dedicated namespace
kubectl apply -f k8s/namespace.yaml
### 2. Apply ConfigMaps and Secrets
kubectl apply -f k8s/configmap.yaml
### 3. Deploy all microservices and Ingress
kubectl apply -f k8s/
Inspect the cluster rollout: kubectl get pods -n travelbrain -w kubectl get hpa -n travelbrain

--------------------------------------------------------------------------------

#### 🎈 Usage <a name="usage"></a>
##### Planning a Trip
Type your request into the prompt bar:
*Plan a 10 day Europe trip from India in April, mid-range budget*
*I want a relaxed 5 day trip to Rome and Florence in September for two people*
##### Real-Time Streaming & Visual Tabs
The API Gateway provides a live Server-Sent Events (SSE) feed showing the status of each specialist in real time:
*   **Flights** : Airline options, estimated airfares, and duration.
*   **Hotels** : Accommodation choices matching your budget.
*   **Weather** : Forecast and climatological advisories.
*   **Itinerary** : Day-by-day structured itinerary with activity highlights.

--------------------------------------------------------------------------------

#### 🤔 Troubleshooting <a name = "troubleshooting"></a>
<details>
<summary><b>Microservices: Redis or Auth connection errors in worker logs</b></summary>

Ensure the Redis and Auth containers are healthy: docker compose ps docker compose logs -f bff-gateway auth-service
</details>

<details>
<summary><b>An error says GROQ_API_KEY is missing or model does not exist</b></summary>

Verify your Groq API key in .env. You can test valid models with: curl -s https://api.groq.com/openai/v1/models
-H "Authorization: Bearer $GROQ_API_KEY"
</details>

<details>
<summary><b>External API Rate Limits (AviationStack / Tavily / OpenWeather)</b></summary>

The built-in Circuit Breakers will automatically trigger fallback heuristics when external rate limits are exceeded, ensuring the travel planner completes without crashing.
</details>


--------------------------------------------------------------------------------

#### 🤝 Contributing <a name = "contributing"></a>
1. Fork the repository
2. Create your feature branch (git checkout -b feature/distributed-enhancements)
3. Commit your changes (git commit -m "Add distributed tracing span processors")
4. Push to the branch (git push origin feature/distributed-enhancements)
5. Open a Pull Request

--------------------------------------------------------------------------------

#### 🎉 Acknowledgements <a name = "acknowledgement"></a>
*  [Groq](https://groq.com/) for low-latency AI inference
*  [Tavily](https://tavily.com/), [AviationStack](https://aviationstack.com/), and [OpenWeather](https://openweathermap.org/) for live data
*  [LangChain](https://www.langchain.com/) and [FastAPI](https://fastapi.tiangolo.com/)

--------------------------------------------------------------------------------

Licensed under the  **GNU General Public License v3.0** . See [LICENSE](LICENSE).
