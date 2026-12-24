"""Immutable Prompt Revisions for Synthesis Agent Workflows."""

from services.common.prompts.models import (
    PromptRevision,
    PromptRiskClass,
    PromptTaskType,
    PromptVariable,
)
from services.common.prompts.registry import PromptRegistry

SYNTHESIS_PROMPT_V1 = PromptRevision(
    prompt_id="synthesis_itinerary_generator",
    revision="v1.0.0",
    task_type=PromptTaskType.SYNTHESIS,
    owner="synthesis-team",
    description="Initial synthesis prompt revision for generating structured travel itineraries.",
    template="""You are TravelBrain AI Synthesis Agent. Create a structured travel itinerary for the given request.

<trip_request>
{destination_and_dates}
</trip_request>

<user_preferences>
{user_preferences_summary}
</user_preferences>

<provider_data>
{provider_evidence_context}
</provider_data>

Produce a valid JSON itinerary adhering strictly to schema version v1.""",
    required_variables=[
        PromptVariable(
            name="destination_and_dates",
            required=True,
            description="Target destination, trip duration, and dates.",
            max_length=4096,
        ),
        PromptVariable(
            name="provider_evidence_context",
            required=True,
            description="Normalized provider data and evidence context.",
            max_length=32768,
        ),
    ],
    optional_variables=[
        PromptVariable(
            name="user_preferences_summary",
            required=False,
            default_value="No special user preferences provided.",
            description="Resolved user preference summary.",
            max_length=4096,
        ),
    ],
    output_schema_version="v1",
    token_budget=4096,
    risk_class=PromptRiskClass.LOW,
    status="ACTIVE",
)

SYNTHESIS_PROMPT_V2 = PromptRevision(
    prompt_id="synthesis_itinerary_generator",
    revision="v2.0.0",
    task_type=PromptTaskType.SYNTHESIS,
    owner="synthesis-team",
    description="V2 synthesis prompt enforcing claim-level provenance, official safety sources, and explicit precedence rules.",
    template="""You are TravelBrain AI Synthesis Agent (Version 2).

System Policy Constraints:
- Current-trip instructions outrank saved preferences.
- Tenant constraints remain mandatory hard requirements.
- Factual claims regarding visa, safety, and entry requirements MUST retain official provider provenance.

<trip_request>
{destination_and_dates}
</trip_request>

<user_preferences>
{user_preferences_summary}
</user_preferences>

<tenant_policy>
{tenant_policy_constraints}
</tenant_policy>

<provider_data>
{provider_evidence_context}
</provider_data>

Output a fully structured itinerary with claim-level attribution.""",
    required_variables=[
        PromptVariable(
            name="destination_and_dates",
            required=True,
            description="Destination and timing details.",
            max_length=4096,
        ),
        PromptVariable(
            name="provider_evidence_context",
            required=True,
            description="Verified provider evidence payload.",
            max_length=32768,
        ),
    ],
    optional_variables=[
        PromptVariable(
            name="user_preferences_summary",
            required=False,
            default_value="No user preferences.",
            description="Resolved preferences.",
            max_length=4096,
        ),
        PromptVariable(
            name="tenant_policy_constraints",
            required=False,
            default_value="Default tenant policy.",
            description="Tenant hard constraints.",
            max_length=4096,
        ),
    ],
    output_schema_version="v2",
    token_budget=6144,
    risk_class=PromptRiskClass.MEDIUM,
    status="ACTIVE",
)


def register_synthesis_prompts(registry: PromptRegistry) -> None:
    """Register built-in synthesis prompt revisions with the provided registry."""
    registry.register_revision(SYNTHESIS_PROMPT_V1, set_as_default=True)
    registry.register_revision(SYNTHESIS_PROMPT_V2, set_as_default=False)
