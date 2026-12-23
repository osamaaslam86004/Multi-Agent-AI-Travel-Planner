"""Conservative token and inference-cost estimates for preflight budgeting."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CostEstimate:
    input_tokens: int
    reserved_output_tokens: int
    estimated_usd: float


def estimate_request_cost(text: str, provider: str, output_tokens: int) -> CostEstimate:
    input_tokens = max(1, (len(text) + 3) // 4)
    price = {"groq": (0.59, 0.79), "gemini": (0.15, 0.60), "local_huggingface": (0.0, 0.0)}.get(
        provider
    )
    if price is None:
        raise ValueError(f"Unknown model provider: {provider}")
    cost = input_tokens * price[0] / 1_000_000 + output_tokens * price[1] / 1_000_000
    return CostEstimate(input_tokens, output_tokens, cost)
