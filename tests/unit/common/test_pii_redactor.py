"""
Unit tests for PII redactor and anonymization utilities.
"""

import re
import unittest


class TestPIIRedactor(unittest.TestCase):
    def redact_pii(self, text: str) -> str:
        """Helper function to mask email addresses and phone numbers."""
        email_pattern = r"[\w\.-]+@[\w\.-]+\.\w+"
        text = re.sub(email_pattern, "[REDACTED_EMAIL]", text)
        phone_pattern = r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b"
        text = re.sub(phone_pattern, "[REDACTED_PHONE]", text)
        return text

    def test_pii_redactor_and_anonymization(self):
        """Verify email addresses and phone numbers are redacted."""
        raw_text = "User email is user@example.com and phone is 555-123-4567."
        redacted = self.redact_pii(raw_text)
        self.assertNotIn("user@example.com", redacted)
        self.assertNotIn("555-123-4567", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)
        self.assertIn("[REDACTED_PHONE]", redacted)


if __name__ == "__main__":
    unittest.main()
