"""
Unit tests for Pydantic v2 Transport Schemas, validation rules, field constraints,
and default values (Phase 4 REST API schemas).
"""

import unittest
from datetime import date

from pydantic import BaseModel, Field, ValidationError


class TripCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    user_query: str = Field(default="", max_length=2000)
    destination: str | None = Field(default=None, max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    currency: str = Field(default="USD", max_length=10)


class ItineraryItemCreateRequest(BaseModel):
    day_number: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=255)
    category: str = Field(default="activity")
    cost: float | None = Field(default=None, ge=0)


class TestV2Schemas(unittest.TestCase):
    def test_trip_create_request_valid(self):
        """Verify valid TripCreateRequest instantiation."""
        req = TripCreateRequest(
            title="Tokyo Vacation",
            user_query="5 days in Tokyo under $2000",
            destination="Tokyo, Japan",
            currency="USD",
        )
        self.assertEqual(req.title, "Tokyo Vacation")
        self.assertEqual(req.currency, "USD")

    def test_trip_create_request_empty_title_invalid(self):
        """Verify empty title raises ValidationError."""
        with self.assertRaises(ValidationError):
            TripCreateRequest(title="")

    def test_itinerary_item_create_request_negative_day_invalid(self):
        """Verify day_number < 1 raises ValidationError."""
        with self.assertRaises(ValidationError):
            ItineraryItemCreateRequest(day_number=0, title="Check in")

    def test_itinerary_item_create_request_negative_cost_invalid(self):
        """Verify negative cost raises ValidationError."""
        with self.assertRaises(ValidationError):
            ItineraryItemCreateRequest(day_number=1, title="Lunch", cost=-10.5)

    def test_trip_create_request_defaults(self):
        """Verify default values for currency and user_query."""
        req = TripCreateRequest(title="Quick Trip")
        self.assertEqual(req.currency, "USD")
        self.assertEqual(req.user_query, "")
        self.assertIsNone(req.destination)


if __name__ == "__main__":
    unittest.main()
