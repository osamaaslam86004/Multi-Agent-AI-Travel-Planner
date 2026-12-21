"""
Provider Credential Validation and Secret Redaction Utilities (Step 5).
"""

import logging
import os
import re
from typing import Any

from services.common.providers.contracts import (
    CredentialStatus,
    CredentialValidationResult,
)

logger = logging.getLogger("travelbrain.providers.credentials")
SECRET_PATTERNS = [
    re.compile(r"(gsk_[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]+"),
    re.compile(r"(AIza[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]+"),
    re.compile(r"(tvly-[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]+"),
    re.compile(r"(sk-[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]+"),
    re.compile(r"(sk_[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]+"),
    re.compile(r"(api_key=)[^& \n\t\r'\"]+", re.IGNORECASE),
    re.compile(r"(apikey=)[^& \n\t\r'\"]+", re.IGNORECASE),
    re.compile(r"(bearer\s+)[a-zA-Z0-9._-]+", re.IGNORECASE),
    re.compile(r"secret[a-zA-Z0-9_-]*", re.IGNORECASE),
]


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    redacted = str(text)
    for pattern in SECRET_PATTERNS:

        def _replace_match(match: re.Match[str]) -> str:
            val = match.group(0)
            if val.lower().startswith("secret"):
                return "***REDACTED***"
            prefix = match.group(1) if match.groups() else ""
            if prefix.lower().startswith("api_key=") or prefix.lower().startswith(
                "apikey="
            ):
                return f"{prefix}***REDACTED***"
            if prefix.lower().startswith("bearer"):
                return "bearer ***REDACTED***"
            return f"{prefix}***REDACTED***"

        redacted = pattern.sub(_replace_match, redacted)
    return redacted


class CredentialValidator:
    """Credential Validator class for checking API key configurations and secret redaction."""

    @staticmethod
    def redact_secret(secret: str) -> str:
        return redact_secrets(secret)

    @staticmethod
    def validate_env_var(
        var_name: str, provider_id: str = "unknown"
    ) -> CredentialValidationResult:
        val = os.getenv(var_name)
        if not val:
            return CredentialValidationResult(
                status=CredentialStatus.NOT_CONFIGURED,
                provider_id=provider_id,
                is_valid=False,
                message=f"Missing env var {var_name}",
            )
        return CredentialValidationResult(
            status=CredentialStatus.VALID,
            provider_id=provider_id,
            is_valid=True,
            message=f"Env var {var_name} set",
        )


async def validate_provider_credentials(adapter: Any) -> CredentialValidationResult:
    pid = getattr(adapter, "provider_id", "unknown")
    try:
        res = await adapter.validate_credentials()
        if isinstance(res, CredentialValidationResult):
            res.message = redact_secrets(res.message)
            return res
        is_val = bool(res)
        st = CredentialStatus.VALID if is_val else CredentialStatus.INVALID
        msg = "Credentials valid" if is_val else "Credentials missing or invalid"
        return CredentialValidationResult(
            status=st,
            provider_id=pid,
            is_valid=is_val,
            message=msg,
        )
    except Exception as exc:  # noqa: BLE001
        safe_msg = redact_secrets(str(exc))
        logger.warning(f"Credential validation failed for provider '{pid}': {safe_msg}")
        return CredentialValidationResult(
            status=CredentialStatus.INVALID,
            provider_id=pid,
            is_valid=False,
            message=f"Validation exception: {safe_msg}",
        )
