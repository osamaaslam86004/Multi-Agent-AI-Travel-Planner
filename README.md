# TravelBrain AI — Enterprise Distributed Multi-Agent AI Travel Planner

An enterprise-grade, distributed multi-agent AI travel planning platform built on an asynchronous, event-driven microservices architecture. Describe your trip in plain English and receive a complete, synthesized, day-by-day travel plan featuring flight options, accommodation, predictive weather forecasts, local destination research, activity schedules, ground transit, and jurisdiction safety requirements — researched concurrently by domain-specialized AI agents in seconds.

## Table of Contents
* [About & Core Mission](#about--core-mission)
* [Multi-Agent Intelligence Architecture](#multi-agent-intelligence-architecture)
* [Enterprise Architecture & System Topology](#enterprise-architecture--system-topology)
* [Implementation Status & Roadmap Alignment](#implementation-status--roadmap-alignment)
* [API & Integration Reference](#api--integration-reference)
* [Getting Started & Deployment](#getting-started--deployment)
* [Testing & Observability Strategy](#testing--observability-strategy)
* [Project Structure](#project-structure)
* [License](#license)


## About & Core Mission

Planning complex travel traditionally requires juggling multiple sites, tabs, and tools — flight aggregators, hotel booking engines, weather predictions, travel guides, activity booking apps, transit mappers, and visa requirement checking. **TravelBrain AI** unifies all travel planning into a single conversational request backed by parallel microservices and intelligent AI domain workers.

You input a natural language request — e.g. *"Plan a 10-day cultural trip to Japan from New York in October for 2 adults with a $5,000 budget"* — and TravelBrain's domain-specialized agents execute concurrent research, normalize and rank provider results, cross-validate safety advisories, and synthesize a versioned, durable, fully attributed itinerary.


## Multi-Agent Intelligence Architecture

### Domain Specialist Agents

TravelBrain AI decomposes travel planning across dedicated microservice workers operating under standardized domain models and evidence structures:

| Specialist Agent | Domain Intelligence Scope | Upstream Provider Adapters & Engines | Primary Capabilities |
| :--- | :--- | :--- | :--- |
| ✈️ **Flight Agent** | Flight route analysis, carrier selection, fare tiers, schedule matching | AviationStack MCP, Amadeus / Skyscanner Adapters | Normalized `FlightOffer` scoring, layover penalty scoring, cabin class normalization, baggage rules |
| 🏨 **Hotel Agent** | Accommodation options, pricing, room amenities, geo-proximity | Tavily MCP, DuckDuckGo MCP, Booking Adapters | Normalized `HotelOffer` matching, neighborhood proximity scoring, amenity filtering, quality ratings |
| 🌤️ **Weather Agent** | Geocoding, historical patterns, 5-day predictive forecasts | OpenWeather MCP | Real-time weather, 5-day forecast, temperature & precipitation metrics, climate suitability |
| 🧭 **Destination Agent** | Geographic overview, POIs, cultural etiquette, transit networks, local events, advisories | BrightData MCP, OSM Overpass MCP, Google Places MCP, PredictHQ MCP | Structured POI attraction discovery, geospatial deduplication (<=150m radius & >=0.88 text similarity), authority fencing |
| 🎡 **Activities Agent** | Local experiences, tours, attractions, time slot scheduling | Open-source POI APIs, Viator / GetYourGuide Adapters | Normalized `ActivityOffer` evaluation, physical intensity scoring, indoor/outdoor weather suitability |
| 🚗 **Ground Transport Agent** | Airport transfers, public transit, car rental, train connections | Transit routing APIs, OpenRouteService Adapters | Normalized `TransportOffer` calculation, multi-modal transfer times, cost & schedule optimization |
| 🛡️ **Requirements & Safety Agent** | Visa policies, passport validity, health/vaccine mandates, government travel warnings | Official Government APIs, State Dept / WHO Adapters | Jurisdiction-aware entry rules, mandatory warnings, strict freshness state tracking (`FRESH`, `STALE`, `CACHED`, `UNKNOWN`) |
| 🗺️ **Synthesis Agent** | Day-by-day scheduling, budget allocation, executive plan synthesis | Groq (Llama 3.3) -> Gemini 2.5/1.5 -> Local HuggingFace | Scatter-Gather evidence consolidation, constraint validation, day-by-day itinerary structuring |

### Provider Platform Foundation & Resilience (Phase 5.0)

Every domain agent interacts with upstream providers through TravelBrain's standardized Provider Platform:
* **Standardized Provider Interface**: Unified `BaseProvider` and `ProviderAdapter` contracts ensuring provider-agnostic business logic.
* **Registry & Selection Policy**: `ProviderRegistry` dynamic registration with `ProviderPolicy` deterministic fallback selection.
* **Resilience Framework**: Integrated circuit breakers, exponential backoff retries, operation-level timeouts, and fail-closed security posture.
* **Health & Credential Management**: Active provider health probes, credential management, rate limiters, and quota management.
* **Cost Accounting & Quality Scoring**: Real-time tracking of provider API costs, latency, and response quality metrics.
* **Standardized Caching & Provenance**: Multi-tier Redis caching with explicit data freshness attribution.


## Enterprise Architecture & System Topology

TravelBrain AI operates as a production-grade **Event-Driven Microservices Architecture** utilizing the **Scatter-Gather Saga Pattern** with durable PostgreSQL state orchestration and Redis event pub/sub delivery.

### Scatter-Gather Saga Pattern & Barrier Synchronization

1. **Request Ingestion**: User submits a trip request via the BFF Gateway (`POST /api/v1/trips/{trip_id}/plan`).
2. **Event Dispatch**: The Gateway transitions the trip state to `PLANNING` and publishes a `TRIP_PLANNING_REQUESTED` event to Redis.
3. **Scatter Execution**: Domain workers (Flight, Hotel, Weather, Destination, Activities, Transport, Requirements) concurrently consume the event and execute parallel research.
4. **Gather Synchronization**: The Synthesis Barrier (`services/synthesis_service/barrier.py`) collects domain payloads. Upon gathering all required domain events (or reaching timeout criteria), it triggers the Synthesis Worker.
5. **Itinerary Synthesis & Persistence**: The Synthesis Agent structures a cohesive day-by-day itinerary, persists immutable version snapshots to PostgreSQL, and transitions trip state to `PLANNED`.

### Durable Trip Lifecycle State Machine (Phase 4)

Trips transition through an explicit, persistent state machine in PostgreSQL:

```
 [ DRAFT ] ──> [ PLANNING ] ──> [ PLANNED ] ──> [ COMPLETED ]
                   │    ▲           │
                   │    │           └──> [ REPLANNING ]
                   ▼    │                    │
               [ FAILED ] ──> [ CANCELLED ] <┘
                   │
                   └──> [ ARCHIVED ]
```

* **Atomic State Transitions**: Enforced via PostgreSQL `trip_status` ENUM and transactional repository routines.
* **Planning Attempt Counter**: Multi-attempt counter tracking replan iterations and diagnostic metadata.
* **Immutable Versioning**: Full trip snapshots saved in `trip_versions` with JSONB payloads and delta tracking.
* **Structured Itinerary Tables**: Authoritative relational tables (`itineraries`, `itinerary_days`, `itinerary_items`) for precise line-item editing.

### Database & Persistence Architecture (Phase 3)

PostgreSQL acts as the ultimate source of truth, while Redis handles caching and fast pub/sub messaging:
* **Linear Schema Lineage**: Managed via Alembic migrations (`001_initial_schema` to `010_phase4_rls_fencing_hardening`).
* **PgBouncer Connection Pooling**: Per-service connection sizing and fail-closed timeout handling.
* **Read-Replica Routing**: Non-mutating read queries routed to read replicas to optimize primary throughput.
* **Data Archival & Retention**: Automated retention jobs (`tools/cleanup_expired_data.py`) and compliant PII redaction (`services/common/pii_redactor.py`).

### Multi-Tenant Data Isolation & RLS Security

Enterprise multi-tenancy is strictly enforced across infrastructure layers:
* **PostgreSQL Row-Level Security (RLS)**: Enforced via `ENABLE ROW LEVEL SECURITY` across all tables. DB sessions set `SET LOCAL app.current_tenant = ...` before executing queries.
* **Redis Tenant Scoping**: Keys scoped with tenant prefixes (`tenant:{tenant_id}:...`).
* **Transactional Outbox & DLQ**: Guaranteed idempotent event publishing via `outbox_events` and durable failure recovery via `dlq_events` and replay tools (`tools/dlq_replay.py`).


## Implementation Status & Roadmap Alignment

| Phase Module | Implementation Scope | Status | Architectural Highlights |
| :--- | :--- | :--- | :--- |
| **Phase 1 & 2** | Monolith Baseline & Early Async Messaging | **Completed** | Initial FastAPI endpoints, basic LLM prompts, Redis event pub/sub. |
| **Phase 3** | Database Persistence, Alembic & RLS Multi-Tenancy | **Completed** | Full PostgreSQL schema, Alembic migration lineage (001–010), RLS tenant fencing, PgBouncer pooling, PII cleanup. |
| **Phase 4** | Trip Lifecycle, Versioning & Workflow Resilience | **Completed** | Durable trip state machine (`DRAFT`..`COMPLETED`), CRUD APIs, transactional outbox relay, DLQ recovery, cancellation workflow. |
| **Phase 5** | Travel Intelligence & Agent Expansion | **Completed** | Standardized Provider Platform (5.0), Flight (5.1), Hotel (5.2), Destination (5.3), Activities (5.4), Ground Transport (5.5), Requirements/Safety (5.6), Multi-Agent Synthesis (5.7), Readiness/Observability (5.8). |

## API & Integration Reference

### Trip Lifecycle Endpoints (`/api/v1/trips`)

* **`POST /api/v1/trips`**: Create a new durable `DRAFT` trip workspace.
* **`GET /api/v1/trips`**: Retrieve paginated, tenant-scoped trip listings.
* **`GET /api/v1/trips/{trip_id}`**: Fetch fully hydrated trip details, including structured itineraries and version history.
* **`PATCH /api/v1/trips/{trip_id}`**: Update trip metadata, date constraints, or preferences.
* **`DELETE /api/v1/trips/{trip_id}`**: Execute retention-aligned deletion or soft archival.
* **`POST /api/v1/trips/{trip_id}/plan`**: Trigger full trip planning or targeted replan execution.
* **`POST /api/v1/trips/{trip_id}/cancel`**: Gracefully cancel active workflow execution.

### Health & Operations Endpoints

* **`GET /health/liveness`**: Service liveness probe.
* **`GET /health/readiness`**: Service readiness probe verifying DB pool, Redis connection, and provider availability.


## Getting Started & Deployment

### Prerequisites

* **Python**: 3.12+
* **PostgreSQL**: 16+ (with RLS support)
* **Redis**: 7+
* **Docker & Docker Compose**: 24.0+ / 2.20+
* **Kubernetes Cluster** *(Optional)*: 1.28+

### Option 1: Microservices Deployment (Docker Compose)

Spin up the complete multi-agent microservices stack locally:

```bash
# Configure environment variables
cp .env.example .env

# Build and start all microservices
docker-compose up --build -d

# Check service logs
docker-compose logs -f bff-gateway
```

### Option 2: Kubernetes Deployment (Production Topology)

Deploy to production Kubernetes cluster using pre-configured manifests in `k8s/`:

```bash
# Apply ConfigMaps and Infrastructure
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/postgres.yaml

# Run Alembic Database Migrations
kubectl exec -it deploy/postgres -- alembic upgrade head

# Deploy Core Microservices & Agents
kubectl apply -f k8s/auth-service.yaml
kubectl apply -f k8s/bff-gateway.yaml
kubectl apply -f k8s/domain-workers.yaml
kubectl apply -f k8s/network-policies.yaml
```

### Option 3: Local Development & Monolith Execution

Run the application locally for feature development and debugging:

```bash
# Set up virtual environment
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Run Alembic database migrations
alembic upgrade head

# Start local BFF Gateway service
uvicorn services.bff_gateway.main:app --host 0.0.0.0 --port 8000 --reload
```

## Testing & Observability Strategy

TravelBrain AI features a non-HA test suite utilizing isolated database transactions, fakes, and mock provider adapters — allowing full integration verification without requiring external API credentials:

```bash
# Run full non-HA unit test suite
pytest tests/unit/

# Run contract and provider test suite
pytest tests/unit/common/providers/

# Run phase integration tests (Database, Event Pipeline, Workers)
pytest tests/integration/

# Run complete non-HA test suite with coverage
pytest --cov=services tests/
```

## Project Structure

```
TravelBrain/
├── alembic.ini                   # Alembic database migration configuration
├── docker-compose.yml            # Local microservices orchestrator
├── pyproject.toml                # Project metadata and tool definitions
├── README.md                     # System documentation & architectural reference
├── CHANGELOG.md                  # Project version history & release notes
├── k8s/                          # Production Kubernetes manifests
├── migrations/                   # Linear Alembic schema migration lineage (001–010)
├── services/                     # Microservice applications & domain workers
│   ├── activities_service/       # Phase 5.4 Activities & Attractions Agent
│   ├── auth_service/             # RBAC, OAuth2 & Auth middleware
│   ├── bff_gateway/              # Gateway API, Session Manager & Routing
│   ├── common/                   # Shared provider platform, models, event bus & db
│   ├── contracts/                # Event envelopes & Pydantic v2 schemas
│   ├── core/                     # Application configuration modules
│   ├── destination_service/      # Phase 5.3 Destination Research Agent
│   ├── flight_service/           # Phase 5.1 Flight Agent
│   ├── hotel_service/            # Phase 5.2 Hotel Agent
│   ├── requirements_service/     # Phase 5.6 Travel Requirements & Safety Agent
│   ├── synthesis_service/        # Phase 5.7 Multi-Agent Synthesis & Barrier
│   ├── transport_service/        # Phase 5.5 Ground Transportation Agent
│   ├── trip_store/               # Phase 4 Trip Store, State Machine & Recovery
│   └── weather_service/          # Weather Agent & Forecast Provider
├── tests/                        # Non-HA Unit and Integration Test Suite
└── tools/                        # Administrative & Maintenance CLI tools
```

## License

Distributed under the **GPL-3.0 License**. See `LICENSE` for more information.
