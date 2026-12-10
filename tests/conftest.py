"""
Root pytest configuration and isolated test fixtures for TravelBrain AI.
"""

import os

import pytest


@pytest.fixture(scope="session")
def is_test_environment():
    os.environ["APP_ENVIRONMENT"] = "testing"
    return True
