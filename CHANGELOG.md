# Changelog

All notable changes to the **TravelBrain AI Multi-Agent Travel Planner** platform are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased] - Phase 6 AI platform

### Added
* Versioned canonical itinerary output and deterministic validation/repair alongside the legacy narrative response.
* AI generation, provider usage, budget reservation, preference audit, and claim-feedback attribution records in the consolidated Phase 6 schema revision.
* Tenant-scoped, audited AI controls for configured models, task routing, prompt registry, claim validation, preference memory, and optional agents. Model environment allowlists and mandatory agents remain enforced.
* Trace propagation from BFF planning requests through outbox events, domain agents, synthesis, persistence, and feedback. Metrics avoid user and trip labels.
* Phase 6 operations and rollout guidance, including staged enablement and safe rollback by control/policy.

### Compatibility
* Existing event names and narrative fields remain available while structured itinerary and attribution fields are additive.
* Semantic response caching remains disabled and cannot be enabled until tenant-scoped freshness and invalidation behavior is deployed.

## [1.7.3] - 2026-12-14

### Added (Phase 5 — Travel Intelligence & Agent Capability Expansion)
* **Provider Platform Foundation (Phase 5.0)**:
  * Implemented standardized `BaseProvider` and `ProviderAdapter` interfaces across all domain microservices.
  * Created central `ProviderRegistry` for dynamic provider discovery and `ProviderPolicy` engine for deterministic tier selection and runtime fallback routing.
  * Built centralized resilience infrastructure including circuit breakers, exponential backoff retries, operation-level timeouts, and fail-closed security policies.
  * Added provider health check probes, active credential management, sliding-window rate limiting, and quota tracking.
  * Implemented provider quality scoring algorithms and cost accounting models.
  * Built standardized Redis caching with explicit data freshness states (`FRESH`, `STALE`, `CACHED`, `UNKNOWN`) and provenance tracking.

* **Specialized Domain Intelligence Agents**:
  * **Flight Agent Expansion (Phase 5.1)**: Refactored flight integrations into modular adapters (AviationStack MCP, Amadeus/Skyscanner mocks). Introduced normalized `FlightOffer` domain model, fare class normalization, baggage allowance rules, and layover penalty scoring algorithms.
  * **Hotel Agent Expansion (Phase 5.2)**: Converted accommodation integrations into Tavily MCP, DuckDuckGo MCP, and Booking adapters. Introduced normalized `HotelOffer` domain model, room amenity scoring, geo-proximity matching, and quality rating normalization.
  * **Destination Research Agent (Phase 5.3)**: Built dedicated Destination Research Agent providing POI attraction analysis, cultural etiquette guidance, transit overviews, date-bounded local events, and government safety warnings. Implemented geospatial attraction deduplication (<=150m radius & >=0.88 text similarity) and official-source authority fencing.
  * **Activities & Attractions Agent (Phase 5.4)**: Built Activities Agent with normalized `ActivityOffer` contracts, indoor/outdoor classification, physical intensity levels, and date/time itinerary suitability scoring.
  * **Ground Transportation Agent (Phase 5.5)**: Implemented Ground Transport Agent with normalized `TransportOffer` models covering public transit, ride-share, car rentals, and rail connections with route and cost normalization.
  * **Travel Requirements & Safety Agent (Phase 5.6)**: Built Requirements & Safety Agent featuring jurisdiction-aware visa policy resolution, passport validity checks, mandatory vaccination rules, and official government travel advisory integration with strict freshness state tracking.

* **Multi-Agent Synthesis & Persistence Integration (Phase 5.7)**:
  * Expanded event schemas and contract envelopes (`services/contracts/v2/schemas.py`) to support additive multi-agent payload propagation.
  * Upgraded Synthesis Agent barrier synchronization (`services/synthesis_service/barrier.py`) to gather evidence from all specialized domain agents.
  * Synthesized itineraries consume validated domain evidence and persist structured outputs with full provenance into the Phase 4 durable PostgreSQL store.

* **API, Configuration, Observability & Deployment (Phase 5.8)**:
  * Added standardized FastAPI health and readiness endpoints (`/health/readiness`, `/health/liveness`) across all worker microservices.
  * Integrated centralized structured logging (`telemetry.py`) and automatic PII redaction utilities (`pii_redactor.py`).
  * Implemented standardized MCP environment configuration handlers (`services/core/config/mcp.py`).

