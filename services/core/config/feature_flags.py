"""Feature Flags Domain Settings (P5-B11)."""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class FeatureFlagSettings(BaseDomainSettings):
    enable_llm_failover: bool = True
    enable_pii_redaction: bool = True
    enable_circuit_breaker: bool = True
    enable_stream_caching: bool = True
    enable_mcp_integrations: bool = True
    enable_experimental_agents: bool = False
    enable_semantic_cache: bool = False
    semantic_cache_shadow_mode: bool = True
    semantic_cache_similarity_threshold: float = 0.95
    semantic_cache_vector_provider: str = "pgvector"
    semantic_cache_embedding_model: str = "text-embedding-3-small"
    disabled_providers: list[str] = Field(default_factory=list)
    disabled_agents: list[str] = Field(default_factory=list)

    @classmethod
    def load(cls) -> "FeatureFlagSettings":
        aliases = {
            "enable_llm_failover": "ENABLE_LLM_FAILOVER",
            "enable_pii_redaction": "ENABLE_PII_REDACTION",
            "enable_circuit_breaker": "ENABLE_CIRCUIT_BREAKER",
            "enable_stream_caching": "ENABLE_STREAM_CACHING",
            "enable_mcp_integrations": "ENABLE_MCP_INTEGRATIONS",
            "enable_experimental_agents": "ENABLE_EXPERIMENTAL_AGENTS",
            "enable_semantic_cache": "ENABLE_SEMANTIC_CACHE",
            "semantic_cache_shadow_mode": "SEMANTIC_CACHE_SHADOW_MODE",
            "semantic_cache_similarity_threshold": ("SEMANTIC_CACHE_SIMILARITY_THRESHOLD"),
            "semantic_cache_vector_provider": "SEMANTIC_CACHE_VECTOR_PROVIDER",
            "semantic_cache_embedding_model": "SEMANTIC_CACHE_EMBEDDING_MODEL",
        }
        return cls.load_from_env(prefix="FF", aliases=aliases)
