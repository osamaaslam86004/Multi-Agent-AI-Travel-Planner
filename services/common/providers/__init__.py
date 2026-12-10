"""
Standardized Provider Contract and Registry for Multi-Agent Microservices.
"""

from services.common.providers.registry import (
    BaseProviderAdapter,
    ProviderRegistry,
    global_provider_registry,
)

__all__ = [
    "BaseProviderAdapter",
    "ProviderRegistry",
    "global_provider_registry",
]
