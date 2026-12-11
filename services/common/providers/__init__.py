"""
Standardized Domain Provider Package (Step 1 & Step 2).
"""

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
from services.common.providers.registry import (
    FakeProviderAdapter,
    ProviderRegistry,
    global_provider_registry,
)

__all__ = [
    "BaseProviderAdapter",
    "CapabilityMetadata",
    "CapabilityStatus",
    "CredentialStatus",
    "CredentialValidationResult",
    "FakeProviderAdapter",
    "HealthProbeResult",
    "HealthState",
    "ProviderCapabilityUnsupportedError",
    "ProviderContext",
    "ProviderCredentialError",
    "ProviderError",
    "ProviderExecutionError",
    "ProviderNotFoundError",
    "ProviderRateLimitError",
    "ProviderRegistry",
    "ProviderTimeoutError",
    "global_provider_registry",
]
