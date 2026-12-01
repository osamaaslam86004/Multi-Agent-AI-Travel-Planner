import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("APP_ENVIRONMENT", "development")
os.environ.setdefault("ALLOW_DEV_DB_FALLBACK", "true")
"""
Comprehensive Unit & Integration Test Suite for Phase 3.3 Domain Model Expansion.
Validates Pydantic Models and Repository CRUD / Query operations for all 10 domain entities:
User Preferences, Trip Versions, Trip Collaborators, Itinerary Items, Budget Entries,
Saved Items, Travel Documents, Notifications, User Feedback, and Provider Provenance.
"""
import asyncio

from services.common.db import (
    db_add_budget_entry,
    db_add_trip_collaborator,
    db_create_itinerary_item,
    db_create_notification,
    db_create_saved_item,
    db_create_travel_document,
    db_create_trip_version,
    db_create_user_feedback,
    db_delete_budget_entry,
    db_delete_itinerary_item,
    db_delete_saved_item,
    db_delete_travel_document,
    db_get_budget_entries,
    db_get_itinerary_items,
    db_get_saved_items,
    db_get_trip_collaborators,
    db_get_trip_version,
    db_get_trip_versions,
    db_get_user_preferences,
    db_list_travel_documents,
    db_list_trip_feedback,
    db_list_trip_provenance,
    db_list_user_notifications,
    db_mark_notification_read,
    db_record_provider_provenance,
    db_remove_trip_collaborator,
    db_save_user_preferences,
    db_update_budget_entry,
    db_update_itinerary_item,
)
from services.common.models import (
    BudgetEntry,
    ItineraryItem,
    Notification,
    ProviderProvenance,
    SavedItem,
    TravelDocument,
    TripCollaborator,
    TripVersion,
    UserFeedback,
    UserPreferences,
)


async def test_user_preferences_model_and_crud():
    """Verify UserPreferences Pydantic schema validation and repository CRUD."""
    prefs = UserPreferences(
        preference_id="pref_usr_101",
        user_id="usr_101",
        tenant_id="tenant_alpha",
        preferred_currency="EUR",
        preferred_pace="fast",
        budget_tier="luxury",
        dietary_restrictions=["vegetarian", "nut-free"],
        preferred_airlines=["LH", "BA"],
        preferred_hotel_chains=["Marriott"],
        accessibility_needs=["wheelchair"],
    )
    assert prefs.preference_id == "pref_usr_101"
    assert prefs.budget_tier == "luxury"
    await db_save_user_preferences(prefs.model_dump())
    retrieved = await db_get_user_preferences("usr_101", tenant_id="tenant_alpha")
    assert retrieved is not None
    assert retrieved["user_id"] == "usr_101"
    assert retrieved["preferred_currency"] == "EUR"


async def test_trip_versions_model_and_crud():
    """Verify TripVersion Pydantic schema validation and repository CRUD."""
    version_data = {
        "version_id": "ver_trip_555_1",
        "trip_id": "trip_555",
        "tenant_id": "tenant_alpha",
        "version_number": 1,
        "snapshot_payload": {"days": [{"day": 1, "title": "Arrival"}]},
        "change_summary": "Initial draft itinerary",
        "created_by": "usr_101",
    }
    ver_model = TripVersion(**version_data)
    assert ver_model.version_number == 1
    vid = await db_create_trip_version(ver_model.model_dump())
    assert vid == "ver_trip_555_1"
    versions = await db_get_trip_versions("trip_555", tenant_id="tenant_alpha")
    assert len(versions) >= 1
    assert versions[0]["version_number"] == 1
    single_ver = await db_get_trip_version("trip_555", 1, tenant_id="tenant_alpha")
    assert single_ver is not None
    assert single_ver["change_summary"] == "Initial draft itinerary"


async def test_trip_collaborators_model_and_crud():
    """Verify TripCollaborator Pydantic schema and collaboration operations."""
    collab = TripCollaborator(
        trip_id="trip_555",
        user_id="usr_202",
        tenant_id="tenant_alpha",
        role="editor",
        invited_by="usr_101",
    )
    assert collab.role == "editor"
    await db_add_trip_collaborator(
        trip_id=collab.trip_id,
        user_id=collab.user_id,
        role=collab.role,
        invited_by=collab.invited_by,
        tenant_id=collab.tenant_id,
    )
    collabs = await db_get_trip_collaborators("trip_555", tenant_id="tenant_alpha")
    assert any(c["user_id"] == "usr_202" and c["role"] == "editor" for c in collabs)
    await db_remove_trip_collaborator("trip_555", "usr_202", tenant_id="tenant_alpha")
    after_collabs = await db_get_trip_collaborators(
        "trip_555", tenant_id="tenant_alpha"
    )
    assert not any(c["user_id"] == "usr_202" for c in after_collabs)


async def test_itinerary_items_model_and_crud():
    """Verify ItineraryItem Pydantic schema and complete lifecycle (Create, Read, Update, Delete)."""
    item_dict = {
        "item_id": "item_tokyo_01",
        "trip_id": "trip_555",
        "tenant_id": "tenant_alpha",
        "day_number": 1,
        "sort_order": 1,
        "title": "Flight to Haneda",
        "description": "JAL Flight JL005",
        "category": "flight",
        "location_name": "Tokyo Haneda Airport",
        "estimated_cost": 1200.0,
        "currency": "USD",
        "booking_reference": "JAL12345",
    }
    item_model = ItineraryItem(**item_dict)
    assert item_model.category == "flight"
    item_id = await db_create_itinerary_item(item_model.model_dump())
    assert item_id == "item_tokyo_01"
    items = await db_get_itinerary_items("trip_555", tenant_id="tenant_alpha")
    assert len(items) >= 1
    assert items[0]["title"] == "Flight to Haneda"
    updated = await db_update_itinerary_item(
        "item_tokyo_01",
        {"title": "Flight to Haneda (Confirmed)"},
        tenant_id="tenant_alpha",
    )
    assert updated is True
    items_after = await db_get_itinerary_items("trip_555", tenant_id="tenant_alpha")
    assert any(i["title"] == "Flight to Haneda (Confirmed)" for i in items_after)
    deleted = await db_delete_itinerary_item("item_tokyo_01", tenant_id="tenant_alpha")
    assert deleted is True


