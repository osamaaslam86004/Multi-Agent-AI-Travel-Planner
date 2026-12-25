# Phase 6 Implementation Audit Results

**Audit input:** `TravelPlanner.zip`  
**Specification:** `travelbrain-phase-6-audit-and-implementation-roadmap.md`  
**Baseline:** Phase 3, Phase 4, and Phase 5 implementation plans included in the archive  
**Audit date:** 2026-12-25

## Executive result

The archive contains a substantial Phase 6 implementation: structured itinerary contracts and validation, model routing, agent planning, prompt governance, opt-in personalization, claim/evidence validation, AI usage/budget accounting, operational controls, and a consolidated Phase 6 Alembic revision.

The implementation is **not cleared for Phase 7**. The acceptance gate is not fully evidenced because the full test command has one environment-dependent import failure, Ruff and mypy could not be executed in this offline environment, the live database schema could not be inspected, and the repository's stated 310-test baseline does not match the 339 collected tests in this archive.

## Defects fixed in this audit

1. **Zero-valued budgets were not honored in the in-memory budget path.** `tenant_budget_usd or budget_usd` (and the equivalent user/agent expressions) treated an explicit zero limit as if no limit had been supplied. The fallback now checks `is not None`, matching the PostgreSQL path.
2. **Failed or timed-out agent calls released their entire reservation.** `AgentExecutionBoundary` initialized actual cost to zero and settled that amount in `finally`, even when a request may already have incurred provider charges. It now conservatively settles the reserved ceiling unless a successful result supplies an actual cost estimate.
3. **Two async lifecycle tests were silently not awaited.** They were `async def` methods on `unittest.TestCase`, so pytest emitted “coroutine was never awaited” warnings while treating them as passing tests. They are now pytest-discovered async functions and assert awaited calls.
4. **`requirements.txt` drifted from `uv.lock`.** The three differing pins (`google-auth`, `google-genai`, and `pygments`) were aligned to the lockfile. The remaining platform-specific `httpx2-jsfetch` lock entry is conditional on Emscripten and is not applicable to the project's normal Linux/Windows runtime target.

## Verification performed

- `alembic heads`: **one head**, `005_agent_expansion`.
- `uv lock --check --python /opt/pyvenv/bin/python --offline`: **passed**.
- Requirements/lock comparison: **no package-version mismatches** for the requirements target; the only lock-export-only package is Emscripten-specific.
- `python -m compileall -q services migrations`: **passed**.
- Focused Phase 6 tests (`test_ai_cost_budget.py`, `test_phase6_operational_controls.py`, `test_phase6_contract_router.py`): **15 passed**.

## Outstanding acceptance-gate items

1. **Ruff and mypy remain unverified.** Neither executable is installed in the provided runtime. Installing the locked test environment was attempted, but network access was unavailable and a required wheel was not cached. No claim of lint/type-check success is made.
2. **Live migration verification remains outstanding.** The Alembic revision graph has one head and migration files set `lock_timeout` at the start of upgrade/downgrade, but no target PostgreSQL database was available to compare actual DDL, RLS policies, and `alembic_version` state.
3. **OTLP exporter warnings occurred during tests.** The configured collector at `localhost:4318` was unavailable. Tests completed, but CI should either provide the collector or disable/export-suppress telemetry for unit runs.
4. **CI coverage should be checked against the agreed non-HA suite.** The roadmap itself notes a unit-only CI workflow versus a broader unit-plus-integration local suite.

## Decisions and scope

- Semantic caching remains disabled. This is consistent with the project owner's stated deferral pending a threat model, tenant/user isolation, freshness invalidation, and a measured baseline.
- The local inference configuration explicitly selects an external vLLM/Ollama-compatible runtime and rejects in-process inference. The deployment endpoint and runtime availability still need environment-level validation.
- Prompt definitions are source-controlled while database records hold activation pointers/audit state, avoiding two mutable prompt sources of truth.
- The migration README documents a fresh-database consolidated baseline, not an in-place upgrade path from retired revision histories. Do not apply it to an existing database without a separately validated migration strategy.

## Phase 7 decision

**Do not proceed to Phase 7 yet.** Re-run the complete suite in the project's supported Python 3.11 environment with the declared dependencies installed, run Ruff and mypy, verify the Phase 6 migration against a fresh PostgreSQL database, and reconcile the 310-versus-339 test baseline. The code fixes in this audit do not substitute for those outstanding acceptance checks.
