# Semantic Cache Audit and Remediation Report

**Project:** TravelBrain / Multi-Agent Travel Planner  
**Audit date:** 2026-12-31  
**Baseline:** Phase 3, Phase 4, Phase 5, Phase 6 audit/implementation roadmap, and `enterprise-semantic-caching-spec.md`  
**Scope:** Semantic-cache implementation, synthesis integration, event invalidation, persistence, migrations, configuration, and tests.  
**Production posture:** `ENABLE_SEMANTIC_CACHE=false` remains the recommended setting.

## 1. Executive summary

The current archive contained meaningful progress since the previous audit: the cache manager was connected to canonical synthesis, a prompt/user invalidation handler had been added, and per-hit shadow comparison logic existed. However, several of those changes were incomplete or not reachable in the actual execution path.

This remediation closes the implementation gaps that could be corrected within the existing Phase 6 architecture:

- Replaced the fake production embedding fallback with a real OpenAI-compatible embeddings HTTP client. Missing credentials or provider failures now result in a cache miss/write skip, never a fabricated embedding or a failed live synthesis.
- Added a shadow-candidate lookup path. Disabled shadow mode can inspect a cache candidate while the normal `lookup()` API still returns no serving hit.
- Persisted privacy-minimized shadow telemetry under tenant RLS, including claim/text parity, latency savings, and estimated model cost savings.
- Registered a durable semantic-cache invalidation consumer on the synthesis worker's Redis Streams lifecycle.
- Removed implicit `default` tenant fallback from recognized invalidation events and made required event fields fail closed.
- Corrected tenant-wide privacy purge semantics so a tenant purge cannot accidentally become a user-only purge.
- Fixed a critical synthesis identity omission: the worker did not pass the real `user_id`, so cache keys defaulted to `guest`; the actual user ID now reaches the cache-key builder through a separate argument and is not inserted into the LLM prompt context.
- Propagated tenant security tier, corporate-discount detection, and `Cache-Control: no-cache` through the BFF → outbox event → synthesis barrier → cache lookup path.
- Made missing or future-dated evidence timestamps non-cacheable and refused writes with no evidence or unavailable/stale/degraded provider status.
- Made cache adapter lookup/write failures degrade to live synthesis and rejected unknown vector-provider names rather than silently selecting in-memory storage.
- Added tenant-isolated shadow telemetry migration objects and updated migration documentation.

No new microservice was introduced. Existing service boundaries remain in place.

## 2. Findings and fixes

| Finding in supplied archive | Risk / discrepancy | Remediation |
|---|---|---|
| `ProductionEmbeddingProvider` delegated to `LocalEmbeddingProvider` | Hash/trigram vectors are not semantic embeddings and cannot safely represent the configured embedding model | Replaced with an OpenAI-compatible `/embeddings` HTTP request, dimension and finite-value validation, configurable endpoint and API key, and no fake fallback |
| Shadow lookup returned `None` before synthesis could compare it | Existing shadow telemetry branch was unreachable on a cache hit | Added `lookup_shadow_candidate()` for evaluation only; ordinary `lookup()` remains non-serving when disabled |
| Shadow telemetry was only logged | No durable evidence for the shadow benchmark | Added `db_record_semantic_cache_shadow_telemetry()` and a tenant-RLS telemetry table; raw query text is replaced by a keyed HMAC fingerprint |
| Invalidation consumer was not started by a worker | Event handler existed only as a callable class | Added a Redis Streams consumer to the synthesis worker |
| Missing tenant ID defaulted to `default` | An incomplete event could target an unintended tenant namespace | Recognized invalidation events now require explicit tenant scope |
| Tenant privacy purge with a user ID only purged that user | Tenant-wide privacy request could leave other tenant cache records behind | Tenant purge always invalidates the full tenant; user purge is a separate event path |
| Synthesis did not pass the real user ID | Cache keys fell back to the shared `guest` identity, weakening user isolation | Worker now passes the authenticated user ID as a dedicated synthesis argument, outside prompt context |
| Security tier and corporate discount bypasses were not supplied by synthesis | Manager had checks, but the production caller did not populate them | Synthesis now passes tenant policy security tier and conservative discount detection |
| `Cache-Control: no-cache` was not carried through workflow events | A caller bypass could be lost before asynchronous synthesis | BFF captures the header and persists a boolean through the planning event and barrier |
| Missing evidence fetch timestamps received a full domain TTL | Cache freshness could not be established | Missing, malformed, or materially future-dated fetch timestamps now yield TTL zero |
| Empty evidence collections or unavailable evidence could be cached | A cache record could be stored without trustworthy provenance/freshness inputs | Store refuses empty evidence and statuses other than `available`, `live`, or `cached` |
| Cache adapter exceptions could escape into synthesis | Optional cache infrastructure could fail the live request | Lookup/write adapter failures now degrade to cache miss/skip |
| Unknown vector provider names selected in-memory storage | Production misconfiguration could silently use volatile storage | Factory accepts only `pgvector`, `in_memory`, or `memory`; other values raise `ValueError` |
| Shadow telemetry migration did not exist | No durable tenant-isolated storage for shadow evaluation | Added `semantic_cache_shadow_telemetry`, forced RLS, and tenant/time index |
| Ruff/Mypy requirements differed from `uv.lock` | Tool versions were inconsistent across dependency declarations | Aligned `pyproject.toml` and `requirements.txt` tool pins to locked `mypy==2.4.1` and `ruff==0.17.6` |

