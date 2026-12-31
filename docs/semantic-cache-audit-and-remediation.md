# Semantic Caching Audit and Remediation Report

**Project:** TravelBrain / Multi-Agent Travel Planner  
**Audit scope:** `enterprise-semantic-caching-spec.md`, semantic-cache manager, pgvector adapter, database repository, Alembic migration, feature flags, and semantic-cache tests.  
**Execution posture:** Semantic cache remains disabled for response serving. Shadow mode is non-serving.

## 1. Executive summary

The supplied specification describes a stronger system than the code actually implemented. The code had a useful foundation (tenant/user metadata scoping, claim-status checks, and domain TTL calculation), but several correctness and security controls were incomplete or contradicted by the implementation.

The most consequential defects were:

1. **Prompt invalidation could delete the wrong scope.** The pgvector adapter only understood tenant and user filters. A prompt-version-only invalidation fell through to a tenant-wide delete using a synthetic `default` tenant.
2. **Shadow mode could return a cached response.** The default configuration was `enabled=false, shadow_mode=true`, but `lookup()` returned the match, which made the supposed shadow configuration capable of serving cached output.
3. **Expired evidence could still be cached.** Composite TTL had a 60-second floor, so evidence with zero remaining lifetime could be kept for another minute.
4. **Evidence's explicit `expires_at` was ignored.** The effective lifetime could exceed an upstream evidence record's own expiry.
5. **Malformed evidence timestamps failed open.** A malformed timestamp was treated like a missing timestamp and received the full domain TTL.
6. **Pgvector scope and vector inputs were under-validated.** Missing tenant/user/preference/prompt scope, invalid vector dimensions, and non-finite vector values could reach persistence/search.
7. **The vector deletion adapter silently ignored filters it did not understand.** This made invalidation behavior unsafe and difficult to reason about.
8. **The migration was disconnected from the Alembic head.** It branched from revision `003_database_persistence_and_data_lifecycle` while the main chain continued through `004_trip_lifecycle_workflow_management` and `005_agent_expansion`.
9. **The pgvector migration omitted a vector index.** It had B-tree lookup/expiry indexes only, despite the semantic similarity query requiring vector distance ordering.
10. **The RLS policy lacked `WITH CHECK` and `FORCE ROW LEVEL SECURITY`.** The policy constrained reads but did not explicitly enforce the same tenant condition on writes, and table owners could bypass RLS unless forced.

These defects have been remediated in the accompanying patch. The migration now has a single Alembic head, and the targeted semantic-cache tests pass.

## 2. Findings and remediation

| Area | Finding | Remediation |
|---|---|---|
| Shadow behavior | `enabled=false` with `shadow_mode=true` could return cached output. | Shadow mode now performs candidate lookup/audit logging but always returns `None`; serving requires `enabled=true`. |
| Explicit bypass | `lookup()` did not expose the `Cache-Control: no-cache` bypass argument. | Added `cache_control_no_cache` to the lookup API and forwarded it to Gate 1. |
| Tenant/user/prompt scope | Empty scope values could reach cache-key construction and pgvector operations. | Required non-empty tenant, user, preference fingerprint, and prompt-version scope for pgvector search/write. |
| Tenant write integrity | Pgvector upsert did not check metadata tenant against the tenant argument. | Rejects tenant mismatch before issuing SQL. |
| Filtered deletion | Pgvector deletion only supported user or tenant, and other filters fell back to tenant-wide deletion. | Added an allowlisted, parameterized filter builder for cache ID, user, prompt version, and preference fingerprint; tenant is always mandatory. |
| Prompt invalidation | Prompt invalidation omitted tenant scope. | `invalidate_prompt_version()` now requires tenant ID and deletes only that tenant's matching prompt version. |
| TTL floor | `max(60, ttl)` could extend stale evidence. | Expired evidence now produces TTL `0`, and `store()` refuses the write. |
| Explicit evidence expiry | Evidence `expires_at` was not part of the composite TTL. | Composite TTL is now bounded by both domain TTL and explicit evidence expiry, including serialized dictionary records. |
| Timestamp parsing | Invalid serialized timestamps were treated as missing timestamps. | Malformed non-empty timestamps now fail closed with TTL `0`. Naive datetimes are normalized to UTC and future fetch times do not inflate TTL. |
| Cache payload validation | Lookup assumed the payload existed and had the expected shape. | Malformed payloads are ignored; hydrated tenant and user identity are checked against the request while allowing semantically equivalent query wording. |
| Vector validation | Invalid dimensions and NaN/Infinity values could be passed to pgvector. | Pgvector operations require 1536 finite dimensions; similarity threshold and `top_k` are range-checked. |
| Cache identifiers | Manager used a truncated MD5-derived identifier. | Cache writes now use UUID-based identifiers. |
| Repository upsert | Conflict updates could leave stale scope/vector/query columns. | Conflict update now refreshes all persisted cache fields. Repository inputs are validated. |
| Migration chain | Semantic-cache revision formed a second Alembic head. | Kept the existing migration file path for safe patch replacement, changed its revision ID to `006_semantic_cache_schema`, and made it depend on `005_agent_expansion`. |
| RLS | Policy had only `USING`. | Added `FORCE ROW LEVEL SECURITY` and matching `WITH CHECK`. |
| Vector index | No HNSW vector index existed. | Added `idx_semantic_cache_vector_hnsw` with cosine ops. Expiry remains a query predicate rather than a partial-index predicate because time functions are not immutable. |
| Migration documentation | README described the former revision chain and old head. | Updated semantic-cache revision, vector index, and Alembic head documentation. |

