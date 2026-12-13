"""
Integration event pipeline testing fixtures.
Provides in-memory stream recorders, CloudEvent factories, and barrier test helpers.
"""

from datetime import UTC, datetime
from typing import Any

import pytest


class InMemoryEventStreamRecorder:
    """In-memory event recorder simulating Redis stream publishing & consumer groups for integration tests."""

    def __init__(self):
        self.published_events: list[dict[str, Any]] = []
        self.consumed_events: list[dict[str, Any]] = []

    async def publish(self, stream_name: str, event_payload: dict[str, Any]) -> str:
        event_entry = {
            "stream": stream_name,
            "event": event_payload,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        self.published_events.append(event_entry)
        return f"evt-{len(self.published_events)}"

    def get_events_for_stream(self, stream_name: str) -> list[dict[str, Any]]:
        return [e["event"] for e in self.published_events if e["stream"] == stream_name]


@pytest.fixture
def event_stream_recorder():
    return InMemoryEventStreamRecorder()


@pytest.fixture
def sample_planning_initiated_cloudevent():
    return {
        "specversion": "1.0",
        "id": "evt-plan-1001",
        "source": "/bff-gateway/v1/planning",
        "type": "com.travelbrain.trip.planning.initiated",
        "datacontenttype": "application/json",
        "tenant_id": "tenant-alpha",
        "data": {
            "trip_id": "trip_integration_777",
            "destination": "Paris, France",
            "origin": "NYC",
            "start_date": "2027-06-01",
            "end_date": "2027-06-10",
            "requested_domains": [
                "flight",
                "hotel",
                "weather",
                "destination",
                "activities",
                "transport",
                "requirements",
            ],
        },
    }
