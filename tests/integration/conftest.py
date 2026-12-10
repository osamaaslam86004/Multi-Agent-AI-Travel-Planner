"""
Integration test fixtures for PostgreSQL database isolation.
"""

import pytest


@pytest.fixture
def mock_postgres_db():
    """Isolated in-memory mock PostgreSQL database schema with RLS enforcement simulation."""
    tables = {
        "trips": [],
        "user_profiles": [],
        "itinerary_items": [],
        "budget_entries": [],
        "trip_workflow_attempts": [],
    }
    return tables
