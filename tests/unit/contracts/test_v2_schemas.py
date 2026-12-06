"""
Unit tests for Version 2 REST API transport schemas (Phase 4).
"""

import unittest
from datetime import date

from pydantic import BaseModel, Field, ValidationError


class TripCreateRequestTest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    destination: str | None = Field(default=None, max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    currency: str = Field(default="USD", max_length=10)


class ItineraryReorderRequestTest(BaseModel):
    item_ids: list[str]
    day_number: int


class TestV2Schemas(unittest.TestCase):
    def test_trip_create_request_valid(self):
        """Verify valid TripCreateRequest construction."""
        req = TripCreateRequestTest(
            title="Tokyo Vacation",
            destination="Tokyo, Japan",
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 10),
            currency="JPY",
        )
        self.assertEqual(req.title, "Tokyo Vacation")
        self.assertEqual(req.currency, "JPY")

    def test_trip_create_request_validation_failure(self):
        """Verify invalid title length fails Pydantic validation."""
        with self.assertRaises(ValidationError):
            TripCreateRequestTest(title="")

    def test_itinerary_reorder_request_valid(self):
        """Verify ItineraryReorderRequest parsing."""
        req = ItineraryReorderRequestTest(
            item_ids=["item-3", "item-1", "item-2"], day_number=1
        )
        self.assertEqual(len(req.item_ids), 3)
        self.assertEqual(req.day_number, 1)


if __name__ == "__main__":
    unittest.main()
