"""
Cache Key Standardization, TTL Classification, PII Redaction, and Invalidation Engine (Step 8).
"""

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from services.common.pii_redactor import redact_pii

logger = logging.getLogger("travelbrain.providers.cache")


class DomainTTL:
    """Standardized TTL policy durations in seconds by domain and data class (Step 8)."""

    FLIGHT = 86400  # 24 hours
    HOTEL = 43200  # 12 hours
    WEATHER_SHORT = 21600  # 6 hours for short forecast
    WEATHER_LONG = 86400  # 24 hours for long forecast / averages
    DESTINATION = 604800  # 7 days for evergreen destination content
    ACTIVITIES = 86400  # 24 hours for activity searches
    TRANSPORT = 43200  # 12 hours for transit/routes
    REQUIREMENTS = 21600  # 6 hours for visa/entry rules
    SAFETY = 21600  # 6 hours for safety advisories
    DEFAULT = 43200


class CacheKeyManager:
    """Standardized Cache Key Manager (Step 8).
    Builds tenant-isolated, PII-scrubbed, SHA-256 hashed cache keys.
    Prevents secret or raw PII exposure in Redis keys.
    """

    @staticmethod
    def get_default_ttl(domain: str, data_class: str = "default") -> int:
        """Returns standardized TTL duration in seconds for domain and data class (Step 8)."""
        dom = domain.lower().strip()
        cls = data_class.lower().strip()

        if dom == "flight":
            return DomainTTL.FLIGHT
        if dom == "hotel":
            return DomainTTL.HOTEL
        if dom == "weather":
            return DomainTTL.WEATHER_LONG if cls == "long" else DomainTTL.WEATHER_SHORT
        if dom == "destination":
            return DomainTTL.DESTINATION
        if dom == "activities":
            return DomainTTL.ACTIVITIES
        if dom == "transport":
            return DomainTTL.TRANSPORT
        if dom in ("requirements", "safety", "visa"):
            return DomainTTL.REQUIREMENTS
        return DomainTTL.DEFAULT

    @staticmethod
    def build_cache_key(
        tenant_id: str,
        domain: str,
        provider_id: str,
        request_params: dict[str, Any] | str,
        locale: str = "en_US",
        currency: str = "USD",
        date_range: str | None = None,
        schema_version: str = "1.0",
        invalidation_token: str | None = None,
    ) -> str:
        """Standardizes cache key dimensions and hashes normalized inputs (Step 8).
        Dimensions: tenant, domain, provider, normalized request fingerprint, locale, currency, date range.
        Never puts credentials or raw PII in keys.
        Format: `{domain}:cache:{tenant_id}:{provider_id}:{hash_hex}`
        """
        # 1. Normalize and redact PII from input params
        if isinstance(request_params, dict):
            clean_params = {}
            for k, v in sorted(request_params.items()):
                if isinstance(v, str):
                    clean_params[k] = redact_pii(v).strip().lower()
                else:
                    clean_params[k] = v
            params_str = json.dumps(clean_params, sort_keys=True)
        else:
            params_str = redact_pii(str(request_params)).strip().lower()

        dt_str = (date_range or "").strip().lower()
        inv_str = (invalidation_token or "").strip()

        # 2. Construct raw fingerprint
        raw_fingerprint = (
            f"tenant:{tenant_id.strip()}|dom:{domain.strip()}|prov:{provider_id.strip()}|"
            f"params:{params_str}|loc:{locale.strip()}|curr:{currency.strip()}|"
            f"dt:{dt_str}|ver:{schema_version.strip()}|inv:{inv_str}"
        )

        # 3. Compute SHA-256 hash (16 chars hex)
        hash_hex = hashlib.sha256(raw_fingerprint.encode("utf-8")).hexdigest()[:16]

        # 4. Return namespaced cache key
        return f"{domain.strip().lower()}:cache:{tenant_id.strip()}:{provider_id.strip()}:{hash_hex}"

    @staticmethod
    def is_stale(expires_at_iso: str | None) -> bool:
        """Evaluates whether an ISO 8601 expiration timestamp is stale (Step 8)."""
        if not expires_at_iso:
            return False
        try:
            exp_dt = datetime.fromisoformat(expires_at_iso)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            return datetime.now(UTC) > exp_dt
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Failed parsing expires_at timestamp '%s': %s", expires_at_iso, exc
            )
            return False


class CacheInvalidator:
    """Manages cache generation tokens and invalidation triggers (Step 8).
    Supports invalidation on provider disable, credentials rotation, schema version change, and policy change.
    """

    def __init__(self) -> None:
        self._invalidation_tokens: dict[str, str] = {}

    def get_invalidation_token(
        self, tenant_id: str, domain: str, provider_id: str
    ) -> str:
        key = f"{tenant_id}:{domain}:{provider_id}"
        if key not in self._invalidation_tokens:
            self._invalidation_tokens[key] = "v1"
        return self._invalidation_tokens[key]

    def bump_invalidation_token(
        self, tenant_id: str, domain: str, provider_id: str, reason: str = "manual"
    ) -> str:
        key = f"{tenant_id}:{domain}:{provider_id}"
        new_token = f"gen_{int(datetime.now(UTC).timestamp())}"
        self._invalidation_tokens[key] = new_token
        logger.info(
            "Bumped cache invalidation token for '%s' to '%s' (reason: %s)",
            key,
            new_token,
            reason,
        )
        return new_token

    def invalidate_on_credentials_rotation(self, provider_id: str) -> None:
        """Bumps invalidation tokens across all domains for provider_id (Step 8)."""
        new_token = f"gen_{int(datetime.now(UTC).timestamp())}"
        for key in list(self._invalidation_tokens.keys()):
            if provider_id in key:
                self._invalidation_tokens[key] = new_token
        logger.info(
            "Invalidated cache generation tokens for provider '%s' due to credential rotation",
            provider_id,
        )

    def invalidate_on_policy_change(self, tenant_id: str) -> None:
        """Bumps invalidation tokens for all providers under tenant_id (Step 8)."""
        new_token = f"gen_{int(datetime.now(UTC).timestamp())}"
        for key in list(self._invalidation_tokens.keys()):
            if key.startswith(f"{tenant_id}:"):
                self._invalidation_tokens[key] = new_token
        logger.info(
            "Invalidated cache generation tokens for tenant '%s' due to policy change",
            tenant_id,
        )


global_cache_key_manager = CacheKeyManager()
global_cache_invalidator = CacheInvalidator()