async def test_budget_entries_model_and_crud():
    """Verify BudgetEntry Pydantic schema and lifecycle operations."""
    b_entry = BudgetEntry(
        entry_id="b_001",
        trip_id="trip_555",
        tenant_id="tenant_alpha",
        category="lodging",
        allocated_amount=1500.0,
        actual_amount=1400.0,
        currency="USD",
        notes="Park Hyatt Tokyo",
    )
    assert b_entry.allocated_amount == 1500.0
    eid = await db_add_budget_entry(b_entry.model_dump())
    assert eid == "b_001"
    entries = await db_get_budget_entries("trip_555", tenant_id="tenant_alpha")
    assert len(entries) >= 1
    assert entries[0]["category"] == "lodging"
    updated = await db_update_budget_entry(
        "b_001", {"actual_amount": 1450.0}, tenant_id="tenant_alpha"
    )
    assert updated is True
    deleted = await db_delete_budget_entry("b_001", tenant_id="tenant_alpha")
    assert deleted is True


async def test_saved_items_model_and_crud():
    """Verify SavedItem Pydantic schema and operations."""
    saved = SavedItem(
        saved_id="saved_hotel_777",
        user_id="usr_101",
        tenant_id="tenant_alpha",
        item_type="hotel",
        title="Ryokan Inn Kyoto",
        payload={"city": "Kyoto", "price_per_night": 250},
        tags=["luxury", "traditional"],
    )
    assert saved.item_type == "hotel"
    sid = await db_create_saved_item(saved.model_dump())
    assert sid == "saved_hotel_777"
    items = await db_get_saved_items("usr_101", tenant_id="tenant_alpha")
    assert any(s["saved_id"] == "saved_hotel_777" for s in items)
    deleted = await db_delete_saved_item(
        "saved_hotel_777", "usr_101", tenant_id="tenant_alpha"
    )
    assert deleted is True


async def test_travel_documents_notifications_feedback_provenance():
    """Verify TravelDocument, Notification, UserFeedback, and ProviderProvenance."""
    # Travel Document
    doc = TravelDocument(
        doc_id="doc_pass_99",
        user_id="usr_101",
        trip_id="trip_555",
        tenant_id="tenant_alpha",
        doc_type="passport",
        title="US Passport",
        file_path="/docs/passport.pdf",
    )
    did = await db_create_travel_document(doc.model_dump())
    assert did == "doc_pass_99"
    docs = await db_list_travel_documents(
        "usr_101", trip_id="trip_555", tenant_id="tenant_alpha"
    )
    assert len(docs) >= 1
    await db_delete_travel_document("doc_pass_99", "usr_101", tenant_id="tenant_alpha")
    # Notification
    notif = Notification(
        notification_id="notif_1001",
        user_id="usr_101",
        tenant_id="tenant_alpha",
        type="trip_shared",
        title="Trip Shared",
        body="User 102 shared a trip with you",
    )
    nid = await db_create_notification(notif.model_dump())
    assert nid == "notif_1001"
    notifs = await db_list_user_notifications(
        "usr_101", unread_only=True, tenant_id="tenant_alpha"
    )
    assert len(notifs) >= 1
    marked = await db_mark_notification_read(
        "notif_1001", "usr_101", tenant_id="tenant_alpha"
    )
    assert marked is True
    # User Feedback
    fb = UserFeedback(
        feedback_id="fb_9001",
        user_id="usr_101",
        trip_id="trip_555",
        tenant_id="tenant_alpha",
        rating=5,
        comments="Outstanding AI itinerary generation!",
        generation_quality_score=0.98,
    )
    fid = await db_create_user_feedback(fb.model_dump())
    assert fid == "fb_9001"
    fbs = await db_list_trip_feedback("trip_555", tenant_id="tenant_alpha")
    assert len(fbs) >= 1
    assert fbs[0]["rating"] == 5
    # Provider Provenance
    prov = ProviderProvenance(
        provenance_id="prov_av_001",
        trip_id="trip_555",
        tenant_id="tenant_alpha",
        provider_name="aviationstack",
        domain="flight",
        fetch_status="live",
        latency_ms=142.5,
        raw_payload_hash="abc123hash",
    )
    pid = await db_record_provider_provenance(prov.model_dump())
    assert pid == "prov_av_001"
    provs = await db_list_trip_provenance("trip_555", tenant_id="tenant_alpha")
    assert len(provs) >= 1
    assert provs[0]["provider_name"] == "aviationstack"


async def main():
    await test_user_preferences_model_and_crud()
    await test_trip_versions_model_and_crud()
    await test_trip_collaborators_model_and_crud()
    await test_itinerary_items_model_and_crud()
    await test_budget_entries_model_and_crud()
    await test_saved_items_model_and_crud()
    await test_travel_documents_notifications_feedback_provenance()
    print("All Phase 3.3 Domain Expansion unit tests passed successfully!")


if __name__ == "__main__":
    asyncio.run(main())