## 3. Architecture impact

The architecture is strengthened, not replaced. The synthesis worker consumes the invalidation stream and calls the existing cache manager. The cache manager uses a configured embedding endpoint and the existing pgvector adapter. Shadow evaluation is written to PostgreSQL under tenant RLS.

```mermaid
flowchart TD
    A[Authenticated BFF request] --> B{Cache-Control no-cache?}
    B --> C[Planning event and durable synthesis barrier]
    C --> D[Synthesis worker]
    D --> E[Resolve tenant policy, preferences and provider evidence]
    E --> F[SemanticCacheManager]
    F --> G{Security, discount, advisory and freshness bypass?}
    G -->|Yes| H[Live multi-agent synthesis]
    G -->|No| I[PII-scrubbed scoped query]
    I --> J[Configured embedding API]
    J --> K[Pgvector tenant/user/preference/prompt filter]
    K --> L{Valid, fresh candidate?}
    L -->|No| H
    L -->|Serving enabled| M[Validated cached itinerary]
    L -->|Shadow mode| N[Candidate only, never served]
    N --> H
    H --> O[Validated live itinerary]
    O --> P[Shadow parity and cost/latency evaluation]
    P --> Q[(Tenant-RLS shadow telemetry)]
    O --> R[Evidence-aware cache write]
    R --> K
    S[Redis invalidation stream] --> T[Synthesis worker invalidation consumer]
    T --> U[User, prompt, provider or tenant purge]
    U --> K
```

### What changed

- Added a durable telemetry table, not a new service.
- Added one Redis Streams consumer in the existing synthesis worker.
- Added a remote embedding-provider boundary using the existing `httpx` dependency.
- Extended the existing planning event/barrier payload with the no-cache bypass bit.

### What did not change

- No new microservice, queue technology, vector database, or agent orchestration layer.
- Existing pgvector schema remains the semantic vector store.
- Existing tenant RLS connection helper remains the database access boundary.
- Semantic cache remains disabled by default.

## 4. Fine-tuning details

### 4.1 Real embeddings and failure behavior

`ProductionEmbeddingProvider` now calls an OpenAI-compatible endpoint. Configure:

- `SEMANTIC_CACHE_EMBEDDING_API_KEY` (preferred) or `OPENAI_API_KEY`.
- `SEMANTIC_CACHE_EMBEDDING_API_BASE_URL` (optional; defaults to `https://api.openai.com/v1`).
- `SEMANTIC_CACHE_EMBEDDING_MODEL` (existing feature-flag setting; default `text-embedding-3-small`).

The provider requires exactly 1536 finite numeric dimensions to match `vector(1536)`. If credentials, endpoint, or provider are unavailable, lookup returns a miss and store skips the write. The live synthesis path is not blocked by cache-provider failure. Do not configure an embedding model with a different dimension without a coordinated migration.

### 4.2 Shadow mode is candidate-only

- `enabled=false, shadow_mode=true`: lookup candidate is available only through `lookup_shadow_candidate()`; it is never returned by the serving lookup path.
- `enabled=false, shadow_mode=false`: no cache lookup or write.
- `enabled=true`: normal validated lookup can serve a hit; the configured shadow flag does not override the explicit serving flag.

