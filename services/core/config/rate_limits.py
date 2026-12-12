"""
Rate Limiting and Provider Tenant Quota Domain Settings (Step 29 - P5-B10).
"""

from pydantic import Field

from services.core.config.base import BaseDomainSettings


class RateLimitSettings(BaseDomainSettings):
    global_rate_limit_per_minute: int = Field(default=120, ge=1)
    auth_rate_limit_per_minute: int = Field(default=30, ge=1)
    sse_max_connections_per_user: int = Field(default=5, ge=1)
    provider_default_rpm: int = Field(default=60, ge=1)
    provider_tenant_quota_daily: int = Field(default=1000, ge=1)
    rate_limit_redis_prefix: str = "tb:ratelimit:"
    max_concurrent_provider_requests: int = Field(default=20, ge=1, le=200)

    @classmethod
    def load(cls) -> "RateLimitSettings":
        aliases = {
            "global_rate_limit_per_minute": "GLOBAL_RATE_LIMIT",
            "auth_rate_limit_per_minute": "AUTH_RATE_LIMIT",
            "provider_default_rpm": "PROVIDER_DEFAULT_RPM",
            "provider_tenant_quota_daily": "PROVIDER_TENANT_QUOTA_DAILY",
            "max_concurrent_provider_requests": "MAX_CONCURRENT_PROVIDER_REQUESTS",
        }
        return cls.load_from_env(prefix="RATELIMIT", aliases=aliases)
