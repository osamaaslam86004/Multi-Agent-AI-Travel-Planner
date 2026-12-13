"""
Unit tests for Flight Normalization, Segment Chronology, and Layover Calculation (Section 13.3 - test_normalizer.py).
"""

import unittest
from decimal import Decimal

from services.flight_service.normalizer import (
    FlightSegment,
    calculate_layovers,
    normalize_raw_flight_text,
    validate_segment_continuity,
)


class TestFlightNormalizer(unittest.TestCase):
    def test_segment_continuity_valid(self):
        s1 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA100",
            origin_airport="SFO",
            destination_airport="JFK",
            departure_time_local="08:00 AM",
            arrival_time_local="04:00 PM",
            departure_time_utc="2027-06-01T08:00:00Z",
            arrival_time_utc="2027-06-01T16:00:00Z",
        )
        s2 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA200",
            origin_airport="JFK",
            destination_airport="LHR",
            departure_time_local="06:00 PM",
            arrival_time_local="06:00 AM",
            departure_time_utc="2027-06-01T18:00:00Z",
            arrival_time_utc="2027-06-02T06:00:00Z",
        )
        valid, warnings = validate_segment_continuity([s1, s2])
        self.assertTrue(valid)
        self.assertEqual(len(warnings), 0)

    def test_segment_continuity_airport_mismatch(self):
        s1 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA100",
            origin_airport="SFO",
            destination_airport="JFK",
            departure_time_local="08:00 AM",
            arrival_time_local="04:00 PM",
        )
        s2 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA200",
            origin_airport="LGA",
            destination_airport="LHR",
            departure_time_local="06:00 PM",
            arrival_time_local="06:00 AM",
        )
        valid, warnings = validate_segment_continuity([s1, s2])
        self.assertFalse(valid)
        self.assertTrue(any("Discontinuous" in w for w in warnings))

    def test_layover_calculation(self):
        s1 = FlightSegment(
            marketing_airline="AA",
            flight_number="AA100",
            origin_airport="SFO",
            destination_airport="ORD",
            departure_time_local="08:00 AM",
            arrival_time_local="02:00 PM",
            departure_time_utc="2027-06-01T08:00:00Z",
            arrival_time_utc="2027-06-01T14:00:00Z",
        )
        s2 = FlightSegment(
            marketing_airline="UA",
            flight_number="UA200",
            origin_airport="ORD",
            destination_airport="LGA",
            departure_time_local="02:30 PM",
            arrival_time_local="05:30 PM",
            departure_time_utc="2027-06-01T14:30:00Z",
            arrival_time_utc="2027-06-01T17:30:00Z",
        )
        layovers = calculate_layovers([s1, s2], min_connection_time_minutes=45)
        self.assertEqual(len(layovers), 1)
        self.assertEqual(layovers[0].airport_code, "ORD")
        self.assertTrue(layovers[0].is_self_transfer)
        self.assertTrue(layovers[0].short_connection_warning)

    def test_normalize_raw_text(self):
        text = "AA100 SFO to JFK $450.00 nonstop"
        offers = normalize_raw_flight_text(text, provider_id="aviationstack_mcp")
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].total_price.amount, Decimal("450.00"))
        self.assertEqual(offers[0].origin, "SFO")
        self.assertEqual(offers[0].destination, "JFK")
