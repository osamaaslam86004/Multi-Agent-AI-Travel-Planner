"""Governance and security policy for prompt revisions and tenant overrides."""

from services.common.prompts.models import (
    PromptRevision,
    PromptRiskClass,
    TenantOverridePolicyViolationError,
)


class PromptPolicy:
    """Enforces authorization and risk-based validation rules for prompt overrides."""

    def __init__(
        self,
        allow_tenant_overrides: bool = True,
        allowed_override_risk_classes: set[PromptRiskClass] | None = None,
        prohibited_override_prompts: set[str] | None = None,
        trusted_policy: str | None = None,
    ) -> None:
        self.allow_tenant_overrides = allow_tenant_overrides
        self.allowed_override_risk_classes = allowed_override_risk_classes or {
            PromptRiskClass.LOW,
            PromptRiskClass.MEDIUM,
        }
        self.prohibited_override_prompts = prohibited_override_prompts or {
            "system_safety_policy",
            "claim_validation_rules",
            "security_guardrails",
        }
        self.trusted_policy = trusted_policy or (
            "System Policy Constraints: Current-trip instructions outrank saved preferences. "
            "Tenant constraints remain mandatory hard requirements. "
            "Factual claims regarding visa, safety, and entry requirements MUST retain official provider provenance."
        )

    def validate_tenant_override(
        self, tenant_id: str, prompt_id: str, revision: PromptRevision
    ) -> None:
        """Verify if a tenant is authorized to override a specific prompt revision.
        Raises:
            TenantOverridePolicyViolationError if the override is prohibited by policy.
        """
        if not self.allow_tenant_overrides:
            raise TenantOverridePolicyViolationError(
                tenant_id=tenant_id,
                prompt_id=prompt_id,
                reason="Tenant prompt overrides are disabled in current environment policy.",
            )
        if prompt_id in self.prohibited_override_prompts:
            raise TenantOverridePolicyViolationError(
                tenant_id=tenant_id,
                prompt_id=prompt_id,
                reason=f"Prompt '{prompt_id}' is a protected platform policy prompt and cannot be overridden by tenants.",
            )
        if revision.risk_class not in self.allowed_override_risk_classes:
            raise TenantOverridePolicyViolationError(
                tenant_id=tenant_id,
                prompt_id=prompt_id,
                reason=f"Prompt revision risk class '{revision.risk_class.value}' is not permitted for tenant override (allowed: {[rc.value for rc in self.allowed_override_risk_classes]}).",
            )
