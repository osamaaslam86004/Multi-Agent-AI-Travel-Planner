"""
Unit tests for Flight Connection Risk Scoring, Preferences Ranking, and Comparison (Section 13.3 - test_intelligence.py).
"""

import unittest
from decimal import Decimal

from services.common.provider_models import Money
from services.flight_service.intelligence import (
    assess_connection_risk,
    compare_flight_prices,
    rank_and_filter_flights,
)
from services.flight_service.normalizer import (
    FlightItineraryOffer,
    FlightLayover,
)


class TestFlightIntelligence(unittest.TestCase):
    def test_assess_connection_risk_direct(self):
        offer = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            stop_count=0,
            total_price=Money(amount=Decimal("300.00"), currency="USD"),
        )
        assessment = assess_connection_risk(offer)
        self.assertEqual(assessment.risk_score, 0.0)
        self.assertTrue(assessment.is_viable)

    def test_assess_connection_risk_high_risk(self):
        layover = FlightLayover(
            airport_code="ORD",
            duration_minutes=30,
            is_self_transfer=True,
            terminal_change=True,
            short_connection_warning=True,
        )
        offer = FlightItineraryOffer(
            origin="SFO",
            destination="LGA",
            stop_count=1,
            layovers=[layover],
            total_price=Money(amount=Decimal("350.00"), currency="USD"),
        )
        assessment = assess_connection_risk(offer)
        self.assertGreater(assessment.risk_score, 0.5)

    def test_rank_and_filter_budget(self):
        o1 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            stop_count=0,
            total_price=Money(amount=Decimal("200.00"), currency="USD"),
        )
        o2 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            stop_count=0,
            total_price=Money(amount=Decimal("500.00"), currency="USD"),
        )
        filtered, _diag = rank_and_filter_flights(
            [o1, o2], max_budget=Decimal("300.00")
        )
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].total_price.amount, Decimal("200.00"))

    def test_compare_flight_prices(self):
        o1 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            total_price=Money(amount=Decimal("200.00"), currency="USD"),
        )
        o2 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            total_price=Money(amount=Decimal("300.00"), currency="USD"),
        )
        comp = compare_flight_prices([o1, o2])
        self.assertEqual(len(comp), 2)
        self.assertTrue(comp[0]["comparable"])
