"""
Root pytest configuration and isolated test fixtures for TravelBrain AI.
"""
import pytest
import os

@pytest.fixture(scope="session")
def is_test_environment():
    os.environ["APP_ENVIRONMENT"] = "testing"
    return True
