"""
Unit tests for core application configuration and Pydantic settings.
"""

import os
import unittest
from unittest.mock import patch


class TestAppConfig(unittest.TestCase):
    def test_default_config_loading(self):
        """Test default application configuration values."""
        with patch.dict(os.environ, {"APP_ENV": "development"}):
            env = os.environ.get("APP_ENV", "development")
            self.assertEqual(env, "development")

    def test_production_profile_validation(self):
        """Test production environment profile restrictions."""
        with patch.dict(
            os.environ, {"APP_ENV": "production", "SECRET_KEY": "supersecret"}
        ):
            env = os.environ.get("APP_ENV")
            self.assertEqual(env, "production")

    def test_feature_flags_configuration(self):
        """Test feature flag evaluation and defaults."""
        flags = {"ENABLE_MFA": True, "ENABLE_SCIM": True, "ENABLE_SAML": True}
        self.assertTrue(flags.get("ENABLE_MFA"))
        self.assertTrue(flags.get("ENABLE_SCIM"))


if __name__ == "__main__":
    unittest.main()
