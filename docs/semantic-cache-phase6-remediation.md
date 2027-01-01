# Phase 6 Semantic Cache: Remaining-Gap Remediation

**Project:** TravelBrain / Multi-Agent Travel Planner  
**Scope:** Invalidation producers, 14-day acceptance automation, and no-cache bypass coverage.  
**Production posture:** `ENABLE_SEMANTIC_CACHE=false`; this work does not enable cache serving.

## 1. Executive summary

This change set closes the reachable Phase 6 gaps without introducing another microservice or changing the event-driven service topology.

Implemented:

- Preference create/update/delete operations now append tenant- and user-scoped invalidation events to the existing PostgreSQL transactional outbox. The existing outbox relay delivers them to `stream:travel:cache:invalidation`.
- Hard account deletion publishes a user-scoped privacy-purge event. A shared publisher contract also supports tenant-wide privacy purges, prompt releases, and provider credential rotations.
- Retry and itinerary-regeneration BFF routes now propagate `Cache-Control: no-cache` into the durable planning event, matching the existing plan endpoints.
- The synthesis worker runs a rolling 14-day acceptance evaluator every six hours and records each evaluation in `semantic_cache_acceptance_runs`.
- The gate fails closed unless there are at least 1,000 shadow pairs, at least 1,000 human-adjudicated pairs, at least 14 observed calendar days, precision of at least 99.5%, no unsupported-claim increase, p99 latency below 150 ms, and token savings of at least 30%.
- In-memory semantic-cache repository fallback now persists and purges entries consistently, fixing a pre-existing fallback test failure.

## 2. Invalidation producers

### Event path

```mermaid
flowchart LR
    A[Preference / privacy / prompt / credential mutation] --> B[Invalidation publisher]
    B --> C[(PostgreSQL transactional outbox)]
    C --> D[Existing outbox relay]
    D --> E[Redis Stream: cache invalidation]
    E --> F[Synthesis worker consumer]
    F --> G[SemanticCacheManager]
    G --> H[(Tenant/user-scoped cache purge)]
```

The publisher writes the invalidation record through the existing `write_outbox` repository. This preserves durable delivery and avoids introducing a second event transport.

### Producer coverage

| Event source | Implementation | Scope |
|---|---|---|
| Preference create/update | `db_save_user_preferences` | Tenant + user |
| Preference delete | `db_delete_user_preferences` | Tenant + user |
| Hard account deletion | `db_purge_hard_deleted_accounts` | Tenant + user |
| Tenant privacy purge | `publish_privacy_purge(..., tenant_wide=True)` | Entire tenant |
| Prompt activation/release | `publish_prompt_release` | Tenant + active prompt version |
| Provider credential rotation | `publish_provider_credential_rotation` | Entire tenant |

The repository currently has no prompt-release mutation endpoint or provider-credential-rotation workflow. Their typed publisher entrypoints are implemented, but there is no honest application call site to wire until those workflows exist. Call these publisher functions inside the corresponding future mutation workflows. This is a codebase boundary, not a reason to invent phantom endpoints.

## 3. Fourteen-day acceptance automation

The synthesis worker schedules the evaluator every six hours. Each run queries the rolling 14-day telemetry window and persists a durable result row.

The evaluator deliberately does **not** treat `pass_14day_benchmark` as proof of overall acceptance. It checks aggregate sample volume, distinct observation days, human adjudication, precision, unsupported-claim delta, p99 latency, and token-savings percentage independently.

New schema fields in revision `007_semantic_cache_acceptance_gate`:

- `adjudicated_correct`: nullable human/LLM-judge adjudication for each shadow pair.
- `unsupported_claim_delta_pct`: measured change against live synthesis.
- `p99_latency_ms`: measured p99 latency for the observed window.
- `token_savings_pct`: measured percentage reduction in token cost.
- `semantic_cache_acceptance_runs`: durable aggregate evaluation history.

**Fail-closed behavior:** absent measurements remain `NULL` and block acceptance. This archive does not yet contain a separate human/LLM adjudication service or a source for production p99 and token-savings percentages. The gate is automated, but the evidence inputs must be populated by the adjudication/observability process before it can pass. The worker never flips `ENABLE_SEMANTIC_CACHE` automatically.

## 4. No-cache bypass coverage

The following planning entrypoints carry the `Cache-Control: no-cache` header into `db_start_trip_planning`, which persists `cache_control_no_cache` in the planning event and barrier:

- `POST /api/v1/trips/{trip_id}/plan`
- `POST /api/v1/trips/plan` and `POST /api/v1/plan`
- `POST /api/v1/trips/{trip_id}/retry`
- `POST /api/v1/trips/{trip_id}/itinerary/regenerate`

The synthesis worker already reads the persisted flag and passes it to the semantic-cache manager. This closes the alternate retry/regeneration path that previously omitted the flag.

## 5. Architecture impact

No new microservice, queue, vector database, or orchestration layer was added. The changes reuse:

- BFF request handling for bypass capture;
- the PostgreSQL transactional outbox and existing relay;
- the existing Redis Streams invalidation consumer in the synthesis worker;
- the existing semantic cache manager and tenant-scoped PostgreSQL repository;
- the synthesis worker lifecycle for scheduled acceptance evaluation.

## 6. Validation performed

| Check | Result |
|---|---|
| Semantic cache unit tests + new acceptance/publisher tests | **27 passed** |
| Semantic cache DB repository integration tests (fallback mode) | **5 passed** |
| Combined targeted suite | **32 passed** |
| Full repository pytest suite | **One unrelated environment failure**: `redis` package missing while importing `services.auth_service.main`; remaining tests passed and expected live-provider/PostgreSQL tests skipped |
| Python compilation | **Passed** |
| Alembic heads | **Passed**: one head, `007_semantic_cache_acceptance_gate` |
| Ruff | **Not executed**: Ruff is not installed and the offline environment cannot fetch the locked tool |
| Mypy | **Not executed**: Mypy is not installed and the offline environment cannot fetch the locked tool |
| Live PostgreSQL migration/RLS execution | **Not executed in this environment** |

Commands executed:

```bash
python -m pytest tests/unit/common/test_semantic_cache.py tests/unit/common/test_semantic_cache_acceptance.py -q
python -m pytest tests/integration/database/test_phase6_semantic_cache_db.py tests/unit/common/test_semantic_cache.py tests/unit/common/test_semantic_cache_acceptance.py -q
python -m pytest tests -q
python -m compileall -q services/common/cache services/common/db_repositories/preferences.py services/common/db_repositories/semantic_cache.py services/synthesis_service/worker.py services/bff_gateway/main.py migrations/versions/007_semantic_cache_acceptance_gate.py
python -m alembic heads
```

I am not claiming Ruff or Mypy passed because neither executable was available. The full test suite is not green in this execution environment due to the missing `redis` dependency, not because of the new semantic-cache tests.

## 7. Deployment steps and safety

1. Apply `alembic upgrade head` to a fresh Phase 6 baseline.
2. Ensure the existing outbox relay is running and can publish to Redis Streams.
3. Deploy the synthesis worker with the acceptance loop.
4. Populate adjudication and measured KPI fields from the approved shadow adjudication and observability process.
5. Review `semantic_cache_acceptance_runs` before any serving canary.
6. Keep `ENABLE_SEMANTIC_CACHE=false` until all aggregate gates pass and a separate rollout approval is recorded.

Do not enable cache serving merely because a scheduled evaluator ran. A failed or incomplete evaluation is an explicit block.
