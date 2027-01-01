# Phase 6 AI platform rollout

## Compatibility boundary

The canonical itinerary document and validation report are additive. Synthesis continues to emit the legacy narrative and legacy itinerary projection for current consumers. CloudEvent names and stream names remain unchanged; `traceparent` is an envelope field and structured attribution stays optional.

The consolidated Phase 6 database additions live in `migrations/versions/005_ai_plateform_personalization_and_intelligence.py` under Alembic revision `005_agent_expansion`. For a fresh baseline, migrate before deploying code that writes the generation, budget, preference-audit, or provider-quality records. Existing databases on the retired migration history need an expand migration before those writers are enabled. Do not downgrade a database containing Phase 6 records; disable behavior through tenant controls and roll forward with a reviewed migration.

## Independent controls

Environment settings establish hard defaults and the model allowlist. Tenant administrators can independently control task routing, each configured model, optional agents, prompt registry use, claim validation, and preference memory through the audited tenant control endpoint. Required travel-requirements and synthesis agents remain enabled. Prompt-store/control-store failure stops synthesis explicitly; it does not select an unapproved prompt. Disabling claim validation labels every claim as low-confidence AI inference rather than treating it as verified.

Semantic response caching remains off by default. Provider prompt-prefix cache reports are not semantic cache results. Do not enable semantic caching until a tenant/user-scoped implementation has freshness, invalidation, and attribution coverage.

## Canary and rollback sequence

1. Deploy and verify schema, then deploy code with environment defaults unchanged.
2. Observe internal traffic and compare route decisions, validation results, fallback rate, latency, cache freshness, and estimated cost per trip.
3. Enable a model or optional agent for one tenant at a time through the control endpoint. Keep each change's audit event and trace sample for review.
4. Enable prompt registry, personalization, and claim validation separately. Keep prompt revisions immutable and use the audited control to disable registry use if the store fails.
5. Expand only after generation failure rate, unsupported-claim rate, per-trip cost, and user feedback remain within the release team's agreed thresholds.
6. Roll back by disabling the affected tenant control or restoring the prior approved prompt/model configuration. Preserve database records and roll forward; do not run the destructive Phase 6 downgrade on live data.

## Final verification handoff

Run the accepted non-HA suite from the repository root:

```powershell
pytest -v
```

The CI workflow uses the same complete `tests/` suite. Record the exact test counts, skipped tests, warnings, and command in the release handoff. PostgreSQL/Redis integration requirements must be provided by CI services or explicitly marked as skipped by their test fixtures; unit and fake-provider tests must not depend on external AI credentials.

## Semantic-cache acceptance gate

The semantic-cache 14-day gate is evaluated every six hours by the synthesis worker. The gate requires at least 1,000 shadow pairs and 1,000 adjudicated pairs across 14 observed calendar days, precision of at least 99.5%, no unsupported-claim increase, p99 latency below 150 ms, and token savings of at least 30%. The evaluator persists aggregate results in `semantic_cache_acceptance_runs` and fails closed when any evidence field is missing. It does not change the serving feature flag; semantic caching remains disabled until the gate passes and a separately approved canary is initiated.
