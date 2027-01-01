# Phase 6 AI operations

## Model outage

Check the model route and provider health before changing `enabled_models`. Keep fallback order explicit in `task_model_preferences`. If no eligible model remains, synthesis fails and records a safe error; it must not publish a fabricated completed itinerary.

## Prompt rollback

Select a previously reviewed revision through `PromptRegistry.activate` with an explicit approved revision allowlist. Do not edit a published revision. Confirm `prompt_id` and `prompt_version` in generation and usage records after rollback.

## Budget exhaustion

Inspect tenant AI cost reporting and budget reservations. Reduce optional agent cost budgets or increase a policy limit through reviewed configuration. Mandatory requirements agents remain selected. A duplicate reservation is rejected to prevent a repeated billed call.

## Invalid structured output or unsupported claims

Review generation validation status, repair attempts, claim evidence references, and provider status. Unsupported claims remain labeled and should not be upgraded by manual interpretation.

## Preference deletion

Use the authenticated clear or delete preference endpoint. Confirm opt-in state is disabled and only changed field names, not preference values, appear in the audit record.

## Stale workflow recovery

Use existing Phase 4 workflow recovery and cancellation controls. Verify attempt fencing before replay; generation reservations remain idempotent per attempt/task intent.

## Operational toggle changes

Tenant administrators can update an allowlisted boolean control through `PUT /api/v1/tenant/ai-controls` with `{ "flag_name": "enable_model_groq", "enabled": false }`. The operation requires CSRF validation and an owner/admin/tenant-admin role. Model overrides cannot enable a model excluded by the environment model allowlist; required synthesis and travel-requirements agents cannot be disabled. The operation updates the tenant override and appends a `toggle_changed` event to the `tb:ff:audit` Redis stream in the same transaction (trimmed to 10,000 events). Review stream entries by flag, scope, actor, previous value, new value, and timestamp. If Redis is unavailable, the change fails closed and must not be reported as applied.

## Semantic cache invalidation and acceptance

Preference mutations append `user.preferences.updated` to the PostgreSQL outbox in the same transaction as the preference change. The outbox relay delivers it to `stream:travel:cache:invalidation`; the synthesis worker consumer applies the tenant/user-scoped purge. Hard account deletion emits `user.privacy.purge_requested`. Tenant privacy purge, prompt release, and provider credential rotation producers should use `publish_privacy_purge`, `publish_prompt_release`, and `publish_provider_credential_rotation` from `services.common.cache.invalidation_events` respectively.

The synthesis worker evaluates the rolling 14-day benchmark every six hours and records each result in `semantic_cache_acceptance_runs`. Shadow-pair rows require adjudication and measured KPI inputs (`adjudicated_correct`, `unsupported_claim_delta_pct`, `p99_latency_ms`, and `token_savings_pct`). Missing inputs intentionally fail the gate. Review the latest aggregate result before any serving canary; the evaluator never enables semantic cache serving automatically. Keep `ENABLE_SEMANTIC_CACHE=false` until all thresholds pass and a separate rollout approval is recorded.
