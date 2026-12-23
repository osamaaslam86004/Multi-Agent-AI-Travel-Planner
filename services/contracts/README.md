# TravelBrain Internal Service Contracts & Schema Compatibility Rules

## 1. Domain vs. Transport Schema Separation
- **Transport Schemas** (`services/contracts/v1/`, `services/contracts/v2/`): Exposed at REST/HTTP API boundaries for clients.
- **Domain Payloads** (`services/contracts/events.py`): Used internally by microservices, workers, and event bus handlers.

## 2. API Response Envelopes
All REST endpoints return standard `ApiResponse[T]` envelopes.

## 3. Event Versioning Rules
All CloudEvents wrap data payloads using `CloudEventV1` with explicit event_version metadata (1.0.0).

Phase 6 compatibility rules:

- Keep existing stream names, event types, narrative strings, and required envelope fields stable. Structured itinerary, validation, plan, trace, and provenance metadata is additive and optional for legacy consumers.
- Carry `traceparent` on the CloudEvent envelope and preserve it when emitting completion events. Never copy it into prompts or user-visible content.
- Read structured itinerary data when present and fall back to the legacy narrative projection during rollout.
- Keep prompt/model choice, validation status, provenance, and cost metadata optional for existing API consumers.
- Deploy schema additions before enabling generation, usage, preference, claim, or budget writes.
- Tenant operational changes use the audited `/api/v1/tenant/ai-controls` endpoint. Tenant controls cannot override environment model allowlists or disable mandatory requirements and synthesis agents.
- Roll back behavior through audited controls and prior prompt/model policy. Do not downgrade a database with Phase 6 records; see `migrations/README.md`.
