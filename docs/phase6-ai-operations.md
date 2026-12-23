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

Change boolean runtime flags through `FeatureFlagManager.set_override`, supplying the authenticated actor ID and role set. The operation rejects non-admin actors and unknown flags, then updates the override and appends a `toggle_changed` event to the `tb:ff:audit` Redis stream in the same transaction. Review stream entries by flag, scope, actor, previous value, new value, and timestamp. If Redis is unavailable, the change fails closed and must not be reported as applied.
