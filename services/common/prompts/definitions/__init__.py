"""Built-in immutable prompt definitions for TravelBrain AI workflows."""

from services.common.prompts.definitions.synthesis import (
    SYNTHESIS_PROMPT_V1,
    SYNTHESIS_PROMPT_V2,
    register_synthesis_prompts,
)

__all__ = [
    "SYNTHESIS_PROMPT_V1",
    "SYNTHESIS_PROMPT_V2",
    "register_synthesis_prompts",
]
