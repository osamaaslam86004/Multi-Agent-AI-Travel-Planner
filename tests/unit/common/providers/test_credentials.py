"""
Unit tests for Credential Validation and Secret Redaction (Section 13.3 - test_credentials.py).
"""

import unittest

from services.common.providers.contracts import CredentialStatus
from services.common.providers.credentials import CredentialValidator


class TestCredentialValidation(unittest.TestCase):
    def test_secret_redaction(self):
        raw_key = "secret_api_key_xyz_12345"
        redacted = CredentialValidator.redact_secret(raw_key)
        self.assertNotIn("12345", redacted)
        self.assertTrue(redacted.startswith("***"))

    def test_missing_credential(self):
        res = CredentialValidator.validate_env_var(
            "NON_EXISTENT_API_KEY", provider_id="test_p"
        )
        self.assertFalse(res.is_valid)
        self.assertEqual(res.status, CredentialStatus.NOT_CONFIGURED)
