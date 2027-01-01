# TravelBrain AI Alembic Schema
## Fresh Database Baseline
This repository intentionally keeps consolidated revisions for a fresh database rebuild. The legacy revision history (001 through 010, including the former 006, 007, and 008 revisions) has been retired and consolidated. The current semantic-cache revision is `007_semantic_cache_acceptance_gate`.
| Revision | File | Scope |
|---|---|---|
| `002_enterprise_identity_schema` | `002_enterprise_identity_schema.py` | Phase 2 identity, organization, federation, SSO and SCIM tables |
| `003_database_persistence_and_data_lifecycle` | `003_database_persistence_and_data_lifecycle.py` | Phase 3 core persistence, domain expansion, runtime identity tables, strict tenant RLS, retention attributes and indexes |
| `004_trip_lifecycle_workflow_management` | `004_trip_lifecycle_workflow_management.py` | Phase 4 trip lifecycle, workflow attempts, cancellation fencing and processed-event idempotency |
| `005_agent_expansion` | `005_ai_plateform_personalization_and_intelligence.py` | Consolidated Phase 6 AI platform schema: generation ledger, usage/budget accounting, preferences & personalization audit, provider quality & provenance, prompt activation pointers & activation audit, tenant hard-constraint policy persistence, and shadow policy (routing & claim validation) comparison audit tables |
| `006_semantic_cache_schema` | `004_semantic_cache_schema.py` | Phase 6 enterprise semantic cache schema: pgvector vector table, tenant-scoped RLS, lookup/expiry/HNSW indexes, and tenant-isolated shadow telemetry table |
| `007_semantic_cache_acceptance_gate` | `007_semantic_cache_acceptance_gate.py` | Adds human-adjudication and measured KPI columns plus durable 14-day acceptance-run history; promotion gate is fail-closed |

**Alembic head:** `007_semantic_cache_acceptance_gate`.

### Consolidation & Semantic Cache Note
The Phase 6 AI platform schema additions are consolidated into revision `005_agent_expansion` (`005_ai_plateform_personalization_and_intelligence.py`), and Phase 6 Enterprise Semantic Caching schema follows it via revision `006_semantic_cache_schema` (`004_semantic_cache_schema.py`), then revision `007_semantic_cache_acceptance_gate` adds benchmark adjudication and evaluation history.

The Phase 6 schema baseline includes:
- **Enterprise Semantic Cache (`004_semantic_cache_schema.py`)**: Enables the `vector` extension and creates `tenant_iso_semantic_cache` with pgvector 1536-dimensional query vectors, serialized JSONB itinerary payloads, preference fingerprinting (`preference_hash`), prompt version tagging, and composite TTL expiry tracking (`min_expires_at`). Enforces forced PostgreSQL Row-Level Security and tenant-scoped compound, expiry, and HNSW cosine indexes.
- **Semantic Cache Shadow Telemetry**: Creates `semantic_cache_shadow_telemetry` with forced tenant RLS, per-hit similarity/claim/text parity, latency and estimated token-cost savings, benchmark outcome, and a one-way query fingerprint rather than raw query text. Revision 007 adds nullable human adjudication, unsupported-claim delta, p99 latency, and token-savings percentage inputs, plus durable acceptance-run history. The gate fails closed until required adjudicated and measured values exist.
- **AI Generation Ledger & Usage Attribution**: `ai_generation_records`, `provider_usage`, `llm_budget_reservations`, `provider_quality_observations`, and `llm_usage.generation_id` linkage.
- **Personalization & Preference Audit**: `user_preferences` expansion (weights & expirations) and `user_preference_audit` table.
- **Prompt Governance & Activation**: `prompt_active_pointers` and `prompt_activation_audit` tables with scope and tenant-level override audit history.
- **Tenant Policy Constraints**: `tenant_policies` table for hard tenant policy rules.
- **Shadow Policy Evaluation**: `ai_shadow_routing_audit` and `ai_shadow_claim_audit` tables for canary comparison of routing decisions and claim validation policies.

This is a rebuild-only migration baseline. For this project workflow, create a fresh database and run:
```bash
alembic upgrade head
```
Every statement applies `SET lock_timeout = '5s'` before DDL. All tenant-owned tables enforce `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, and a strict `app.current_tenant_id` policy (or `tenant_id IS NULL OR tenant_id = current_setting('app.current_tenant_id', true)` for global-scope prompt records).

## Phase 6 Rollout and Rollback
For a fresh baseline, deploy the schema before application writers with `alembic upgrade head`. The application keeps legacy narrative fields and event names while adding structured itinerary, vector semantic caching, and attribution fields. Roll forward by deploying schema first, then the application, then enabling tenant controls gradually. Roll back behavior by disabling the corresponding audited tenant control or restoring the prior prompt/model policy; do not downgrade a database containing Phase 6 records because downgrade removes generation, budget, provider-quality, prompt pointers, policy, semantic cache, and preference-audit data. This revision's downgrade is for disposable rebuild databases only.

## Tenant Isolation
Tenant-owned application queries must use `get_tenant_conn(tenant_id, ...)` or the established tenant transaction helper. The helper sets `app.current_tenant_id` transaction-locally. Missing tenant context is an error, not an unrestricted-query fallback. Cross-tenant operational maintenance must use the separately controlled admin connection.
