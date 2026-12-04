# TravelBrain AI Database Migration Framework & Alembic Lineage

This directory manages database schema migrations and Row-Level Security (RLS) policies for TravelBrain AI.

## Staging & Production Deployment Policy

In Staging and Production environments, all database schema migrations MUST be deployed exclusively via Alembic:

```bash
alembic upgrade head
```

### Legacy DDL Files Policy

Raw SQL DDL files (`services/common/db_schema.sql` and `migrations/002_phase2_identity.sql`) are deprecated reference artifacts retained strictly for local development or rapid prototyping. Direct execution of raw SQL scripts in production or staging is prohibited to prevent schema drift.

## Migration Lineage (001 - 009)

- `001_phase2_identity_schema`: Baseline identity and organization tables.
- `002_phase2_enterprise_identity`: Enterprise SSO, IdP, SCIM, and invitation tables.
- `003_phase3_core_domain_schema`: Core domain tables (`tenants`, `users`, `trips`, `trip_events`, `llm_usage`, `outbox`).
- `004_phase3_domain_expansion`: Expanded domain entities (`user_preferences`, `trip_versions`, `trip_collaborators`, `itinerary_items`, `budget_entries`, `saved_items`, `travel_documents`, `notifications`, `user_feedback`, `provider_provenance`).
- `005_phase3_rls_policies`: `set_tenant_context` helper procedure and strict Row-Level Security policies across all 16 tenant-owned tables.
- `006_phase3_data_lifecycle`: Data lifecycle retention indexing and trip archival attributes.
- `007_phase3_ha_performance`: Single authoritative performance index declarations (`idx_trips_tenant_user_status`, `idx_itinerary_items_trip_day`, `idx_budget_entries_trip`, `idx_notifications_user_unread`, `idx_provider_provenance_trip`).
- `008_phase4_trip_lifecycle`: Persistent trip lifecycle attributes (`title`, `destination`, `departure_city`, `start_date`, `end_date`, `currency`, `metadata`, `planning_attempt_count`, `active_correlation_id`, `lock_version`, timestamps, error attributes), and authoritative status backfill.
- `009_phase4_workflow_attempts`: Durable workflow attempt tracking ledger (`trip_workflow_attempts`) and consumer idempotency ledger (`processed_events`) with strict Row-Level Security.

## Lock Timeout Safeguards

Every migration upgrade and downgrade script sets `SET lock_timeout = '5s';` at execution start to ensure non-blocking DDL execution in high-throughput environments.
