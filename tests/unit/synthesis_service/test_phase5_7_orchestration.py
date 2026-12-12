"""
Unit tests for Phase 5.7 Agent Orchestration, Synthesis and Trip Persistence (Steps 23, 24, 25, 26).
"""
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from services.common import db
from services.common.schemas import (
    ActivityResultPayload,
    CloudEvent,
    DestinationResultPayload,
    PlanningInitiatedPayload,
    RequirementsResultPayload,
    SynthesisCompletedPayload,
    TransportResultPayload,
)
from services.contracts.v2.schemas import _default_retry_domains
from services.synthesis_service.barrier import BarrierStateMachine
from services.synthesis_service.synthesizer import (
    SynthesisEngine,
    detect_domain_conflicts,
    normalize_synthesis_output,
)
from services.trip_store import recovery as trip_recovery
from services.trip_store import worker as trip_store_worker


class FakeRedis:
    def __init__(self):
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    async def hget(self, key: str, field: str):
        return self.hashes.get(key, {}).get(field)

    async def hsetnx(self, key: str, field: str, value: str) -> int:
        h = self.hashes.setdefault(key, {})
        if field in h:
            return 0
        h[field] = value
        return 1

    async def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        mapping: dict | None = None,
    ):
        h = self.hashes.setdefault(key, {})
        if mapping:
            for k, v in mapping.items():
                h[k] = str(v)
        elif field is not None:
            h[field] = str(value)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        z = self.zsets.setdefault(key, {})
        z.update(mapping)
        return len(mapping)

    async def zrem(self, key: str, member: str) -> int:
        z = self.zsets.get(key, {})
        return 1 if z.pop(member, None) is not None else 0

    async def zrangebyscore(self, key: str, min: float, max: float) -> list[str]:
        return [m for m, s in self.zsets.get(key, {}).items() if min <= s <= max]

    async def eval(self, script: str, numkeys: int, *args):
        barrier_key, deadline_zset = args[0], args[1]
        if "CANCELLED" in script and "ZREM" in script:
            member, now_str, reason = args[2], args[3], args[4]
            h = self.hashes.setdefault(barrier_key, {})
            if h.get("status") == "DONE":
                return "DONE"
            h["status"] = "CANCELLED"
            h["cancelled_at"] = now_str
            h["cancel_reason"] = reason
            self.zsets.get(deadline_zset, {}).pop(member, None)
            return "CANCELLED"

        force_partial, now_str = args[3], args[4]
        h = self.hashes.get(barrier_key, {})
        if h.get("status") in ("SYNTHESIZING", "DONE", "CANCELLED"):
            return 0
        if not h.get("user_query"):
            return 0

        req_raw = h.get("requested_domains")
        if req_raw:
            req_doms = [d.strip() for d in req_raw.split(",") if d.strip()]
        else:
            req_doms = ["flight", "hotel", "weather"]

        has_all = all(f"{d}_results" in h for d in req_doms)
        if has_all or force_partial == "true":
            h["status"] = "SYNTHESIZING"
            h["synthesis_started_at"] = now_str
            return 1
        return 0