* **Non-HA Testing Strategy & Audit Remediation**:
  * Established non-HA unit and integration test suite (`tests/unit/`, `tests/integration/`) utilizing isolated database transactions and fake/mock provider adapters (no external API keys required).
  * Remediated all audit findings, contract mismatches, provider leaks, and transaction boundary bugs identified during code review.

### Changed
* Consolidated PostgreSQL as the mandatory single source of truth for all trip lifecycles, structured itineraries, and version histories.
* Enforced Row-Level Security (RLS) tenant isolation across all database operations and Redis key namespaces.
* Standardized transactional outbox pattern for idempotent event messaging across microservices.

### Fixed
* Fixed hard-wired provider selection bugs by enforcing dynamic resolution via `ProviderRegistry`.
* Resolved unstructured text outputs by enforcing Pydantic v2 schema contracts on all worker responses.
* Fixed inconsistent timeout, retry backoff, and caching configurations across services.
* Resolved database connection pool exhaustion and transaction leaks during concurrent workflow execution.
* Fixed barrier synchronization race conditions during multi-agent synthesis gathering.


---

## [1.7.0] - 2026-12-13 (Phase 4 — Trip Lifecycle & Workflow Management)

### Added
* **Persistent Trip Lifecycle State Machine**:
  * Introduced PostgreSQL `trip_status` ENUM with canonical states: `DRAFT`, `PLANNING`, `PLANNED`, `REPLANNING`, `CANCELLED`, `COMPLETED`, `FAILED`, `ARCHIVED`.
  * Implemented atomic state transition rules and repository routines.
  * Added planning attempt counter and lifecycle timestamp tracking (`created_at`, `updated_at`, `completed_at`, `cancelled_at`).
* **Trip Management CRUD & Lifecycle API**:
  * `POST /api/v1/trips` — Create draft trip workspace.
  * `GET /api/v1/trips` — Paginated tenant-scoped trip listing.
  * `GET /api/v1/trips/{trip_id}` — Hydrated trip workspace with structured itinerary.
  * `PATCH /api/v1/trips/{trip_id}` — Update trip parameters.
  * `DELETE /api/v1/trips/{trip_id}` — Retention-aligned deletion / soft archival.
  * `POST /api/v1/trips/{trip_id}/plan` — Initiate full planning or targeted replan.
  * `POST /api/v1/trips/{trip_id}/cancel` — Graceful workflow cancellation.
* **Structured Itinerary Management & Versioning**:
  * Built relational itinerary tables (`itineraries`, `itinerary_days`, `itinerary_items`).
  * Implemented immutable trip versioning (`trip_versions`) with JSONB snapshot storage and delta tracking.
* **Workflow Resilience & Error Recovery**:
  * Transactional Outbox Relay (`outbox_events`) for guaranteed event delivery.
  * Dead-Letter Queue (`dlq_events`) with replay CLI (`tools/dlq_replay.py`).
  * Graceful workflow cancellation framework and multi-attempt tracking (`workflow_attempts`).


---

## [1.6.0] - 2026-12-13 (Phase 3 — Database Architecture & Persistence)

### Added
* **Mandatory PostgreSQL Persistence**:
  * Transformed transient Redis pipeline into mandatory PostgreSQL persistence model.
  * Set PostgreSQL as canonical source of truth with Redis as caching/pub-sub layer.
* **Alembic Schema Versioning Framework**:
  * Established linear migration lineage (`001_initial_schema` through `010_phase4_rls_fencing_hardening`).
  * Zero-downtime, backward-compatible migration strategy.
* **Relational Domain Model Expansion**:
  * Added entities for `trips`, `accommodations`, `transportation_segments`, `budgets`, and `user_preferences`.
* **Multi-Tenant Row-Level Security (RLS)**:
  * Implemented PostgreSQL RLS policies enforcing tenant-based isolation (`tenant_id`).
  * Redis key namespace scoping (`tenant:{tenant_id}:...`).
* **Data Lifecycle & Compliance Tools**:
  * Automated retention and data cleanup background worker (`tools/cleanup_expired_data.py`).
  * High-availability configuration with PgBouncer connection pooling and read-replica routing support.
