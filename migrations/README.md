# TravelBrain AI Alembic Schema

## Fresh Database Baseline

This repository intentionally keeps four consolidated revisions for a fresh database rebuild. The previous revision history (001 through 010, including 004b, 006, 007, and 008) has been retired and consolidated.

| Revision | File | Scope |
|---|---|---|
| `002_enterprise_identity_schema` | `002_enterprise_identity_schema.py` | Phase 2 identity, organization, federation, SSO and SCIM tables |
| `003_database_persistence_and_data_lifecycle` | `003_database_persistence_and_data_lifecycle.py` | Phase 3 core persistence, domain expansion, runtime identity tables, strict tenant RLS, retention attributes and indexes |
| `004_trip_lifecycle_workflow_management` | `004_trip_lifecycle_workflow_management.py` | Phase 4 trip lifecycle, workflow attempts, cancellation fencing and processed-event idempotency |
| `005_agent_expansion` | `005_ai_plateform_personalization_and_intelligence.py` | Consolidated Phase 6 AI platform schema: generation ledger, usage/budget accounting, preferences & personalization audit, provider quality & provenance, prompt activation pointers & activation audit, tenant hard-constraint policy persistence, and shadow policy (routing & claim validation) comparison audit tables |

**Alembic head:** `005_agent_expansion`.

### Consolidation Note
The Phase 6 schema additions are fully consolidated into revision `005_agent_expansion` (`005_ai_plateform_personalization_and_intelligence.py`). Separate Phase 6 migration files (`006_phase6_prompt_activation_and_audit.py`, `007_phase6_tenant_policy.py`, and `008_phase6_shadow_policy_comparison.py`) have been reconciled directly into revision `005_agent_expansion`. Do not create separate Alembic revisions for these tables on fresh baselines.

The consolidated revision includes:
- **AI Generation Ledger & Usage Attribution**: `ai_generation_records`, `provider_usage`, `llm_budget_reservations`, `provider_quality_observations`, and `llm_usage.generation_id` linkage.
- **Personalization & Preference Audit**: `user_preferences` expansion (weights & expirations) and `user_preference_audit` table.
- **Prompt Governance & Activation**: `prompt_active_pointers` and `prompt_activation_audit` tables with scope and tenant-level override audit history.
- **Tenant Policy Constraints**: `tenant_policies` table for hard tenant policy rules.
- **Shadow Policy Evaluation**: `ai_shadow_routing_audit` and `ai_shadow_claim_audit` tables for canary comparison of routing decisions and claim validation policies.

This is a rebuild-only migration baseline. It is not a compatibility migration path for an existing database that has recorded retired revisions. For this project workflow, create a fresh database and run:

```bash
alembic upgrade head
```

Every statement applies `SET lock_timeout = '5s'` before DDL. All tenant-owned tables enforce `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and a strict `app.current_tenant_id` policy (or `tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true)` for global-scope prompt records).

## Phase 6 Rollout and Rollback

For a fresh baseline, deploy the schema before application writers with `alembic upgrade head`. The application keeps legacy narrative fields and event names while adding structured itinerary and attribution fields. Roll forward by deploying schema first, then the application, then enabling tenant controls gradually. Roll back behavior by disabling the corresponding audited tenant control or restoring the prior prompt/model policy; do not downgrade a database containing Phase 6 records because downgrade removes generation, budget, provider-quality, prompt pointers, policy, and preference-audit data. This revision's downgrade is for disposable rebuild databases only.

## Tenant Isolation

Tenant-owned application queries must use `get_tenant_conn(tenant_id, ...)` or the established tenant transaction helper. The helper sets `app.current_tenant_id` transaction-locally. Missing tenant context is an error, not an unrestricted-query fallback. Cross-tenant operational maintenance must use the separately controlled admin connection.
