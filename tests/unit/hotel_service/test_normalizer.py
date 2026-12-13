"""
Unit tests for Hotel Price Basis, Amenity Normalization, and Snippet Parsing (Section 13.3 - test_normalizer.py).
"""

import unittest
from decimal import Decimal

from services.common.provider_models import AmenityCategory, Money
from services.hotel_service.normalizer import (
    extract_star_rating_and_guest_score,
    normalize_amenity_category,
    normalize_price_basis,
    parse_raw_hotel_text,
)


class TestHotelNormalizer(unittest.TestCase):
    def test_amenity_category_mapping(self):
        self.assertEqual(
            normalize_amenity_category("Free High-Speed Wi-Fi"), AmenityCategory.WIFI
        )
        self.assertEqual(
            normalize_amenity_category("Outdoor Swimming Pool"), AmenityCategory.POOL
        )
        self.assertEqual(
            normalize_amenity_category("Wheelchair Accessible"),
            AmenityCategory.ACCESSIBILITY,
        )

    def test_price_basis_calculation(self):
        p_night = Money(amount=Decimal("150.00"), currency="USD")
        nightly, total = normalize_price_basis(price_per_night=p_night, nights=3)
        self.assertEqual(nightly.amount, Decimal("150.00"))
        self.assertEqual(total.amount, Decimal("450.00"))

    def test_extract_star_and_guest_ratings(self):
        text = "Grand Hyatt 5-Star Hotel (8.8/10 based on 1,250 reviews)"
        star, score, count = extract_star_rating_and_guest_score(text)
        self.assertEqual(star, 5.0)
        self.assertEqual(score, 8.8)
        self.assertEqual(count, 1250)

    def test_parse_raw_hotel_text(self):
        snippet = "Hilton Tokyo Hotel $220/night 5-Star Free Wi-Fi Pool"
        offers = parse_raw_hotel_text(
            snippet, destination="Tokyo", provider_id="tavily_mcp"
        )
        self.assertTrue(len(offers) > 0)
        self.assertEqual(offers[0].property.locality, "Tokyo")
        self.assertTrue(offers[0].is_estimate)
