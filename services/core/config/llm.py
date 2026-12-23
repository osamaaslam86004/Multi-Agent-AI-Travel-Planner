"""
LLM Providers Domain Settings.
"""

from typing import Literal

from pydantic import Field, model_validator

from services.core.config.base import BaseDomainSettings


class LLMSettings(BaseDomainSettings):
    primary_provider: str = Field(default="groq", description="groq, gemini, or local")
    fallback_chain: list[str] = Field(default_factory=lambda: ["groq", "gemini", "local"])
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    local_runtime_backend: Literal["vllm", "ollama", "disabled"] = "vllm"
    local_llm_url: str = "http://inference-vllm-service.travelbrain.svc.cluster.local:8000/v1"
    local_llm_model: str = "Qwen/Qwen2.5-7B-Instruct-AWQ"
    local_llm_api_key: str = "EMPTY"
    local_llm_max_context_tokens: int = 16384
    local_llm_structured_mode: Literal["guided_json", "json_schema", "json_object"] = "guided_json"
    enable_in_process_inference: bool = False
    timeout_seconds: float = 30.0
    max_retries: int = 3
    finops_daily_token_budget: int = 1000000
    task_model_preferences: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "classification": ["groq", "local", "gemini"],
            "extraction": ["groq", "local", "gemini"],
            "itinerary_synthesis": ["gemini", "groq", "local"],
            "structured_repair": ["groq", "gemini", "local"],
            "summarization": ["groq", "local", "gemini"],
        }
    )
    task_max_input_tokens: dict[str, int] = Field(default_factory=dict)
    task_max_output_tokens: dict[str, int] = Field(default_factory=dict)
    task_allow_local: dict[str, bool] = Field(default_factory=dict)
    workflow_cost_budget_usd: float = Field(default=2.0, ge=0)
    per_agent_cost_budget_usd: float = Field(default=1.0, ge=0)
    tenant_cost_budget_usd: float = Field(default=100.0, ge=0)
    user_cost_budget_usd: float = Field(default=20.0, ge=0)
    enabled_models: list[str] = Field(
        default_factory=lambda: ["groq", "gemini", "local_huggingface"]
    )
    enable_task_model_routing: bool = True
    enable_prompt_registry: bool = True
    enable_claim_validation: bool = True
    enable_preference_memory: bool = True
    enable_semantic_cache: bool = False

    @classmethod
    def load(cls) -> "LLMSettings":
        aliases = {
            "primary_provider": "LLM_PRIMARY_PROVIDER",
            "groq_api_key": "GROQ_API_KEY",
            "groq_model": "GROQ_MODEL",
            "gemini_api_key": "GEMINI_API_KEY",
            "gemini_model": "GEMINI_MODEL",
            "local_llm_model": "LOCAL_LLM_MODEL",
            "local_llm_url": "LOCAL_LLM_URL",
            "local_runtime_backend": "LOCAL_RUNTIME_BACKEND",
            "local_llm_api_key": "LOCAL_LLM_API_KEY",
            "local_llm_max_context_tokens": "LOCAL_LLM_MAX_CONTEXT_TOKENS",
            "local_llm_structured_mode": "LOCAL_LLM_STRUCTURED_MODE",
            "enable_in_process_inference": "ENABLE_IN_PROCESS_INFERENCE",
            "task_model_preferences": "LLM_TASK_MODEL_PREFERENCES",
            "task_max_input_tokens": "LLM_TASK_MAX_INPUT_TOKENS",
            "task_max_output_tokens": "LLM_TASK_MAX_OUTPUT_TOKENS",
            "task_allow_local": "LLM_TASK_ALLOW_LOCAL",
            "enabled_models": "LLM_ENABLED_MODELS",
            "enable_task_model_routing": "LLM_ENABLE_TASK_MODEL_ROUTING",
            "enable_prompt_registry": "LLM_ENABLE_PROMPT_REGISTRY",
            "enable_claim_validation": "LLM_ENABLE_CLAIM_VALIDATION",
            "enable_preference_memory": "LLM_ENABLE_PREFERENCE_MEMORY",
            "enable_semantic_cache": "LLM_ENABLE_SEMANTIC_CACHE",
        }
        return cls.load_from_env(prefix="LLM", aliases=aliases)

    @model_validator(mode="after")
    def prohibit_production_in_process_inference(self) -> "LLMSettings":
        import os

        environment = os.getenv("APP_ENV", os.getenv("ENVIRONMENT", "development")).lower()
        if self.enable_semantic_cache:
            raise ValueError(
                "Semantic cache is unavailable until tenant-safe cache behavior is implemented"
            )
        if self.enable_in_process_inference and environment in {
            "staging",
            "production",
        }:
            raise ValueError("In-process inference is prohibited in staging and production")
        return self