The synthesis path uses the candidate-only method when the cache is disabled and shadow mode is active, runs live synthesis, then evaluates and persists the candidate/live comparison.

### 4.3 Durable invalidation

The synthesis worker consumes `stream:travel:cache:invalidation` using consumer group `cg-semantic-cache-invalidation`. Supported event type fragments:

- `user.preferences.updated` (requires `tenant_id` and `user_id`)
- `system.prompt.updated` / `prompt.version.released` (requires `tenant_id` and active or superseded prompt version)
- `provider.credentials.rotated` (requires `tenant_id`; conservatively purges the tenant cache)
- `tenant.privacy.purge_requested` (requires `tenant_id`; purges the entire tenant)
- `user.privacy.purge` (requires `tenant_id` and `user_id`)

Events must be published to the configured stream by the corresponding producer. The consumer is now live in the synthesis worker; producer publication is still an operational integration requirement.

### 4.4 Evidence freshness

A write requires at least one evidence record. Every record must have a parseable fetch timestamp; missing, malformed, or materially future-dated timestamps make the composite TTL zero. Explicit `expires_at` remains an upper bound. No artificial minimum TTL is applied.

### 4.5 Bypass propagation

The BFF reads `Cache-Control: no-cache` for the planning endpoints and carries the bypass flag through the durable planning event and Redis barrier. The synthesis manager also receives tenant security tier and a conservative corporate-discount signal derived from request text, preferences, and tenant policy.

## 5. Remaining gaps and production gates

The following are still open and are not claimed as fixed:

1. **Invalidation producers:** the consumer listens to `stream:travel:cache:invalidation`, but the archive does not contain publishers for all preference, prompt-release, credential-rotation, and privacy-purge events. Those producers must publish the documented event contract.
2. **14-day acceptance automation:** individual shadow evaluations are persisted, but a scheduled 14-day aggregate evaluator, 1,000-pair precision adjudication, and automatic promotion gate are not implemented. `pass_14day_benchmark` is a per-record indicator, not proof that the overall benchmark passed.
3. **Live PostgreSQL validation:** RLS, table policies, HNSW query plans, and migration execution were not tested against a running PostgreSQL/pgvector instance in this environment.
4. **External embedding validation:** the endpoint contract was tested with a mocked HTTP transport. No live API request was made. Production must verify endpoint/model compatibility, cost, rate limits, and data-processing terms.
5. **No-cache coverage:** the BFF planning endpoints carry the bypass flag; any alternate workflow entrypoint that bypasses those endpoints must propagate the same flag.
6. **Dependency lock consistency:** the Ruff/Mypy pins were aligned to `uv.lock`, but the archive still has other `pyproject.toml` versus `uv.lock` version differences (including LangChain and pydantic-settings). A full lock regeneration requires the project's intended dependency versions and a working package index; it was not safe to silently downgrade or re-resolve them here.

## 6. Validation performed

| Check | Result |
|---|---|
| Semantic-cache unit + DB/provider targeted tests | **25 passed** |
| Python compilation of modified modules | **Passed** |
| Alembic heads | **Passed**; one head: `006_semantic_cache_schema` |
| Full `pytest tests -q` | **One environment failure**: `services.auth_service.main` cannot import because `redis` is absent from the execution environment; remaining collected tests passed |
| Ruff | **Not run**; Ruff is not installed and offline package cache does not contain it |
| Mypy | **Not run**; Mypy is not installed and offline package cache does not contain it |
| Live PostgreSQL / RLS / HNSW | **Not run**; no live database available |
| Live embedding endpoint | **Not run**; mocked HTTP transport test passed |

Commands run:

```bash
python -m pytest tests/unit/common/test_semantic_cache.py tests/integration/database/test_phase6_semantic_cache_db.py tests/integration/providers/test_provider_cache_provenance.py -q
python -m pytest tests -q
python -m compileall -q <modified Python modules>
python -m alembic heads
```

The targeted suite passes. Ruff and Mypy remain unverified. No claim is made that they pass until the actual configured tool versions can be executed.

## 7. Deployment recommendation

Keep `ENABLE_SEMANTIC_CACHE=false`. Configure a real 1536-dimensional embedding endpoint before shadow collection. Publish invalidation events to the new stream, run the 14-day aggregate acceptance process, and validate RLS/HNSW behavior against PostgreSQL before considering a serving canary.
