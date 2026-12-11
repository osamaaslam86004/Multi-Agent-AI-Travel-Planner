"""
Standardized Provider Platform Foundation Package (Step 1 - Step 4).
Exports registry, base adapter, contracts, policy, selection engine, and execution engine.
"""

from services.common.provider_models import (
    ActivitySearchRequest,
    AirportInfo,
    FlightOffer,
    FlightSearchRequest,
    HotelOffer,
    HotelSearchRequest,
    Money,
    WeatherForecast,
    WeatherSearchRequest,
)
from services.common.providers.base import BaseProviderAdapter
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    HealthProbeResult,
    HealthState,
    ProviderContext,
)
from services.common.providers.exceptions import (
    ProviderCapabilityUnsupportedError,
    ProviderCredentialError,
    ProviderError,
    ProviderExecutionError,
    ProviderNotFoundError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from services.common.providers.execution import (
    ErrorClassification,
    ProviderAttemptRecord,
    ProviderDeadlineConfig,
    ProviderExecutionEngine,
    ProviderExecutionReport,
    classify_error,
    global_execution_engine,
)
from services.common.providers.policy import (
    ProviderPolicyManager,
    SelectionStrategy,
    TenantProviderPolicy,
    global_policy_manager,
)
from services.common.providers.registry import (
    FakeProviderAdapter,
    ProviderRegistry,
    global_provider_registry,
)
from services.common.providers.selection import (
    ExcludedReasonCode,
    SelectionDiagnostics,
    SelectionEngine,
    SelectionResult,
    global_selection_engine,
)

__all__ = [
    # Base & Registry
    "BaseProviderAdapter",
    "FakeProviderAdapter",
    "ProviderRegistry",
    "global_provider_registry",
    # Contracts & Context
    "CapabilityMetadata",
    "CapabilityStatus",
    "CredentialStatus",
    "CredentialValidationResult",
    "HealthProbeResult",
    "HealthState",
    "ProviderContext",
    # Exceptions
    "ProviderError",
    "ProviderCredentialError",
    "ProviderNotFoundError",
    "ProviderRateLimitError",
    "ProviderCapabilityUnsupportedError",
    "ProviderTimeoutError",
    "ProviderExecutionError",
    # Policy & Selection (Step 3)
    "SelectionStrategy",
    "TenantProviderPolicy",
    "ProviderPolicyManager",
    "global_policy_manager",
    "ExcludedReasonCode",
    "SelectionDiagnostics",
    "SelectionResult",
    "SelectionEngine",
    "global_selection_engine",
    # Execution & Resilience (Step 4)
    "ErrorClassification",
    "classify_error",
    "ProviderDeadlineConfig",
    "ProviderAttemptRecord",
    "ProviderExecutionReport",
    "ProviderExecutionEngine",
    "global_execution_engine",
    # Domain Request Models
    "Money",
    "AirportInfo",
    "FlightOffer",
    "FlightSearchRequest",
    "HotelOffer",
    "HotelSearchRequest",
    "WeatherForecast",
    "WeatherSearchRequest",
    "ActivitySearchRequest",
]
