# TravelBrain AI Alembic schema

## Fresh database baseline

This repository intentionally keeps four consolidated revisions for a fresh database rebuild. The previous revision history (001 through 010, including 004b) has been retired and is not part of this baseline.

| Revision | File | Scope |
|---|---|---|
| `002_enterprise_identity_schema` | `002_enterprise_identity_schema.py` | Phase 2 identity, organization, federation, SSO and SCIM tables |
| `003_database_persistence_and_data_lifecycle` | `003_database_persistence_and_data_lifecycle.py` | Phase 3 core persistence, domain expansion, runtime identity tables, strict tenant RLS, retention attributes and indexes |
| `004_trip_lifecycle_workflow_management` | `004_trip_lifecycle_workflow_management.py` | Phase 4 trip lifecycle, workflow attempts, cancellation fencing and processed-event idempotency |
| `005_agent_expansion` | `005_ai_plateform_personalization_and_intelligence.py` | Consolidated Phase 6 generation ledger, usage/budget accounting, preferences, feedback attribution, provider quality and extended provenance |

**Alembic head:** `005_agent_expansion`.

The Phase 6 schema additions remain consolidated in one revision file, as required by the rollout plan. The revision ID remains `005_agent_expansion`; do not create another Phase 6 revision for these tables. The revision also adds `llm_usage.generation_id` so individual model-call usage rows can be joined to their generation ledger record, and per-preference weight/expiry metadata for deterministic, user-controlled personalization.

The generation ledger stores identifiers, hashes, token/cost metadata, validation outcomes, and safe error codes. It does not retain raw prompts or model responses. Canonical structured itinerary data is persisted through the trip lifecycle domain instead.

This is a rebuild-only migration baseline. It is not a compatibility migration path for an existing database that has recorded the retired revisions. For this project workflow, create a fresh database and run:

```bash
alembic upgrade head
```

The consolidated Phase 3 indexes use ordinary transactional `CREATE INDEX` statements because the schema is created on an empty database. Every revision applies `SET lock_timeout = '5s'` before DDL. Tenant-owned tables use `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and a non-optional `app.current_tenant_id` policy.

## Phase 6 rollout and rollback

For a fresh baseline, deploy the schema before application writers with `alembic upgrade head`. The application keeps legacy narrative fields and event names while adding structured itinerary and attribution fields. Roll forward by deploying schema first, then the application, then enabling tenant controls gradually. Roll back behavior by disabling the corresponding audited tenant control or restoring the prior prompt/model policy; do not downgrade a database containing Phase 6 records because downgrade removes generation, budget, provider-quality, and preference-audit data. This revision's downgrade is for disposable rebuild databases only. Existing databases on the retired revision history require a separately reviewed expand migration before new writes are enabled.

## Tenant isolation

Tenant-owned application queries must use `get_tenant_conn(tenant_id, ...)` or the established tenant transaction helper. The helper sets `app.current_tenant_id` transaction-locally. Missing tenant context is an error, not an unrestricted-query fallback. Cross-tenant operational maintenance must use the separately controlled admin connection.
