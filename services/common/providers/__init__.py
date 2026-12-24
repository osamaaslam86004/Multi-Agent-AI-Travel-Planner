"""
Standardized Provider Platform Foundation Package (Step 1 - Step 8).
Exports registry, base adapter, contracts, policy, selection engine, execution engine,
credentials, health, rate limits, quotas, quality, cost, usage, reporting, cache, and provenance.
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
from services.common.providers.reporting import (
    ConsolidatedSpendReport,
    DimensionSpendSummary,
    SpendBreakdownItem,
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
    "ActivitySearchRequest",
    "AirportInfo",
    "BaseProviderAdapter",
    "CacheInvalidator",
    "CacheKeyManager",
    "CapabilityMetadata",
    "CapabilityStatus",
    "ConsolidatedSpendReport",
    "CostCatalog",
    "CredentialStatus",
    "CredentialValidationResult",
    "DimensionSpendSummary",
    "DomainTTL",
    "ErrorClassification",
    "ExcludedReasonCode",
    "FakeProviderAdapter",
    "FlightOffer",
    "FlightSearchRequest",
    "HealthProbeResult",
    "HealthState",
    "HotelOffer",
    "HotelSearchRequest",
    "Money",
    "PricingModel",
    "ProvenanceRecord",
    "ProvenanceTracker",
    "ProviderAttemptRecord",
    "ProviderCapabilityUnsupportedError",
    "ProviderContext",
    "ProviderCostEstimate",
    "ProviderCredentialError",
    "ProviderDeadlineConfig",
    "ProviderError",
    "ProviderExecutionEngine",
    "ProviderExecutionError",
    "ProviderExecutionReport",
    "ProviderHealthMonitor",
    "ProviderHealthSnapshot",
    "ProviderNotFoundError",
    "ProviderPolicyManager",
    "ProviderPricingMetadata",
    "ProviderQualityEvaluator",
    "ProviderRateLimitError",
    "ProviderRegistry",
    "ProviderTimeoutError",
    "ProviderUsageRecord",
    "ProviderUsageTracker",
    "QualityComponentScore",
    "QualityDimension",
    "QualityEvaluationResult",
    "QuotaManager",
    "QuotaReservation",
    "QuotaReservationResult",
    "RateLimiter",
    "SelectionDiagnostics",
    "SelectionEngine",
    "SelectionResult",
    "SelectionStrategy",
    "SpendBreakdownItem",
    "TenantProviderPolicy",
    "WeatherForecast",
    "WeatherSearchRequest",
    "classify_error",
    "global_cache_invalidator",
    "global_cache_key_manager",
    "global_cost_catalog",
    "global_execution_engine",
    "global_health_monitor",
    "global_policy_manager",
    "global_provenance_tracker",
    "global_provider_registry",
    "global_quality_evaluator",
    "global_quota_manager",
    "global_rate_limiter",
    "global_selection_engine",
    "global_usage_tracker",
    "redact_secrets",
    "validate_provider_credentials",
]
