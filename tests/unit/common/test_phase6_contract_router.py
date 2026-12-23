from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from services.common.llm.routing import (
    LLMRequestOptions,
    ModelDescriptor,
    ModelRegistry,
    TaskProfile,
)
from services.synthesis_service.itinerary_contracts import (
    ItineraryDayContract,
    ItineraryDocument,
    ItineraryItemContract,
    validate_itinerary,
)


def test_itinerary_contract_validates_decimal_budget_and_dates() -> None:
    document = ItineraryDocument(
        title="Trip",
        start_date=date(2027, 1, 1),
        end_date=date(2027, 1, 1),
        days=[ItineraryDayContract(day_number=1, date=date(2027, 1, 1))],
        budget_lines=[],
        budget_total=Decimal("0.00"),
    )
    report = validate_itinerary(document)
    assert report.valid


def test_itinerary_validator_reports_time_overlap_and_duplicate() -> None:
    start = datetime(2027, 1, 1, 9)
    document = ItineraryDocument(
        title="Trip",
        days=[
            ItineraryDayContract(
                day_number=1,
                items=[
                    ItineraryItemContract(
                        title="Museum", start_time=start, end_time=start + timedelta(hours=2)
                    ),
                    ItineraryItemContract(
                        title="Museum",
                        start_time=start + timedelta(hours=1),
                        end_time=start + timedelta(hours=3),
                    ),
                ],
            )
        ],
    )
    report = validate_itinerary(document)
    assert not report.valid
    assert {diagnostic.code for diagnostic in report.diagnostics} >= {
        "TIME_OVERLAP",
        "DUPLICATE_ACTIVITY",
    }


def test_router_deterministic_and_excludes_ineligible_models() -> None:
    registry = ModelRegistry(
        [
            ModelDescriptor(
                "small", "s1", frozenset({"extract"}), False, 4096, 512, False, quality_rank=2
            ),
            ModelDescriptor(
                "large", "l1", frozenset({"extract"}), True, 8192, 2048, True, quality_rank=1
            ),
            ModelDescriptor(
                "cloud_ok", "c1", frozenset({"extract"}), True, 8192, 2048, False, quality_rank=3
            ),
        ]
    )
    profile = TaskProfile(
        "extract", structured=True, max_input_tokens=4000, output_tokens=1000, allow_local=False
    )
    first = registry.route(profile)
    second = registry.route(profile)
    assert [model.provider for model in first] == ["cloud_ok"]
    assert first == second


def test_request_options_validate_provider_and_bounds() -> None:
    LLMRequestOptions(max_output_tokens=512, top_p=0.8, structured=True).validate_for("groq")
    with pytest.raises(ValueError):
        LLMRequestOptions(top_p=1.2).validate_for("gemini")
    with pytest.raises(ValueError):
        LLMRequestOptions().validate_for("unknown")
