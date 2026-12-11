"""
Rate Limiting and Provider Tenant Quota Domain Settings (P5-B10).
"""

from services.core.config.base import BaseDomainSettings


class RateLimitSettings(BaseDomainSettings):
    global_rate_limit_per_minute: int = 120
    auth_rate_limit_per_minute: int = 30
    sse_max_connections_per_user: int = 5
    provider_default_rpm: int = 60
    provider_tenant_quota_daily: int = 1000
    rate_limit_redis_prefix: str = "tb:ratelimit:"

    @classmethod
    def load(cls) -> "RateLimitSettings":
        aliases = {
            "global_rate_limit_per_minute": "GLOBAL_RATE_LIMIT",
            "auth_rate_limit_per_minute": "AUTH_RATE_LIMIT",
            "provider_default_rpm": "PROVIDER_DEFAULT_RPM",
            "provider_tenant_quota_daily": "PROVIDER_TENANT_QUOTA_DAILY",
        }
        return cls.load_from_env(prefix="RATELIMIT", aliases=aliases)
