import unittest
from datetime import UTC, datetime, timedelta

from services.common.provider_models import (
    RequirementRecord,
    RequirementType,
    SourceAuthority,
)
from services.requirements_service.contracts import (
    RequirementsSearchRequest,
    ResultStatus,
)
from services.requirements_service.normalizer import RequirementsNormalizer
from services.requirements_service.provider import RequirementsProvider
from services.requirements_service.source_policy import (
    detect_and_resolve_conflicts,
    is_record_stale,
    validate_operation_source,
)


class TestRequirementsExpansion(unittest.IsolatedAsyncioTestCase):
    async def test_adapter_registration(self):
        from services.common.providers.registry import global_provider_registry

        for pid in [
            "orizn_visa_mcp",
            "departi_mcp",
            "sabre_visa_mcp",
            "travel_advisory_mcp",
            "official_gov_web_mcp",
            "web_research_fallback_mcp",
        ]:
            adapter = global_provider_registry.get_adapter("requirements", pid)
            self.assertIsNotNone(adapter)

    async def test_nationality_missing(self):
        p = RequirementsProvider()
        req = RequirementsSearchRequest(destination="JP", origin_nationality=None)
        res = await p.search_requirements(req)
        self.assertEqual(res.status, ResultStatus.NATIONALITY_NOT_SUPPLIED)
        self.assertFalse(res.origin_nationality_supplied)

    async def test_conflict_detection(self):
        r1 = RequirementRecord(
            record_id="r1",
            destination_jurisdiction="JP",
            requirement_type=RequirementType.VISA,
            summary="Rule A",
            source_authority=SourceAuthority.OFFICIAL_GOVERNMENT,
        )
        r2 = RequirementRecord(
            record_id="r2",
            destination_jurisdiction="JP",
            requirement_type=RequirementType.VISA,
            summary="Rule B",
            source_authority=SourceAuthority.COMMERCIAL_API,
        )
        res, warn = detect_and_resolve_conflicts([r1, r2])
        self.assertEqual(len(res), 2)
        self.assertTrue(len(warn) > 0)
        self.assertTrue(r1.conflict_detected)

    async def test_freshness_stale(self):
        now = datetime.now(UTC)
        r_exp = RequirementRecord(
            record_id="rx",
            destination_jurisdiction="FR",
            requirement_type=RequirementType.VISA,
            summary="Visa",
            expires_at=(now - timedelta(hours=1)).isoformat(),
        )
        self.assertTrue(is_record_stale(r_exp, now=now))

    async def test_dedup_contacts(self):
        n = RequirementsNormalizer()
        raw = {
            "emergency_contacts": [
                {
                    "contact_id": "c1",
                    "service_type": "police",
                    "phone_number": "110",
                    "jurisdiction": "JP",
                },
                {
                    "contact_id": "c2",
                    "service_type": "police",
                    "phone_number": "110",
                    "jurisdiction": "JP",
                },
            ]
        }
        res = n.normalize(raw, "official_gov_web_mcp", "JP")
        self.assertEqual(len(res.emergency_contacts), 1)

    async def test_secondary_source_restriction(self):
        self.assertFalse(
            validate_operation_source("safety.advisory", SourceAuthority.WEB_SEARCH)
        )
        self.assertTrue(
            validate_operation_source(
                "safety.advisory", SourceAuthority.OFFICIAL_GOVERNMENT
            )
        )

    async def test_bounded_locks(self):
        p = RequirementsProvider()
        p.lock_manager.max_locks = 10
        for i in range(20):
            await p.lock_manager.acquire(f"k_{i}")
            await p.lock_manager.release(f"k_{i}")
        self.assertLessEqual(p.lock_manager.active_locks(), 10)
