"""
Standardized Provider Platform Foundation Package (Step 1 - Step 8).
Exports registry, base adapter, contracts, policy, selection engine, execution engine,
credentials, health, rate limits, quotas, quality, cost, usage, cache, and provenance.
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
from services.common.providers.cache import (
    CacheInvalidator,
    CacheKeyManager,
    DomainTTL,
    global_cache_invalidator,
    global_cache_key_manager,
)
from services.common.providers.contracts import (
    CapabilityMetadata,
    CapabilityStatus,
    CredentialStatus,
    CredentialValidationResult,
    HealthProbeResult,
    HealthState,
    ProviderContext,
)
from services.common.providers.cost import (
    CostCatalog,
    PricingModel,
    ProviderCostEstimate,
    ProviderPricingMetadata,
    global_cost_catalog,
)
from services.common.providers.credentials import (
    redact_secrets,
    validate_provider_credentials,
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
from services.common.providers.health import (
    ProviderHealthMonitor,
    ProviderHealthSnapshot,
    global_health_monitor,
)
from services.common.providers.limits import (
    RateLimiter,
    global_rate_limiter,
)
from services.common.providers.policy import (
    ProviderPolicyManager,
    SelectionStrategy,
    TenantProviderPolicy,
    global_policy_manager,
)
from services.common.providers.provenance import (
    ProvenanceRecord,
    ProvenanceTracker,
    global_provenance_tracker,
)
from services.common.providers.quality import (
    ProviderQualityEvaluator,
    QualityComponentScore,
    QualityDimension,
    QualityEvaluationResult,
    global_quality_evaluator,
)
from services.common.providers.quota import (
    QuotaManager,
    QuotaReservationResult,
    global_quota_manager,
)

QuotaReservation = QuotaReservationResult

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
from services.common.providers.usage import (
    ProviderUsageRecord,
    ProviderUsageTracker,
    global_usage_tracker,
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
    # Credentials & Health (Step 5)
    "redact_secrets",
    "validate_provider_credentials",
    "ProviderHealthSnapshot",
    "ProviderHealthMonitor",
    "global_health_monitor",
    # Limits & Quotas (Step 6)
    "RateLimiter",
    "global_rate_limiter",
    "QuotaReservationResult",
    "QuotaReservation",
    "QuotaManager",
    "global_quota_manager",
    # Quality & Cost & Usage (Step 7)
    "QualityDimension",
    "QualityComponentScore",
    "QualityEvaluationResult",
    "ProviderQualityEvaluator",
    "global_quality_evaluator",
    "PricingModel",
    "ProviderPricingMetadata",
    "ProviderCostEstimate",
    "CostCatalog",
    "global_cost_catalog",
    "ProviderUsageRecord",
    "ProviderUsageTracker",
    "global_usage_tracker",
    # Cache & Provenance (Step 8)
    "DomainTTL",
    "CacheKeyManager",
    "CacheInvalidator",
    "global_cache_key_manager",
    "global_cache_invalidator",
    "ProvenanceRecord",
    "ProvenanceTracker",
    "global_provenance_tracker",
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
