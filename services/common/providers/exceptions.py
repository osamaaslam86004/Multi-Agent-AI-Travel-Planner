"""
Standardized Exception Hierarchy for Domain Provider Adapters (Step 2).
"""

from typing import Any


class ProviderError(Exception):
    """Base exception for all domain provider adapters."""

    def __init__(
        self,
        message: str,
        provider_id: str | None = None,
        domain: str | None = None,
        error_code: str = "PROVIDER_ERROR",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.provider_id = provider_id or "unknown"
        self.domain = domain or "unknown"
        self.error_code = error_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "provider_id": self.provider_id,
            "domain": self.domain,
            "details": self.details,
        }


class ProviderCredentialError(ProviderError):
    """Raised when provider API keys or credentials are missing, invalid, or expired."""

    def __init__(
        self,
        message: str = "Provider credentials missing or invalid",
        provider_id: str | None = None,
        domain: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="PROVIDER_CREDENTIAL_ERROR",
            details=details,
        )


class ProviderNotFoundError(ProviderError):
    """Raised when a requested provider or adapter is not registered."""

    def __init__(
        self,
        message: str = "Requested provider adapter not found",
        provider_id: str | None = None,
        domain: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="PROVIDER_NOT_FOUND",
            details=details,
        )


class ProviderRateLimitError(ProviderError):
    """Raised when rate limits or quota for a provider/tenant are exceeded."""

    def __init__(
        self,
        message: str = "Provider rate limit or quota exceeded",
        provider_id: str | None = None,
        domain: str | None = None,
        retry_after: float = 60.0,
        details: dict[str, Any] | None = None,
    ):
        det = details or {}
        det["retry_after"] = retry_after
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="PROVIDER_RATE_LIMIT",
            details=det,
        )
        self.retry_after = retry_after


class ProviderCapabilityUnsupportedError(ProviderError):
    """Raised when attempting an operation not supported or disabled for a provider."""

    def __init__(
        self,
        message: str = "Operation or capability unsupported by provider",
        provider_id: str | None = None,
        domain: str | None = None,
        capability: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        det = details or {}
        if capability:
            det["capability"] = capability
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="CAPABILITY_UNSUPPORTED",
            details=det,
        )
        self.capability = capability


class ProviderTimeoutError(ProviderError):
    """Raised when an upstream provider call exceeds configured timeout deadlines."""

    def __init__(
        self,
        message: str = "Provider call timed out",
        provider_id: str | None = None,
        domain: str | None = None,
        timeout_seconds: float | None = None,
        details: dict[str, Any] | None = None,
    ):
        det = details or {}
        if timeout_seconds is not None:
            det["timeout_seconds"] = timeout_seconds
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="PROVIDER_TIMEOUT",
            details=det,
        )
        self.timeout_seconds = timeout_seconds


class ProviderExecutionError(ProviderError):
    """Raised when runtime errors occur during provider execution."""

    def __init__(
        self,
        message: str = "Provider execution failed",
        provider_id: str | None = None,
        domain: str | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            message=message,
            provider_id=provider_id,
            domain=domain,
            error_code="PROVIDER_EXECUTION_FAILED",
            details=details,
        )