## 3. Architecture changes

No new microservice or external infrastructure dependency was introduced. The existing manager → adapter → PostgreSQL architecture remains intact. The change is a tightening of the contracts between those layers:

- The manager now owns serving-vs-shadow semantics and rejects stale evidence before persistence.
- The adapter enforces complete tenant/user/preference/prompt scope and performs only explicitly supported invalidation filters.
- PostgreSQL remains the durable vector store, with forced RLS and an HNSW cosine index.
- The migration is now in the main Alembic chain.

```mermaid
flowchart TD
    A[Incoming synthesis request] --> B[Gate 1: security and no-cache bypass]
    B -->|Bypass| L[Live multi-agent synthesis]
    B -->|Cleared| C[Build PII-scrubbed scoped cache key]
    C --> D[Embedding provider]
    D --> E[Vector adapter]
    E --> F[(Pgvector tenant_iso_semantic_cache)]
    F --> G[Scope and similarity filter]
    G --> H[Payload and claim validation]
    H --> I[Evidence-aware composite expiry]
    I --> J{Serving enabled?}
    J -->|Yes| K[Return cached itinerary]
    J -->|No: shadow mode| M[Record candidate hit; continue live synthesis]
    M --> L
    H -->|Invalid payload or claims| L
```

The diagram shows the intended control flow. The current shadow audit is application logging, not a complete structured shadow-evaluation pipeline.

## 4. Fine-tuning and design improvements

### 4.1 Freshness is a hard upper bound

The effective cache expiry is the earliest of:

- `fetched_at + DomainTTL(domain)` for each evidence record;
- an explicit `EvidenceRecord.expires_at`, when present; and
- the existing payload expiry at lookup time.

An already-expired record no longer receives an artificial 60-second grace period. Malformed serialized timestamps are treated as unsafe, not as fresh data.

### 4.2 Shadow mode is non-serving

The flag semantics are now:

| `enabled` | `shadow_mode` | Behavior |
|---:|---:|---|
| false | false | No cache read or write |
| false | true | Candidate lookup and cache population for shadow evaluation; never return a cached payload |
| true | either | Cache lookup may serve a validated hit |

The production default remains `enabled=false`. A deployment should not enable serving merely because shadow mode is enabled.

### 4.3 Tenant scoping is mandatory at every persistence boundary

Search and write operations require tenant, user, preference fingerprint, and prompt version. Delete operations require tenant scope and only accept allowlisted additional filters. Prompt invalidation is tenant-scoped. PostgreSQL RLS independently applies the same tenant boundary, including write checks.

