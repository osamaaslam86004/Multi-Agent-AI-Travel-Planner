# TravelBrain AI Alembic schema

## Fresh database baseline

This repository intentionally keeps four consolidated revisions for a fresh database rebuild. The previous revision history (001 through 010, including 004b) has been retired and is not part of this baseline.

| Revision | File | Scope |
|---|---|---|
| `002_enterprise_identity_schema` | `002_enterprise_identity_schema.py` | Phase 2 identity, organization, federation, SSO and SCIM tables |
| `003_database_persistence_and_data_lifecycle` | `003_database_persistence_and_data_lifecycle.py` | Phase 3 core persistence, domain expansion, runtime identity tables, strict tenant RLS, retention attributes and indexes |
| `004_trip_lifecycle_workflow_management` | `004_trip_lifecycle_workflow_management.py` | Phase 4 trip lifecycle, workflow attempts, cancellation fencing and processed-event idempotency |
| `005_agent_expansion` | `005_agent_expansion.py` | Phase 5 AI generation ledger, attributed LLM usage, provider usage, quality observations and extended provenance |

**Alembic head:** `005_agent_expansion`.

This is a rebuild-only migration baseline. It is not a compatibility migration path for an existing database that has recorded the retired revisions. For this project workflow, create a fresh database and run:

```bash
alembic upgrade head
```

The consolidated Phase 3 indexes use ordinary transactional `CREATE INDEX` statements because the schema is created on an empty database. Every revision applies `SET lock_timeout = '5s'` before DDL. Tenant-owned tables use `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and a non-optional `app.current_tenant_id` policy.

## Tenant isolation

Tenant-owned application queries must use `get_tenant_conn(tenant_id, ...)` or the established tenant transaction helper. The helper sets `app.current_tenant_id` transaction-locally. Missing tenant context is an error, not an unrestricted-query fallback. Cross-tenant operational maintenance must use the separately controlled admin connection.
