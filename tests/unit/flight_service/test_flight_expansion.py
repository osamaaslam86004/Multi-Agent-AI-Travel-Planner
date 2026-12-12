"""
Unit tests for Phase 5.1 Flight Agent Expansion (Steps 9, 10, 11).
Tests flight normalization, segment continuity, layovers, connection-risk scoring, and ranking preferences.
"""

import unittest
from decimal import Decimal

from services.common.provider_models import Money
from services.flight_service.intelligence import (
    assess_connection_risk,
    rank_and_filter_flights,
)
from services.flight_service.normalizer import (
    FlightItineraryOffer,
    FlightSegment,
    calculate_layovers,
    normalize_raw_flight_text,
    validate_segment_continuity,
)


class TestFlightAgentExpansion(unittest.IsolatedAsyncioTestCase):
    """Test suite asserting Phase 5.1 Flight Agent Expansion specifications."""

    def test_segment_continuity_validation_and_chronological_ordering(self) -> None:
        """Step 11: Validates segment continuity and chronological ordering."""
        s1 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA100",
            origin_airport="SFO",
            destination_airport="ORD",
            departure_time_local="08:00 AM",
            departure_time_utc="2026-12-15T16:00:00Z",
            arrival_time_local="02:00 PM",
            arrival_time_utc="2026-12-15T20:00:00Z",
        )
        s2 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA200",
            origin_airport="ORD",
            destination_airport="JFK",
            departure_time_local="03:30 PM",
            departure_time_utc="2026-12-15T21:30:00Z",
            arrival_time_local="07:00 PM",
            arrival_time_utc="2026-12-16T00:00:00Z",
        )

        valid, warnings = validate_segment_continuity([s1, s2])
        self.assertTrue(valid)
        self.assertEqual(len(warnings), 0)

        # Discontinuous airports
        s2_discontinuous = FlightSegment(
            marketing_airline="AA",
            flight_number="AA200",
            origin_airport="LAX",  # Discontinuous from ORD
            destination_airport="JFK",
            departure_time_local="03:30 PM",
            arrival_time_local="07:00 PM",
        )
        valid_disc, warnings_disc = validate_segment_continuity([s1, s2_discontinuous])
        self.assertFalse(valid_disc)
        self.assertIn("Discontinuous airports", warnings_disc[0])

    def test_calculate_layovers_and_flag_short_connections(self) -> None:
        """Step 11: Calculates layover durations and flags short connections & terminal changes."""
        s1 = FlightSegment(
            marketing_airline="UA",
            flight_number="UA101",
            origin_airport="SFO",
            origin_terminal="1",
            destination_airport="DEN",
            destination_terminal="A",
            departure_time_local="08:00 AM",
            departure_time_utc="2026-12-15T16:00:00Z",
            arrival_time_local="11:30 AM",
            arrival_time_utc="2026-12-15T18:30:00Z",
        )
        s2 = FlightSegment(
            marketing_airline="DL",  # Self-transfer
            flight_number="DL302",
            origin_airport="DEN",
            origin_terminal="B",  # Terminal change
            destination_airport="JFK",
            destination_terminal="4",
            departure_time_local="12:00 PM",  # 30m layover -> short connection (<45m)
            departure_time_utc="2026-12-15T19:00:00Z",
            arrival_time_local="05:30 PM",
            arrival_time_utc="2026-12-15T22:30:00Z",
        )

        layovers = calculate_layovers([s1, s2], min_connection_time_minutes=45)
        self.assertEqual(len(layovers), 1)
        lay = layovers[0]
        self.assertEqual(lay.airport_code, "DEN")
        self.assertEqual(lay.duration_minutes, 30)
        self.assertTrue(lay.short_connection_warning)
        self.assertTrue(lay.is_self_transfer)
        self.assertTrue(lay.terminal_change)
        self.assertIn("Short layover", lay.notes)

    def test_connection_risk_assessment_scoring(self) -> None:
        """Step 11: Assesses connection risk transparently based on layovers."""
        s1 = FlightSegment(
            marketing_airline="UA",
            flight_number="UA100",
            origin_airport="SFO",
            destination_airport="ORD",
            departure_time_local="08:00 AM",
            arrival_time_local="02:00 PM",
        )
        # Direct flight
        direct_it = FlightItineraryOffer(
            origin="SFO",
            destination="ORD",
            segments=[s1],
            stop_count=0,
            total_duration_minutes=240,
            total_price=Money(amount=Decimal("300.00"), currency="USD"),
        )
        risk = assess_connection_risk(direct_it)
        self.assertEqual(risk.risk_score, 0.0)
        self.assertTrue(risk.is_viable)

    def test_rank_and_filter_flights_with_ranking_diagnostics(self) -> None:
        """Step 11: Applies ranking preferences and returns ranking diagnostics."""
        off1 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            stop_count=0,
            total_duration_minutes=330,
            total_price=Money(amount=Decimal("400.00"), currency="USD"),
        )
        off2 = FlightItineraryOffer(
            origin="SFO",
            destination="JFK",
            stop_count=1,
            total_duration_minutes=420,
            total_price=Money(amount=Decimal("250.00"), currency="USD"),
        )

        ranked, diag = rank_and_filter_flights(
            [off1, off2], max_budget=Decimal("300.00")
        )
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0].total_price.amount, Decimal("250.00"))
        self.assertEqual(diag.total_evaluated, 2)
        self.assertEqual(diag.filtered_count, 1)
        self.assertEqual(diag.excluded_reasons.get("max_budget_exceeded"), 1)

    def test_normalize_raw_flight_text_parsing(self) -> None:
        """Step 10 & 11: Normalizes raw text into FlightItineraryOffer."""
        raw_text = "Flight AA100 from SFO to JFK ($350). On Time."
        offers = normalize_raw_flight_text(raw_text, provider_id="aviationstack_mcp")
        self.assertEqual(len(offers), 1)
        off = offers[0]
        self.assertEqual(off.origin, "SFO")
        self.assertEqual(off.destination, "JFK")
        self.assertEqual(off.total_price.amount, Decimal("350.00"))
        self.assertEqual(off.provider_id, "aviationstack_mcp")


if __name__ == "__main__":
    unittest.main()
