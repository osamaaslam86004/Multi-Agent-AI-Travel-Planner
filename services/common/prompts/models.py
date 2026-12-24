"""Domain models, enums, schemas, and exceptions for Phase 6 prompt governance."""

from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# --- Enums ---


class ActivationScope(str, Enum):
    """Scope of prompt revision activation or override."""

    GLOBAL = "GLOBAL"
    ENVIRONMENT = "ENVIRONMENT"
    TENANT = "TENANT"


class ActivationAction(str, Enum):
    """Audit action type for prompt activation/rollback operations."""

    ACTIVATE = "ACTIVATE"
    ROLLBACK = "ROLLBACK"
    TENANT_OVERRIDE_CREATE = "TENANT_OVERRIDE_CREATE"
    TENANT_OVERRIDE_DISABLE = "TENANT_OVERRIDE_DISABLE"
    TENANT_OVERRIDE_REMOVE = "TENANT_OVERRIDE_REMOVE"


class PromptRiskClass(str, Enum):
    """Risk classification for prompt definitions."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class PromptTaskType(str, Enum):
    """Task type profile for prompt definitions."""

    SYNTHESIS = "SYNTHESIS"
    EXTRACTION = "EXTRACTION"
    REPAIR = "REPAIR"
    EVIDENCE_REVIEW = "EVIDENCE_REVIEW"
    CLASSIFICATION = "CLASSIFICATION"


# --- Exceptions ---


class PromptError(Exception):
    """Base exception for all prompt subsystem errors."""


class PromptNotFoundError(PromptError):
    """Raised when a prompt ID is not registered."""

    def __init__(self, prompt_id: str):
        super().__init__(f"Prompt ID '{prompt_id}' is not registered.")
        self.prompt_id = prompt_id


class PromptRevisionNotFoundError(PromptError):
    """Raised when a specific revision of a prompt is not found."""

    def __init__(self, prompt_id: str, revision: str):
        super().__init__(f"Revision '{revision}' for prompt '{prompt_id}' was not found.")
        self.prompt_id = prompt_id
        self.revision = revision


class MissingPromptVariableError(PromptError):
    """Raised when required template variables are missing during rendering."""

    def __init__(self, prompt_id: str, revision: str, missing_vars: set[str]):
        super().__init__(
            f"Missing required template variables for prompt '{prompt_id}' (rev '{revision}'): {sorted(list(missing_vars))}"
        )
        self.prompt_id = prompt_id
        self.revision = revision
        self.missing_vars = missing_vars


class UnexpectedPromptVariableError(PromptError):
    """Raised when undeclared template variables are supplied during rendering."""

    def __init__(self, prompt_id: str, revision: str, unexpected_vars: set[str]):
        super().__init__(
            f"Unexpected template variables supplied for prompt '{prompt_id}' (rev '{revision}'): {sorted(list(unexpected_vars))}"
        )
        self.prompt_id = prompt_id
        self.revision = revision
        self.unexpected_vars = unexpected_vars


class OversizedVariableError(PromptError):
    """Raised when a variable payload exceeds the configured character length threshold."""

    def __init__(self, variable_name: str, actual_length: int, max_length: int):
        super().__init__(
            f"Variable '{variable_name}' length ({actual_length}) exceeds max permitted length ({max_length})."
        )
        self.variable_name = variable_name
        self.actual_length = actual_length
        self.max_length = max_length


class TenantOverridePolicyViolationError(PromptError):
    """Raised when a tenant override request violates system security policy."""

    def __init__(self, tenant_id: str, prompt_id: str, reason: str):
        super().__init__(
            f"Tenant override policy violation for tenant '{tenant_id}', prompt '{prompt_id}': {reason}"
        )
        self.tenant_id = tenant_id
        self.prompt_id = prompt_id
        self.reason = reason


# --- Data Models ---


class PromptVariable(BaseModel):
    """Declaration of a prompt template variable."""

    model_config = ConfigDict(frozen=True)

    name: str
    required: bool = True
    description: str = ""
    default_value: str | None = None
    max_length: int = 16384


class PromptRevision(BaseModel):
    """Immutable prompt revision definition."""

    model_config = ConfigDict(frozen=True)

    prompt_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    revision: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    task_type: PromptTaskType
    owner: str = "travelbrain-team"
    description: str = ""
    template: str
    required_variables: list[PromptVariable] = Field(default_factory=list)
    optional_variables: list[PromptVariable] = Field(default_factory=list)
    output_schema_version: str = "v1"
    token_budget: int = 4096
    risk_class: PromptRiskClass = PromptRiskClass.LOW
    status: str = "ACTIVE"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def all_variable_names(self) -> set[str]:
        req = {v.name for v in self.required_variables}
        opt = {v.name for v in self.optional_variables}
        return req | opt


class PromptActivePointer(BaseModel):
    """Durable active revision pointer representation stored in database."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4)
    tenant_id: str | None = None
    environment: str = "production"
    prompt_id: str
    active_revision: str
    previous_revision: str | None = None
    scope: ActivationScope = ActivationScope.GLOBAL
    is_override: bool = False
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_by: str = "system"
    reason: str | None = None


class PromptActivationAudit(BaseModel):
    """Audit log record for prompt activation, rollback, or tenant override operations."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4)
    tenant_id: str | None = None
    environment: str = "production"
    prompt_id: str
    action: ActivationAction
    from_revision: str | None = None
    to_revision: str
    scope: ActivationScope
    performed_by: str
    performed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str | None = None
    metadata_json: dict[str, Any] | None = None


class RenderedPrompt(BaseModel):
    """Result of validating and rendering a prompt revision with context variables."""

    model_config = ConfigDict(frozen=True)

    prompt_id: str
    revision: str
    rendered_text: str
    used_variables: dict[str, Any]
    token_estimate: int
    render_timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
