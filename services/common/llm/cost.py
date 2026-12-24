"""Conservative token and inference-cost estimates for preflight budgeting."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CostEstimate:
    input_tokens: int
    reserved_output_tokens: int
    estimated_usd: float


_PROVIDER_PRICES = {
    "groq": (0.59, 0.79),
    "gemini": (0.15, 0.60),
    "local_huggingface": (0.0, 0.0),
}


def estimate_request_cost(text: str, provider: str, output_tokens: int) -> CostEstimate:
    """Estimate a single request using the configured provider's published price profile."""
    input_tokens = max(1, (len(text) + 3) // 4)
    price = _PROVIDER_PRICES.get(provider)
    if price is None:
        raise ValueError(f"Unknown model provider: {provider}")
    if output_tokens < 1:
        raise ValueError("output_tokens must be positive")
    cost = input_tokens * price[0] / 1_000_000 + output_tokens * price[1] / 1_000_000
    return CostEstimate(input_tokens, output_tokens, cost)


def estimate_max_request_cost(text: str, providers: list[str], output_tokens: int) -> CostEstimate:
    """Reserve against the most expensive enabled provider, not an assumed primary."""
    candidates = [
        estimate_request_cost(text, provider, output_tokens)
        for provider in providers
        if provider in _PROVIDER_PRICES
    ]
    if not candidates:
        raise ValueError("No enabled provider has a known cost profile")
    return max(candidates, key=lambda estimate: estimate.estimated_usd)
