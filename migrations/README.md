# TravelBrain AI Database Migration Framework & Alembic Lineage

This directory manages database schema migrations, Row-Level Security (RLS) policies, and operational database deployment runbooks for TravelBrain AI.

## Staging & Production Deployment Policy

In Staging and Production environments, all database schema migrations MUST be deployed exclusively via Alembic:

```bash
alembic upgrade head
```

### Legacy DDL Files Policy

Raw SQL DDL files (`services/common/db_schema.sql` and `migrations/002_phase2_identity.sql`) are deprecated reference artifacts retained strictly for local development or rapid prototyping. Direct execution of raw SQL scripts in production or staging is prohibited to prevent schema drift.

## Authoritative Migration Lineage (001 - 009)

- `001_phase2_identity_schema`: Baseline identity and organization tables (`orgs`, `user_profiles`, `user_credentials`, `federated_identities`, `login_history`, `org_memberships`, `role_assignments`).
- `002_phase2_enterprise_identity`: Enterprise SSO, IdP, SCIM, and invitation tables (`idp_configs`, `scim_tokens`, `scim_groups`, `scim_users`, `org_invitations`).
- `003_phase3_core_domain_schema`: Core domain tables (`tenants`, `users`, `trips`, `trip_events`, `llm_usage`, `outbox`).
- `004_phase3_domain_expansion`: Expanded domain entities (`user_preferences`, `trip_versions`, `trip_collaborators`, `itinerary_items`, `budget_entries`, `saved_items`, `travel_documents`, `notifications`, `user_feedback`, `provider_provenance`).
- `004b_phase3_runtime_tables`: Enterprise runtime security & session tables (`delegated_permissions`, `trip_shares`, `active_sessions`, `user_mfa_factors`, `verified_domains`, `deletion_cancellation_tokens`).
- `005_phase3_rls_policies`: `set_tenant_context` stored function procedure and strict Row-Level Security policies across all 17 tenant-owned tables (`tenant_iso_*`).
- `006_phase3_data_lifecycle`: Data lifecycle retention indexing and trip archival attributes (`archived_at`, `archived_from_status`).
- `007_phase3_ha_performance`: Single authoritative performance index declarations (`idx_trips_tenant_user_status`, `idx_itinerary_items_trip_day`, `idx_budget_entries_trip`, `idx_notifications_user_unread`, `idx_provider_provenance_trip`).
- `008_phase4_trip_lifecycle`: Persistent trip lifecycle attributes (`title`, `destination`, `departure_city`, `start_date`, `end_date`, `currency`, `metadata`, `planning_attempt_count`, `active_correlation_id`, `lock_version`, timestamps, error attributes, `deleted_by`), and authoritative status backfill.
- `009_phase4_workflow_attempts`: Durable workflow attempt tracking ledger (`trip_workflow_attempts`) and consumer idempotency ledger (`processed_events`) with strict Row-Level Security.

**Current Revision Head:** `009_phase4_workflow_attempts`

---

## Expand-Contract Zero-Downtime Deployment Strategy

All schema changes across Phase 3 and Phase 4 adhere strictly to an **Expand-Contract Deployment Pattern** to ensure zero-downtime rolling upgrades:

1. **Expand Phase (Additive Migrations)**:
   - All schema additions (`ADD COLUMN IF NOT EXISTS`, `CREATE TABLE IF NOT EXISTS`) are purely additive and backward compatible with running application instances.
   - New columns MUST be nullable or supply sensible database-level default values (`DEFAULT`).
   - Existing table structures, existing foreign keys, and existing views remain intact.

2. **Migrate Phase (Dual Writing & Backfills)**:
   - Rolling application code versions read and write using new fields while maintaining fallback read support for legacy fields.
   - Data backfills execute in small, non-locking batches (e.g. status normalization `UPDATE trips SET status = 'PLANNING' WHERE status = 'GATHERING'`).

3. **Contract Phase (Legacy Cleanup)**:
   - Deprecated columns, unused indexes, or legacy fallback paths are removed in a subsequent additive migration only after 100% of production workloads are confirmed running on the updated codebase version.

---

## Lock Timeout Safeguards (`lock_timeout = '5s'`)

To prevent non-blocking DDL execution from causing lock starvation or cascade blocking in high-throughput production environments:

- Every Alembic migration upgrade (`upgrade()`) and downgrade (`downgrade()`) function MUST execute `SET lock_timeout = '5s';` as its very first database statement.
- If a migration cannot acquire an AccessExclusiveLock within 5 seconds due to concurrent transaction load, the migration fails fast, releases queue locks, and allows the Kubernetes migration Job (`job-migrations.yaml`) to retry cleanly.

---

## Operational Deployment Runbook Notes

### 1. Pre-Deployment Schema Verification
Before deploying a new application image or running database migrations, verify the current migration state:

```bash
# Check active migration head against database
alembic current

# Verify migration history tree linearity
alembic heads
```

### 2. Executing Migrations in Kubernetes
In Staging and Production Kubernetes clusters (`namespace: travelbrain`), database migrations are executed via an isolated batch Job prior to rolling out updated Deployment pods:

```bash
kubectl apply -f k8s/job-migrations.yaml
kubectl wait --for=condition=complete job/travelbrain-db-migrations -n travelbrain --timeout=120s
```

### 3. Emergency Rollback Procedures
If an application deployment or migration encounters an issue, rollback to the target revision:

```bash
# Rollback one single revision
alembic downgrade -1

# Rollback to specific target revision (e.g., Phase 3 HA head)
alembic downgrade 007_phase3_ha_performance
```

*Note: Downgrade functions respect `SET lock_timeout = '5s';` and safely drop additive tables or columns using `DROP TABLE IF EXISTS` and `DROP COLUMN IF EXISTS` without deleting primary tenant data.*

### 4. Row-Level Security (RLS) & Tenant Isolation Troubleshooting
All 17 domain tables enforce Row-Level Security (`FORCE ROW LEVEL SECURITY`). If queries return 0 rows unexpectedly:

1. Verify that the application database session set the tenant context prior to querying:
   ```sql
   SELECT current_setting('app.current_tenant_id', true);
   ```
2. Manually test setting tenant context in a psql diagnostic session:
   ```sql
   SELECT set_tenant_context('default');
   SELECT COUNT(*) FROM trips;
   ```
3. Ensure administrative cross-tenant maintenance tasks use `get_admin_conn()` which connects via `POSTGRES_MIGRATION_USER` (bypassing RLS policies for global retention/cleanup jobs).
