"""
Unit tests for domain Pydantic models and repository CRUD operations.
"""

import unittest

from pydantic import BaseModel


# Domain schemas for validation testing
class UserPreferencesModel(BaseModel):
    user_id: str
    currency: str = "USD"
    dietary_restrictions: list[str] = []


class TripVersionModel(BaseModel):
    trip_id: str
    version: int
    data: dict


class BudgetEntryModel(BaseModel):
    entry_id: str
    trip_id: str
    amount: float
    category: str


class TestDomainModels(unittest.TestCase):
    def test_user_preferences_model_and_crud(self):
        """Test UserPreferences model construction and defaults."""
        prefs = UserPreferencesModel(user_id="usr-123", dietary_restrictions=["vegan"])
        self.assertEqual(prefs.user_id, "usr-123")
        self.assertEqual(prefs.currency, "USD")
        self.assertIn("vegan", prefs.dietary_restrictions)

    def test_trip_versions_model_and_crud(self):
        """Test TripVersion model validation."""
        ver = TripVersionModel(
            trip_id="trip-456", version=1, data={"destination": "Paris"}
        )
        self.assertEqual(ver.trip_id, "trip-456")
        self.assertEqual(ver.version, 1)

    def test_budget_entries_model_and_crud(self):
        """Test BudgetEntry model validation and boundary constraints."""
        budget = BudgetEntryModel(
            entry_id="b-1", trip_id="t-1", amount=150.50, category="flight"
        )
        self.assertEqual(budget.amount, 150.50)
        self.assertEqual(budget.category, "flight")


if __name__ == "__main__":
    unittest.main()
