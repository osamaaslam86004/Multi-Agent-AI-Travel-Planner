"""Strict template variable validation and rendering for prompt revisions."""

import math
from typing import Any

from services.common.prompts.models import (
    MissingPromptVariableError,
    OversizedVariableError,
    PromptRevision,
    RenderedPrompt,
    UnexpectedPromptVariableError,
)


class PromptRenderer:
    """Renders immutable prompt definitions with strict variable bounds and variable validation."""

    @staticmethod
    def render(revision: PromptRevision, variables: dict[str, Any]) -> RenderedPrompt:
        """Validate context variables and render the prompt template string.

        Args:
            revision: The immutable PromptRevision declaration.
            variables: Context variables passed for rendering.

        Returns:
            RenderedPrompt: Validated and rendered prompt object.

        Raises:
            MissingPromptVariableError: If required variables are missing.
            UnexpectedPromptVariableError: If undeclared variables are supplied.
            OversizedVariableError: If variable content exceeds character limit.
        """
        supplied_keys = set(variables.keys())

        # 1. Resolve required variables & defaults
        resolved_vars: dict[str, Any] = {}
        missing_required: set[str] = set()

        for req in revision.required_variables:
            if req.name in variables:
                resolved_vars[req.name] = variables[req.name]
            elif req.default_value is not None:
                resolved_vars[req.name] = req.default_value
            else:
                missing_required.add(req.name)

        if missing_required:
            raise MissingPromptVariableError(
                prompt_id=revision.prompt_id,
                revision=revision.revision,
                missing_vars=missing_required,
            )

        # 2. Resolve optional variables & defaults
        for opt in revision.optional_variables:
            if opt.name in variables:
                resolved_vars[opt.name] = variables[opt.name]
            elif opt.default_value is not None:
                resolved_vars[opt.name] = opt.default_value
            else:
                resolved_vars[opt.name] = ""

        # 3. Check for unexpected variables
        allowed_keys = revision.all_variable_names
        unexpected_keys = supplied_keys - allowed_keys
        if unexpected_keys:
            raise UnexpectedPromptVariableError(
                prompt_id=revision.prompt_id,
                revision=revision.revision,
                unexpected_vars=unexpected_keys,
            )

        # 4. Check length bounds for string variables
        all_declared = {
            v.name: v for v in (revision.required_variables + revision.optional_variables)
        }
        for name, val in resolved_vars.items():
            if isinstance(val, str) and name in all_declared:
                max_len = all_declared[name].max_length
                if len(val) > max_len:
                    raise OversizedVariableError(
                        variable_name=name,
                        actual_length=len(val),
                        max_length=max_len,
                    )

        # 5. Perform template string interpolation
        try:
            rendered_text = revision.template.format(**resolved_vars)
        except KeyError as e:
            # Fallback if standard string formatting fails on missing key
            key_name = str(e).strip("'")
            raise MissingPromptVariableError(
                prompt_id=revision.prompt_id,
                revision=revision.revision,
                missing_vars={key_name},
            ) from e

        # 6. Estimate token consumption (~4 characters per token heuristic)
        token_estimate = math.ceil(len(rendered_text) / 4.0)

        return RenderedPrompt(
            prompt_id=revision.prompt_id,
            revision=revision.revision,
            rendered_text=rendered_text,
            used_variables=resolved_vars,
            token_estimate=token_estimate,
        )
