"""
Unit tests for Phase 5.2 Hotel Agent Expansion (Step 12, Step 13, Step 14).
Validates normalized hotel models, price/stay basis conversion, star vs review separation,
anchor-based location quality, neighborhood safety context independence, evidence grading,
multi-factor ranking, and historical price trend tracking.
"""

import unittest
from decimal import Decimal

from services.common.provider_models import AmenityCategory, Money
from services.hotel_service.comparison import (
    HotelPriceTracker,
    NeighborhoodSafetyContext,
    calculate_haversine_distance,
    compare_and_rank_hotels,
    evaluate_business_suitability,
    evaluate_family_suitability,
    evaluate_location_quality,
    get_neighborhood_safety_context,
    normalize_stay_basis,
)
from services.hotel_service.normalizer import (
    HotelOfferNormalized,
    HotelProperty,
    calculate_stay_duration,
    extract_star_rating_and_guest_score,
    normalize_amenities,
    normalize_price_basis,
    parse_raw_hotel_text,
)
from services.hotel_service.provider import HotelProvider


class TestHotelExpansion(unittest.IsolatedAsyncioTestCase):
    """Test suite for Phase 5.2 Hotel Agent Expansion capabilities."""

    def test_hotel_normalization_currency_and_stay_basis(self):
        """Verify currency and nightly/total stay price normalization (Step 14)."""
        nightly = Money(amount=Decimal("200.00"), currency="EUR")
        norm_nightly, norm_total = normalize_price_basis(
            price_per_night=nightly,
            nights=3,
            guest_count=2,
        )
        self.assertEqual(norm_nightly.amount, Decimal("200.00"))
        self.assertEqual(norm_total.amount, Decimal("600.00"))
        self.assertEqual(norm_total.currency, "EUR")

        # Test date-based stay duration calculation
        dur = calculate_stay_duration("2026-06-01", "2026-06-05")
        self.assertEqual(dur, 4)

    def test_normalize_stay_basis_for_comparison(self):
        """Verify stay length normalization across multiple hotel offers (Step 14)."""
        prop1 = HotelProperty(property_name="Grand Hotel", locality="Rome")
        off1 = HotelOfferNormalized(
            property=prop1,
            price_per_night=Money(amount=Decimal("150.00"), currency="USD"),
            total_stay_price=Money(amount=Decimal("150.00"), currency="USD"),
            nights=1,
        )
        prop2 = HotelProperty(property_name="Palace Hotel", locality="Rome")
        off2 = HotelOfferNormalized(
            property=prop2,
            price_per_night=Money(amount=Decimal("200.00"), currency="USD"),
            total_stay_price=Money(amount=Decimal("400.00"), currency="USD"),
            nights=2,
        )

        norm_list = normalize_stay_basis([off1, off2], target_nights=4, target_guests=2)
        self.assertEqual(len(norm_list), 2)
        self.assertEqual(norm_list[0].nights, 4)
        self.assertEqual(norm_list[0].total_stay_price.amount, Decimal("600.00"))
        self.assertEqual(norm_list[1].nights, 4)
        self.assertEqual(norm_list[1].total_stay_price.amount, Decimal("800.00"))

    def test_star_rating_vs_guest_review_score_separation(self):
        """Verify separation of physical star rating from guest review score (Step 14)."""
        snippet = "Luxury 5-Star Grand Hotel in Rome city center. Guest Rating: 8.8/10 based on 1,450 reviews."
        stars, guest_score, rev_count = extract_star_rating_and_guest_score(snippet)

        self.assertEqual(stars, 5.0)
        self.assertEqual(guest_score, 8.8)
        self.assertEqual(rev_count, 1450)

        prop = HotelProperty(
            property_name="Grand Hotel",
            star_rating=stars,
            star_rating_source="official_classification",
            guest_rating_score=guest_score,
            review_count=rev_count,
        )
        self.assertNotEqual(prop.star_rating, prop.guest_rating_score)
        self.assertEqual(prop.star_rating, 5.0)
        self.assertEqual(prop.guest_rating_score, 8.8)

    def test_anchor_location_quality_scoring(self):
        """Verify geodesic distance calculation and anchor location quality (Step 14)."""
        # Rome Colosseum lat/lon: 41.8902, 12.4922
        # Nearby Hotel lat/lon: 41.8950, 12.4850
        dist = calculate_haversine_distance(41.8950, 12.4850, 41.8902, 12.4922)
        self.assertGreater(dist, 0.0)
        self.assertLess(dist, 2.0)

        loc_qual = evaluate_location_quality(
            property_lat=41.8950,
            property_lon=12.4850,
            anchor_lat=41.8902,
            anchor_lon=12.4922,
            anchor_name="Colosseum",
        )
        self.assertEqual(loc_qual.anchor_name, "Colosseum")
        self.assertIsNotNone(loc_qual.distance_km)
        self.assertGreater(loc_qual.location_score, 80.0)
        self.assertGreater(loc_qual.transit_access_score, 7.0)

    def test_neighborhood_safety_context_independence(self):
        """Verify neighborhood safety context is kept distinct from hotel quality (Step 14)."""
        safety_ctx = get_neighborhood_safety_context("Historic Center")
        self.assertIsNotNone(safety_ctx)
        self.assertIsInstance(safety_ctx, NeighborhoodSafetyContext)
        self.assertEqual(safety_ctx.neighborhood_name, "Historic Center")
        self.assertIn("Historic Center", safety_ctx.safety_notes)
        self.assertEqual(safety_ctx.source, "official_tourism_jurisdiction")

    def test_evidence_based_family_and_business_suitability(self):
        """Verify evidence grading for family and business suitability (Step 14)."""
        raw_fam_amenities = [
            "Wi-Fi",
            "Swimming Pool",
            "Family Rooms",
            "Breakfast Included",
            "Air Conditioning",
        ]
        _, norm_fam = normalize_amenities(raw_fam_amenities)
        fam_ev = evaluate_family_suitability(norm_fam, raw_fam_amenities)

        self.assertIn(fam_ev.level, ["HIGH", "MEDIUM"])
        self.assertGreaterEqual(len(fam_ev.supporting_amenities), 3)

        raw_biz_amenities = [
            "Free High Speed Wi-Fi",
            "Work Desk & Business Center",
            "On-site Dining",
            "Parking",
        ]
        _, norm_biz = normalize_amenities(raw_biz_amenities)
        biz_ev = evaluate_business_suitability(norm_biz, raw_biz_amenities)

        self.assertEqual(biz_ev.level, "HIGH")
        self.assertGreaterEqual(len(biz_ev.supporting_amenities), 3)

    def test_hotel_comparison_and_ranking(self):
        """Verify multi-factor hotel ranking and comparison (Step 14)."""
        prop1 = HotelProperty(
            property_name="Luxury Grand Resort",
            locality="Rome",
            star_rating=5.0,
            guest_rating_score=9.2,
            latitude=41.8910,
            longitude=12.4910,
            amenities=["Wi-Fi", "Pool", "Spa", "Family Rooms"],
            normalized_amenities=[
                AmenityCategory.WIFI,
                AmenityCategory.POOL,
                AmenityCategory.SPA,
                AmenityCategory.FAMILY,
            ],
        )
        off1 = HotelOfferNormalized(
            property=prop1,
            price_per_night=Money(amount=Decimal("350.00"), currency="USD"),
            total_stay_price=Money(amount=Decimal("350.00"), currency="USD"),
            refundable=True,
        )

        prop2 = HotelProperty(
            property_name="Budget Inn",
            locality="Rome",
            star_rating=2.0,
            guest_rating_score=7.0,
            latitude=41.8500,
            longitude=12.4000,
            amenities=["Wi-Fi"],
            normalized_amenities=[AmenityCategory.WIFI],
        )
        off2 = HotelOfferNormalized(
            property=prop2,
            price_per_night=Money(amount=Decimal("80.00"), currency="USD"),
            total_stay_price=Money(amount=Decimal("80.00"), currency="USD"),
            refundable=False,
        )

        prefs = {
            "nights": 2,
            "guests": 2,
            "anchor_lat": 41.8902,
            "anchor_lon": 12.4922,
            "anchor_name": "Colosseum",
            "family": True,
            "max_budget": 500.0,
        }

        ranked = compare_and_rank_hotels([off1, off2], prefs)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertGreater(ranked[0]["match_score"], ranked[1]["match_score"])
        self.assertEqual(
            ranked[0]["offer"].property.property_name, "Luxury Grand Resort"
        )

    def test_historical_price_trend_tracking(self):
        """Verify historical price tracking and trend observation constraints (Step 14)."""
        tracker = HotelPriceTracker()
        prop_id = "prop_rome_grand"
        c_in, c_out = "2026-07-01", "2026-07-05"

        # 1 observation -> UNKNOWN trend (no false claims)
        tracker.record_price_observation(
            prop_id, c_in, c_out, Money(amount=Decimal("200.00"), currency="USD")
        )
        trend1 = tracker.get_price_trend(prop_id, c_in, c_out)
        self.assertEqual(trend1["trend"], "UNKNOWN")

        # 2nd observation -> Valid trend detected
        tracker.record_price_observation(
            prop_id, c_in, c_out, Money(amount=Decimal("250.00"), currency="USD")
        )
        trend2 = tracker.get_price_trend(prop_id, c_in, c_out)
        self.assertEqual(trend2["trend"], "RISING")
        self.assertEqual(trend2["observation_count"], 2)

    def test_parse_raw_hotel_text_snippet_metadata(self):
        """Verify search snippet discovery outputs are marked as degraded/estimated with unverified status (Step 12 & 13)."""
        raw = (
            "Recommended Hotels in Paris:\n"
            "1. Grand Hotel Eiffel - $280/night (4-Star, Guest rating: 9.0/10, 500 reviews)\n"
            "2. Cozy Montmartre Inn - $120/night (3-Star, Guest rating: 8.2/10)\n"
        )
        offers = parse_raw_hotel_text(
            raw, destination="Paris", provider_id="tavily_mcp"
        )
        self.assertGreaterEqual(len(offers), 1)
        off = offers[0]
        self.assertEqual(off.data_status, "degraded")
        self.assertTrue(off.is_estimate)
        self.assertEqual(off.availability_status, "unverified")
        self.assertIsNotNone(off.verified_at)
        self.assertGreaterEqual(len(off.warnings), 1)

    async def test_hotel_provider_facade(self):
        """Verify HotelProvider.search_hotels facade works with registry adapters (Step 12)."""
        provider = HotelProvider()
        res = await provider.search_hotels(
            query="Accommodations in Tokyo", tenant_id="test_tenant"
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.domain, "hotel")
        self.assertTrue(res.is_estimate)
