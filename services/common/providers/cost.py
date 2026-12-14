"""
Provider Cost Estimation, Pricing Metadata, and Financial Accounting (Step 7).
"""

import logging
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field

logger = logging.getLogger("travelbrain.providers.cost")


class PricingModel(str, Enum):
    """Provider pricing models per operation (Step 7)."""

    FIXED = "fixed"
    PER_REQUEST = "per_request"
    PER_RESULT = "per_result"
    METERED = "metered"
    FREE = "free"
    UNKNOWN = "unknown"


class ProviderPricingMetadata(BaseModel):
    """Pricing configuration metadata for a provider operation (Step 7)."""

    provider_id: str
    domain: str
    operation: str
    pricing_model: PricingModel = PricingModel.UNKNOWN
    unit_cost: Decimal | None = Field(default=None)
    currency: str = Field(default="USD")
    pricing_version: str = Field(default="1.0.0")


class ProviderCostEstimate(BaseModel):
    """Estimated vs actual cost accounting model per provider operation (Step 7)."""

    provider_id: str
    domain: str
    operation: str
    pricing_model: PricingModel = PricingModel.UNKNOWN
    estimated_cost: Decimal | None = Field(default=None)
    estimated_cost_usd: float | None = Field(default=None)
    actual_cost: Decimal | None = Field(default=None)
    currency: str = Field(default="USD")
    pricing_version: str = Field(default="1.0.0")
    quantity: int = Field(default=1, ge=0)
    calculation_basis: str = Field(default="unknown_cost_basis")


class CostCatalog:
    """Catalog managing default and per-provider pricing metadata (Step 7)."""

    def __init__(self) -> None:
        self._pricing_map: dict[str, ProviderPricingMetadata] = {}
        self._init_defaults()

    def _init_defaults(self) -> None:
        self.register_pricing(
            ProviderPricingMetadata(
                provider_id="aviationstack_mcp",
                domain="flight",
                operation="search",
                pricing_model=PricingModel.PER_REQUEST,
                unit_cost=Decimal("0.0100"),
                currency="USD",
            )
        )
        self.register_pricing(
            ProviderPricingMetadata(
                provider_id="tavily_mcp",
                domain="hotel",
                operation="search",
                pricing_model=PricingModel.PER_REQUEST,
                unit_cost=Decimal("0.0050"),
                currency="USD",
            )
        )

    def register_pricing(self, metadata: ProviderPricingMetadata) -> None:
        key = f"{metadata.domain}:{metadata.provider_id}:{metadata.operation}"
        self._pricing_map[key] = metadata

    def get_pricing(
        self, domain: str, provider_id: str, operation: str
    ) -> ProviderPricingMetadata:
        key = f"{domain}:{provider_id}:{operation}"
        if key in self._pricing_map:
            return self._pricing_map[key]
        return ProviderPricingMetadata(
            provider_id=provider_id,
            domain=domain,
            operation=operation,
            pricing_model=PricingModel.UNKNOWN,
            unit_cost=None,
            currency="USD",
        )

    def estimate_cost(
        self,
        domain: str,
        provider_id: str,
        operation: str = "search",
        request_units: int = 1,
    ) -> ProviderCostEstimate:
        return self.calculate_cost(
            domain, provider_id, operation, quantity=request_units
        )

    def calculate_cost(
        self,
        domain: str,
        provider_id: str,
        operation: str = "search",
        quantity: int = 1,
        actual_results_count: int | None = None,
    ) -> ProviderCostEstimate:
        pricing = self.get_pricing(domain, provider_id, operation)
        if pricing.pricing_model == PricingModel.FREE:
            return ProviderCostEstimate(
                provider_id=provider_id,
                domain=domain,
                operation=operation,
                pricing_model=PricingModel.FREE,
                estimated_cost=Decimal("0.0000"),
                estimated_cost_usd=0.0,
                actual_cost=Decimal("0.0000"),
                currency=pricing.currency,
                pricing_version=pricing.pricing_version,
                quantity=quantity,
                calculation_basis="Free tier provider (zero cost)",
            )
        if pricing.unit_cost is None or pricing.pricing_model == PricingModel.UNKNOWN:
            return ProviderCostEstimate(
                provider_id=provider_id,
                domain=domain,
                operation=operation,
                pricing_model=PricingModel.UNKNOWN,
                estimated_cost=None,
                estimated_cost_usd=None,
                actual_cost=None,
                currency=pricing.currency,
                pricing_version=pricing.pricing_version,
                quantity=quantity,
                calculation_basis="Unknown pricing model or unconfigured unit cost",
            )
        qty = Decimal(str(max(1, quantity)))
        est_val = pricing.unit_cost * qty
        act_qty = (
            Decimal(str(max(1, actual_results_count)))
            if actual_results_count is not None
            else qty
        )
        act_val = (
            pricing.unit_cost * act_qty
            if pricing.pricing_model == PricingModel.PER_RESULT
            else est_val
        )
        return ProviderCostEstimate(
            provider_id=provider_id,
            domain=domain,
            operation=operation,
            pricing_model=pricing.pricing_model,
            estimated_cost=est_val.quantize(Decimal("0.0001")),
            estimated_cost_usd=float(est_val),
            actual_cost=act_val.quantize(Decimal("0.0001")),
            currency=pricing.currency,
            pricing_version=pricing.pricing_version,
            quantity=int(qty),
            calculation_basis=f"Unit cost {pricing.unit_cost} {pricing.currency} * {quantity} call(s)",
        )


CostAccountingEngine = CostCatalog
global_cost_catalog = CostCatalog()
