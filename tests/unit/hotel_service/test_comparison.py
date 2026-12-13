"""
Unit tests for Hotel Comparison, Location Quality, Evidence Grading, and Price Tracker (Section 13.3 - test_comparison.py).
"""

import unittest
from decimal import Decimal

from services.common.provider_models import AmenityCategory, Money
from services.hotel_service.comparison import (
    HotelPriceTracker,
    calculate_haversine_distance,
    evaluate_family_suitability,
    evaluate_location_quality,
)


class TestHotelComparison(unittest.TestCase):
    def test_haversine_distance(self):
        # SFO (37.6213, -122.3790) to Downtown SF (37.7749, -122.4194) ~ 18 km
        dist = calculate_haversine_distance(37.6213, -122.3790, 37.7749, -122.4194)
        self.assertGreater(dist, 15.0)
        self.assertLess(dist, 25.0)

    def test_location_quality_evaluation(self):
        qual = evaluate_location_quality(
            37.7749, -122.4194, 37.7749, -122.4194, anchor_name="Union Square"
        )
        self.assertEqual(qual.distance_km, 0.0)
        self.assertEqual(qual.location_score, 100.0)

    def test_family_suitability_grading(self):
        ev = evaluate_family_suitability(
            amenities=[
                AmenityCategory.FAMILY,
                AmenityCategory.POOL,
                AmenityCategory.AIR_CONDITIONING,
            ],
            raw_amenities=["Family Suite", "Pool", "A/C"],
        )
        self.assertEqual(ev.level, "HIGH")
        self.assertGreater(ev.evidence_score, 0.7)

    def test_price_tracker_trend_insufficient_data(self):
        tracker = HotelPriceTracker()
        tracker.record_price_observation(
            "prop_1",
            "2027-06-01",
            "2027-06-05",
            Money(amount=Decimal("200.00"), currency="USD"),
        )
        trend = tracker.get_price_trend("prop_1", "2027-06-01", "2027-06-05")
        self.assertEqual(trend["trend"], "UNKNOWN")
        self.assertIn("Insufficient", trend["message"])

    def test_price_tracker_trend_rising(self):
        tracker = HotelPriceTracker()
        tracker.record_price_observation(
            "prop_1",
            "2027-06-01",
            "2027-06-05",
            Money(amount=Decimal("200.00"), currency="USD"),
        )
        tracker.record_price_observation(
            "prop_1",
            "2027-06-01",
            "2027-06-05",
            Money(amount=Decimal("250.00"), currency="USD"),
        )
        trend = tracker.get_price_trend("prop_1", "2027-06-01", "2027-06-05")
        self.assertEqual(trend["trend"], "RISING")