### 4.4 Query index design

The HNSW index uses `vector_cosine_ops`, matching the `query_vector <=> query` distance operator. Expiry is checked in the SQL lookup predicate. A time-dependent partial-index predicate was intentionally avoided because PostgreSQL requires immutable functions in index predicates.

## 5. Important gaps that remain open

The codebase still does **not** implement every capability described in the specification. These are not represented as completed in this patch:

1. **Production-grade embeddings are not implemented.** `LocalEmbeddingProvider` is a deterministic hash/trigram test/offline placeholder, not a semantic embedding model. The `semantic_cache_embedding_model` setting is not wired to a real embedding client. Do not enable production serving with this provider.
2. **The configured vector-provider setting is not wired into manager construction.** `SemanticCacheManager` defaults to the in-memory adapter. Production startup must explicitly inject `PgvectorStoreAdapter` and a real, dimension-compatible embedding provider.
3. **Event-driven invalidation is not wired.** The manager exposes manual invalidation methods, but no durable consumer subscribes to `user.preferences.updated`, `system.prompt.updated`, `provider.credentials.rotated`, or `tenant.privacy.purge_requested`. Until a consumer is implemented and tested, invalidation relies on explicit calls and TTL expiry.
4. **Shadow telemetry is incomplete.** A shadow hit is logged, but the required structured comparison against live output, claim parity evaluation, latency/cost measurement, and 14-day acceptance benchmark are not implemented by this cache module.
5. **Prompt-version invalidation API deletes a specified version.** A prompt-release event consumer still needs a clear contract for determining and purging all superseded versions within a tenant.
6. **Safety checks are caller-supplied booleans.** The cache manager does not itself call requirements or advisory providers. The synthesis orchestration layer must obtain authoritative safety state and pass `active_travel_advisories=True` before lookup.
7. **The cache manager is not integrated into the synthesis request path in this archive.** The classes and tests exist, but no production request path invokes the manager. This means the current implementation is not an active production cache.

These are deployment blockers, not reasons to enable the feature. They require explicit contracts with the event consumer, synthesis orchestrator, embedding provider, and telemetry pipeline. Guessing those interfaces would create a second architecture rather than a safe patch.

## 6. Validation performed

| Check | Result |
|---|---|
| Semantic-cache unit tests | **16 passed** |
| Semantic-cache DB repository integration test | **Passed** (test fallback path; not a live PostgreSQL/RLS test) |
| Combined targeted command | **16 passed** |
| Python bytecode compilation | **Passed** for modified Python modules and tests |
| Alembic heads | **Passed**; one head: `006_semantic_cache_schema` |
| Full repository test suite | **One environment failure**: `tests/test_entrypoints.py::test_entrypoint_import[services.auth_service.main]` could not import `redis` because the supplied execution environment lacks the declared `redis` dependency. Other collected tests passed. |
| Ruff | **Not run**; Ruff is not installed in the execution environment, and package download was unavailable. |
| Mypy | **Not run**; Mypy is not installed in the execution environment, and package download was unavailable. |
| Live PostgreSQL RLS/HNSW validation | **Not run**; no live database was available. |

Commands run:

```bash
python -m pytest tests/unit/common/test_semantic_cache.py tests/integration/database/test_phase6_semantic_cache_db.py -q
python -m pytest tests -q
python -m alembic heads
python -m compileall -q services/common/cache/semantic_cache.py services/common/db_repositories/semantic_cache.py migrations/versions/004_semantic_cache_schema.py tests/unit/common/test_semantic_cache.py
```

The targeted semantic-cache test suite passes. Ruff, Mypy, and live PostgreSQL checks remain unverified in this environment; this report does not claim otherwise.

## 7. Deployment recommendation

Keep `ENABLE_SEMANTIC_CACHE=false`. Before a production canary, complete the real embedding-provider integration, explicit pgvector adapter wiring, event-driven invalidation consumer, structured shadow telemetry and parity benchmark, and live PostgreSQL RLS/HNSW integration tests. Only then evaluate the specification's precision, claim-parity, latency, cost, and purge-compliance gates.