class TestPhase57Orchestration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        db._in_memory_db["trips"].clear()
        db._in_memory_db["outbox"].clear()
        db._in_memory_db["trip_events"].clear()

    async def test_step23_contract_extensions(self):
        payload = PlanningInitiatedPayload(
            correlation_id="cor_57_1",
            user_id="usr_57",
            user_query="Plan trip to Tokyo with 7 domains",
            requested_domains=[
                "flight",
                "hotel",
                "weather",
                "destination",
                "activities",
                "transport",
                "requirements",
            ],
            requested_capabilities=["flight.search", "hotel.search", "safety.advisory"],
            locale="en-US",
            currency="USD",
            origin_nationality="US",
            transit_country="CA",
        )
        self.assertEqual(len(payload.requested_domains), 7)
        self.assertEqual(payload.origin_nationality, "US")

        dest_evt = DestinationResultPayload(
            correlation_id="cor_57_1",
            trip_id="trip_57_1",
            attempt_id="att_1",
            success=True,
            results="Tokyo travel guide details",
        )
        self.assertTrue(dest_evt.success)
        self.assertEqual(dest_evt.domain, "destination")

        act_evt = ActivityResultPayload(
            correlation_id="cor_57_1",
            trip_id="trip_57_1",
            success=True,
            results="Senso-ji Temple visit",
        )
        self.assertEqual(act_evt.domain, "activities")

        trans_evt = TransportResultPayload(
            correlation_id="cor_57_1",
            trip_id="trip_57_1",
            success=True,
            results="Narita Express to Tokyo Station",
        )
        self.assertEqual(trans_evt.domain, "transport")

        req_evt = RequirementsResultPayload(
            correlation_id="cor_57_1",
            trip_id="trip_57_1",
            success=True,
            results="Visa exempt for 90 days",
        )
        self.assertEqual(req_evt.domain, "requirements")

        retry_doms = _default_retry_domains()
        self.assertIn("destination", retry_doms)
        self.assertIn("activities", retry_doms)
        self.assertIn("transport", retry_doms)
        self.assertIn("requirements", retry_doms)

    async def test_step24_dynamic_barrier_expected_domains(self):
        redis_mock = FakeRedis()
        bm = BarrierStateMachine(redis_mock)

        doms = [
            "flight",
            "hotel",
            "weather",
            "destination",
            "activities",
            "transport",
            "requirements",
        ]
        await bm.init_barrier(
            correlation_id="cor_7dom",
            user_query="Explore Tokyo",
            tenant_id="tenant_a",
            requested_domains=",".join(doms),
        )

        # Recording 3 domains should NOT claim synthesis when 7 are requested
        await bm.record_agent_result("cor_7dom", "flight", "Flight OK", tenant_id="tenant_a")
        await bm.record_agent_result("cor_7dom", "hotel", "Hotel OK", tenant_id="tenant_a")
        await bm.record_agent_result("cor_7dom", "weather", "Weather OK", tenant_id="tenant_a")

        self.assertFalse(await bm.try_claim_synthesis("cor_7dom", tenant_id="tenant_a"))

        # Record remaining 4 domains
        for d in ["destination", "activities", "transport", "requirements"]:
            await bm.record_agent_result("cor_7dom", d, f"{d.capitalize()} OK", tenant_id="tenant_a")

        self.assertTrue(await bm.try_claim_synthesis("cor_7dom", tenant_id="tenant_a"))

    async def test_step25_multi_domain_synthesis_and_conflict_detection(self):
        engine = SynthesisEngine()
        query = "Trip to Paris"
        f = "Flight DL100"
        h = "Hotel Ritz"
        w = "Rain and heavy precipitation forecasted for Day 2"
        d = "Paris cultural tour"
        a = "Outdoor hiking and walking tour in Montmartre"
        t = "RER B train transfer"
        r = "Visa required for non-EU travelers. Entry restriction warning."

        conflicts = detect_domain_conflicts(query, f, h, w, d, a, t, r)
        self.assertGreaterEqual(len(conflicts), 2)
        self.assertTrue(any("Weather Notice" in c for c in conflicts))
        self.assertTrue(any("Requirements Advisory" in c for c in conflicts))

        itin, dossier = await engine.synthesize_plan(
            user_query=query,
            flight_results=f,
            hotel_results=h,
            weather_results=w,
            destination_results=d,
            activities_results=a,
            transport_results=t,
            requirements_results=r,
            tenant_id="tenant_a",
        )
        self.assertIn("Proposed Itinerary", itin)
        self.assertIn("Ground Transportation", dossier)
        self.assertIn("Travel Requirements", dossier)

        items, budgets = normalize_synthesis_output(query, itin, dossier)
        self.assertGreater(len(items), 0)
        self.assertEqual(len(budgets), 6)

    async def test_step26_trip_store_persistence_and_provenance(self):
        with patch.object(db, "init_db_pool", AsyncMock(return_value=None)):
            draft = await db.db_create_draft_trip(
                tenant_id="tenant_a",
                user_id="usr_57",
                title="Tokyo 7 Domains",
                user_query="Plan Tokyo trip",
            )
            trip_id = draft["trip_id"]

            await db.transition_trip(
                tenant_id="tenant_a",
                trip_id=trip_id,
                expected_status="DRAFT",
                new_status="PLANNING",
                actor_user_id="usr_57",
                correlation_id="cor_57_pers",
            )

            res = await db.upsert_trip_result(
                tenant_id="tenant_a",
                user_id="usr_57",
                correlation_id="cor_57_pers",
                user_query="Plan Tokyo trip",
                flight_results="Flight OK",
                hotel_results="Hotel OK",
                weather_results="Weather OK",
                destination_results="Destination OK",
                activities_results="Activities OK",
                transport_results="Transport OK",
                requirements_results="Requirements OK",
                itinerary="Itinerary text",
                final_response="Executive dossier text",
                flight_degraded=False,
                hotel_degraded=False,
                weather_degraded=False,
                destination_degraded=False,
                activities_degraded=False,
                transport_degraded=False,
                requirements_degraded=False,
                expected_version_number=2,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res["status"], "COMPLETED")

    async def test_recovery_streams_configuration(self):
        self.assertIn(
            ("stream:travel:destinations:completed", "cg-synthesis-service"),
            trip_recovery.STREAMS_AND_GROUPS,
        )
        self.assertIn(
            ("stream:travel:activities:completed", "cg-synthesis-service"),
            trip_recovery.STREAMS_AND_GROUPS,
        )
        self.assertIn(
            ("stream:travel:transport:completed", "cg-synthesis-service"),
            trip_recovery.STREAMS_AND_GROUPS,
        )
        self.assertIn(
            ("stream:travel:requirements:completed", "cg-synthesis-service"),
            trip_recovery.STREAMS_AND_GROUPS,
        )
