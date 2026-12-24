import pytest

from services.common.prompts import (
    ActivationScope,
    MissingPromptVariableError,
    OversizedVariableError,
    PromptRegistry,
    PromptRevision,
    PromptRiskClass,
    PromptTaskType,
    PromptVariable,
    TenantOverridePolicyViolationError,
)
from services.common.prompts.renderer import PromptRenderer


def test_registered_prompt_renders_required_variables_and_bounds_values() -> None:
    revision = PromptRevision(
        prompt_id="test_prompt",
        revision="v1.0.0",
        task_type=PromptTaskType.SYNTHESIS,
        template="Request: {request}\nEvidence: {evidence}",
        required_variables=[
            PromptVariable(name="request", required=True, max_length=100),
            PromptVariable(name="evidence", required=True, max_length=100),
        ],
    )
    registry = PromptRegistry()
    registry.register_revision(revision, set_as_default=True)
    rendered = PromptRenderer.render(
        registry.get("test_prompt", "v1.0.0"),
        {"request": "Paris", "evidence": "provider data"},
    )
    assert "Paris" in rendered.rendered_text
    assert "provider data" in rendered.rendered_text
    assert rendered.token_estimate > 0
    with pytest.raises(MissingPromptVariableError):
        PromptRenderer.render(
            registry.get("test_prompt", "v1.0.0"),
            {"request": "Paris"},
        )
    with pytest.raises(OversizedVariableError):
        PromptRenderer.render(
            registry.get("test_prompt", "v1.0.0"),
            {"request": "x" * 200, "evidence": "data"},
        )


@pytest.mark.asyncio
async def test_prompt_activation_and_tenant_override_governance() -> None:
    rev1 = PromptRevision(
        prompt_id="test_governance",
        revision="v1.0.0",
        task_type=PromptTaskType.SYNTHESIS,
        template="Input: {input}",
        required_variables=[PromptVariable(name="input", required=True)],
        risk_class=PromptRiskClass.LOW,
    )
    rev2 = PromptRevision(
        prompt_id="test_governance",
        revision="v2.0.0",
        task_type=PromptTaskType.SYNTHESIS,
        template="V2 Input: {input}",
        required_variables=[PromptVariable(name="input", required=True)],
        risk_class=PromptRiskClass.CRITICAL,
    )
    registry = PromptRegistry()
    registry.register_revision(rev1, set_as_default=True)
    registry.register_revision(rev2)
    active_rev, scope = await registry.get_active_revision("test_governance")
    assert active_rev.revision == "v1.0.0"
    assert scope == ActivationScope.GLOBAL
    pointer = await registry.activate_revision(
        "test_governance", "v2.0.0", scope=ActivationScope.GLOBAL
    )
    assert pointer.active_revision == "v2.0.0"
    with pytest.raises(TenantOverridePolicyViolationError):
        await registry.activate_revision(
            "test_governance",
            "v2.0.0",
            scope=ActivationScope.TENANT,
            tenant_id="tenant-1",
        )
