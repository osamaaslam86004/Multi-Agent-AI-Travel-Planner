"""Lazy cross-repository dispatch to prevent import cycles.
The dispatcher contains no SQL or persistence policy. It forwards repository-to-repository
calls through the stable facade only when invoked, after all bounded-context modules load.
"""

import contextlib
from typing import Any

__all__ = (
    "calculate_cost",
    "close_db_pool",
    "db_accept_invitation",
    "db_add_budget_entry",
    "db_add_org_membership",
    "db_add_trip_collaborator",
    "db_archive_expired_trips",
    "db_archive_trip",
    "db_assign_role",
    "db_can_access_trip",
    "db_can_access_trip_sync_memory",
    "db_cancel_trip_planning",
    "db_create_and_start_trip_plan",
    "db_create_domain_challenge",
    "db_create_draft_trip",
    "db_create_itinerary_item",
    "db_create_notification",
    "db_create_saved_item",
    "db_create_travel_document",
    "db_create_trip_version",
    "db_create_user_feedback",
    "db_delete_active_session",
    "db_delete_all_sessions",
    "db_delete_budget_entry",
    "db_delete_cancellation_token",
    "db_delete_itinerary_item",
    "db_delete_mfa_factor",
    "db_delete_saved_item",
    "db_delete_scim_group",
    "db_delete_scim_token",
    "db_delete_scim_user",
    "db_delete_travel_document",
    "db_delete_user_preferences",
    "db_duplicate_trip",
    "db_get_active_sessions",
    "db_get_budget_entries",
    "db_get_cancellation_token",
    "db_get_federated_identity",
    "db_get_idp_config",
    "db_get_invitation",
    "db_get_itinerary_items",
    "db_get_login_history",
    "db_get_mfa_factor",
    "db_get_planning_status",
    "db_get_saved_items",
    "db_get_scim_group",
    "db_get_scim_token_by_hash",
    "db_get_scim_user",
    "db_get_trip_collaborators",
    "db_get_trip_detail",
    "db_get_trip_version",
    "db_get_trip_versions",
    "db_get_user_by_email",
    "db_get_user_by_id",
    "db_get_user_linked_providers",
    "db_get_user_org_memberships",
    "db_get_user_password",
    "db_get_user_preferences",
    "db_get_user_roles_for_org",
    "db_get_version_diff",
    "db_get_workflow_attempt",
    "db_health_check",
    "db_is_domain_verified",
    "db_is_event_processed",
    "db_is_workflow_cancelled",
    "db_is_workflow_current",
    "db_link_federated_identity",
    "db_list_all_idp_configs",
    "db_list_scim_groups",
    "db_list_scim_tokens",
    "db_list_scim_users",
    "db_list_travel_documents",
    "db_list_trip_feedback",
    "db_list_trip_provenance",
    "db_list_user_notifications",
    "db_list_user_trips",
    "db_mark_event_processed",
    "db_mark_notification_read",
    "db_move_itinerary_item",
    "db_purge_expired_outbox",
    "db_purge_expired_trip_events",
    "db_purge_hard_deleted_accounts",
    "db_record_ai_generation",
    "db_record_login_history",
    "db_record_provider_provenance",
    "db_record_provider_quality_observation",
    "db_record_provider_usage",
    "db_remove_org_membership",
    "db_remove_trip_collaborator",
    "db_reorder_itinerary_items",
    "db_replica_health_check",
    "db_replication_lag_check",
    "db_restore_trip",
    "db_restore_trip_version",
    "db_retry_trip_planning",
    "db_revoke_role",
    "db_save_active_session",
    "db_save_cancellation_token",
    "db_save_delegated_permission",
    "db_save_idp_config",
    "db_save_invitation",
    "db_save_mfa_factor",
    "db_save_scim_group",
    "db_save_scim_token",
    "db_save_scim_user",
    "db_save_trip_share",
    "db_save_user_password",
    "db_save_user_preferences",
    "db_soft_delete_trip",
    "db_start_trip_planning",
    "db_unlink_federated_identity",
    "db_update_budget_entry",
    "db_update_domain_attempt_state",
    "db_update_itinerary_item",
    "db_update_trip_metadata",
    "db_upsert_user_profile",
    "db_verify_domain",
    "get_admin_conn",
    "get_db_connection",
    "get_db_metrics",
    "get_tenant_conn",
    "get_trip_by_id",
    "init_admin_pool",
    "init_db_pool",
    "record_llm_usage",
    "record_trip_event",
    "relay_outbox",
    "require_trip_permission",
    "transition_trip",
    "upsert_trip_result",
    "write_outbox",
)

_ASYNC_CALLS = frozenset(
    [
        "close_db_pool",
        "db_accept_invitation",
        "db_add_budget_entry",
        "db_add_org_membership",
        "db_add_trip_collaborator",
        "db_archive_expired_trips",
        "db_archive_trip",
        "db_assign_role",
        "db_can_access_trip",
        "db_cancel_trip_planning",
        "db_create_and_start_trip_plan",
        "db_create_domain_challenge",
        "db_create_draft_trip",
        "db_create_itinerary_item",
        "db_create_notification",
        "db_create_saved_item",
        "db_create_travel_document",
        "db_create_trip_version",
        "db_create_user_feedback",
        "db_delete_active_session",
        "db_delete_all_sessions",
        "db_delete_budget_entry",
        "db_delete_cancellation_token",
        "db_delete_itinerary_item",
        "db_delete_mfa_factor",
        "db_delete_saved_item",
        "db_delete_scim_group",
        "db_delete_scim_token",
        "db_delete_scim_user",
        "db_delete_travel_document",
        "db_delete_user_preferences",
        "db_duplicate_trip",
        "db_get_active_sessions",
        "db_get_budget_entries",
        "db_get_cancellation_token",
        "db_get_federated_identity",
        "db_get_idp_config",
        "db_get_invitation",
        "db_get_itinerary_items",
        "db_get_login_history",
        "db_get_mfa_factor",
        "db_get_planning_status",
        "db_get_saved_items",
        "db_get_scim_group",
        "db_get_scim_token_by_hash",
        "db_get_scim_user",
        "db_get_trip_collaborators",
        "db_get_trip_detail",
        "db_get_trip_version",
        "db_get_trip_versions",
        "db_get_user_by_email",
        "db_get_user_by_id",
        "db_get_user_linked_providers",
        "db_get_user_org_memberships",
        "db_get_user_password",
        "db_get_user_preferences",
        "db_get_user_roles_for_org",
        "db_get_version_diff",
        "db_get_workflow_attempt",
        "db_health_check",
        "db_is_domain_verified",
        "db_is_event_processed",
        "db_is_workflow_cancelled",
        "db_is_workflow_current",
        "db_link_federated_identity",
        "db_list_all_idp_configs",
        "db_list_scim_groups",
        "db_list_scim_tokens",
        "db_list_scim_users",
        "db_list_travel_documents",
        "db_list_trip_feedback",
        "db_list_trip_provenance",
        "db_list_user_notifications",
        "db_list_user_trips",
        "db_mark_event_processed",
        "db_mark_notification_read",
        "db_move_itinerary_item",
        "db_purge_expired_outbox",
        "db_purge_expired_trip_events",
        "db_purge_hard_deleted_accounts",
        "db_record_ai_generation",
        "db_record_login_history",
        "db_record_provider_provenance",
        "db_record_provider_quality_observation",
        "db_record_provider_usage",
        "db_remove_org_membership",
        "db_remove_trip_collaborator",
        "db_reorder_itinerary_items",
        "db_replica_health_check",
        "db_replication_lag_check",
        "db_restore_trip",
        "db_restore_trip_version",
        "db_retry_trip_planning",
        "db_revoke_role",
        "db_save_active_session",
        "db_save_cancellation_token",
        "db_save_delegated_permission",
        "db_save_idp_config",
        "db_save_invitation",
        "db_save_mfa_factor",
        "db_save_scim_group",
        "db_save_scim_token",
        "db_save_scim_user",
        "db_save_trip_share",
        "db_save_user_password",
        "db_save_user_preferences",
        "db_soft_delete_trip",
        "db_start_trip_planning",
        "db_unlink_federated_identity",
        "db_update_budget_entry",
        "db_update_domain_attempt_state",
        "db_update_itinerary_item",
        "db_update_trip_metadata",
        "db_upsert_user_profile",
        "db_verify_domain",
        "get_admin_conn",
        "get_db_connection",
        "get_tenant_conn",
        "get_trip_by_id",
        "init_admin_pool",
        "init_db_pool",
        "record_llm_usage",
        "record_trip_event",
        "relay_outbox",
        "require_trip_permission",
        "transition_trip",
        "upsert_trip_result",
        "write_outbox",
    ]
)
_SYNC_CALLS = frozenset(["calculate_cost", "db_can_access_trip_sync_memory", "get_db_metrics"])
_CONTEXT_MANAGERS = frozenset(["get_admin_conn", "get_db_connection", "get_tenant_conn"])


def _make_context_dispatch(name: str) -> Any:
    @contextlib.asynccontextmanager
    async def _context_dispatch(*args: Any, **kwargs: Any) -> Any:
        from services.common import db as facade

        async with getattr(facade, name)(*args, **kwargs) as value:
            yield value

    _context_dispatch.__name__ = name
    return _context_dispatch


def _make_async_dispatch(name: str) -> Any:
    async def _async_dispatch(*args: Any, **kwargs: Any) -> Any:
        from services.common import db as facade

        return await getattr(facade, name)(*args, **kwargs)

    _async_dispatch.__name__ = name
    return _async_dispatch


def _make_sync_dispatch(name: str) -> Any:
    def _sync_dispatch(*args: Any, **kwargs: Any) -> Any:
        from services.common import db as facade

        return getattr(facade, name)(*args, **kwargs)

    _sync_dispatch.__name__ = name
    return _sync_dispatch


calculate_cost = _make_sync_dispatch("calculate_cost")
close_db_pool = _make_async_dispatch("close_db_pool")
db_accept_invitation = _make_async_dispatch("db_accept_invitation")
db_add_budget_entry = _make_async_dispatch("db_add_budget_entry")
db_add_org_membership = _make_async_dispatch("db_add_org_membership")
db_add_trip_collaborator = _make_async_dispatch("db_add_trip_collaborator")
db_archive_expired_trips = _make_async_dispatch("db_archive_expired_trips")
db_archive_trip = _make_async_dispatch("db_archive_trip")
db_assign_role = _make_async_dispatch("db_assign_role")
db_can_access_trip = _make_async_dispatch("db_can_access_trip")
db_can_access_trip_sync_memory = _make_sync_dispatch("db_can_access_trip_sync_memory")
db_cancel_trip_planning = _make_async_dispatch("db_cancel_trip_planning")
db_create_and_start_trip_plan = _make_async_dispatch("db_create_and_start_trip_plan")
db_create_domain_challenge = _make_async_dispatch("db_create_domain_challenge")
db_create_draft_trip = _make_async_dispatch("db_create_draft_trip")
db_create_itinerary_item = _make_async_dispatch("db_create_itinerary_item")
db_create_notification = _make_async_dispatch("db_create_notification")
db_create_saved_item = _make_async_dispatch("db_create_saved_item")
db_create_travel_document = _make_async_dispatch("db_create_travel_document")
db_create_trip_version = _make_async_dispatch("db_create_trip_version")
db_create_user_feedback = _make_async_dispatch("db_create_user_feedback")
db_delete_active_session = _make_async_dispatch("db_delete_active_session")
db_delete_all_sessions = _make_async_dispatch("db_delete_all_sessions")
db_delete_budget_entry = _make_async_dispatch("db_delete_budget_entry")
db_delete_cancellation_token = _make_async_dispatch("db_delete_cancellation_token")
db_delete_itinerary_item = _make_async_dispatch("db_delete_itinerary_item")
db_delete_mfa_factor = _make_async_dispatch("db_delete_mfa_factor")
db_delete_saved_item = _make_async_dispatch("db_delete_saved_item")
db_delete_scim_group = _make_async_dispatch("db_delete_scim_group")
db_delete_scim_token = _make_async_dispatch("db_delete_scim_token")
db_delete_scim_user = _make_async_dispatch("db_delete_scim_user")
db_delete_travel_document = _make_async_dispatch("db_delete_travel_document")
db_delete_user_preferences = _make_async_dispatch("db_delete_user_preferences")
db_duplicate_trip = _make_async_dispatch("db_duplicate_trip")
db_get_active_sessions = _make_async_dispatch("db_get_active_sessions")
db_get_budget_entries = _make_async_dispatch("db_get_budget_entries")
db_get_cancellation_token = _make_async_dispatch("db_get_cancellation_token")
db_get_federated_identity = _make_async_dispatch("db_get_federated_identity")
db_get_idp_config = _make_async_dispatch("db_get_idp_config")
db_get_invitation = _make_async_dispatch("db_get_invitation")
db_get_itinerary_items = _make_async_dispatch("db_get_itinerary_items")
db_get_login_history = _make_async_dispatch("db_get_login_history")
db_get_mfa_factor = _make_async_dispatch("db_get_mfa_factor")
db_get_planning_status = _make_async_dispatch("db_get_planning_status")
db_get_saved_items = _make_async_dispatch("db_get_saved_items")
db_get_scim_group = _make_async_dispatch("db_get_scim_group")
db_get_scim_token_by_hash = _make_async_dispatch("db_get_scim_token_by_hash")
db_get_scim_user = _make_async_dispatch("db_get_scim_user")
db_get_trip_collaborators = _make_async_dispatch("db_get_trip_collaborators")
db_get_trip_detail = _make_async_dispatch("db_get_trip_detail")
db_get_trip_version = _make_async_dispatch("db_get_trip_version")
db_get_trip_versions = _make_async_dispatch("db_get_trip_versions")
db_get_user_by_email = _make_async_dispatch("db_get_user_by_email")
db_get_user_by_id = _make_async_dispatch("db_get_user_by_id")
db_get_user_linked_providers = _make_async_dispatch("db_get_user_linked_providers")
db_get_user_org_memberships = _make_async_dispatch("db_get_user_org_memberships")
db_get_user_password = _make_async_dispatch("db_get_user_password")
db_get_user_preferences = _make_async_dispatch("db_get_user_preferences")
db_delete_user_preferences = _make_async_dispatch("db_delete_user_preferences")
db_get_user_roles_for_org = _make_async_dispatch("db_get_user_roles_for_org")
db_get_version_diff = _make_async_dispatch("db_get_version_diff")
db_get_workflow_attempt = _make_async_dispatch("db_get_workflow_attempt")
db_health_check = _make_async_dispatch("db_health_check")
db_is_domain_verified = _make_async_dispatch("db_is_domain_verified")
db_is_event_processed = _make_async_dispatch("db_is_event_processed")
db_is_workflow_cancelled = _make_async_dispatch("db_is_workflow_cancelled")
db_is_workflow_current = _make_async_dispatch("db_is_workflow_current")
db_link_federated_identity = _make_async_dispatch("db_link_federated_identity")
db_list_all_idp_configs = _make_async_dispatch("db_list_all_idp_configs")
db_list_scim_groups = _make_async_dispatch("db_list_scim_groups")
db_list_scim_tokens = _make_async_dispatch("db_list_scim_tokens")
db_list_scim_users = _make_async_dispatch("db_list_scim_users")
db_list_travel_documents = _make_async_dispatch("db_list_travel_documents")
db_list_trip_feedback = _make_async_dispatch("db_list_trip_feedback")
db_list_trip_provenance = _make_async_dispatch("db_list_trip_provenance")
db_list_user_notifications = _make_async_dispatch("db_list_user_notifications")
db_list_user_trips = _make_async_dispatch("db_list_user_trips")
db_mark_event_processed = _make_async_dispatch("db_mark_event_processed")
db_mark_notification_read = _make_async_dispatch("db_mark_notification_read")
db_move_itinerary_item = _make_async_dispatch("db_move_itinerary_item")
db_purge_expired_outbox = _make_async_dispatch("db_purge_expired_outbox")
db_purge_expired_trip_events = _make_async_dispatch("db_purge_expired_trip_events")
db_purge_hard_deleted_accounts = _make_async_dispatch("db_purge_hard_deleted_accounts")
db_record_ai_generation = _make_async_dispatch("db_record_ai_generation")
db_record_login_history = _make_async_dispatch("db_record_login_history")
db_record_provider_provenance = _make_async_dispatch("db_record_provider_provenance")
db_record_provider_quality_observation = _make_async_dispatch(
    "db_record_provider_quality_observation"
)
db_record_provider_usage = _make_async_dispatch("db_record_provider_usage")
db_remove_org_membership = _make_async_dispatch("db_remove_org_membership")
db_remove_trip_collaborator = _make_async_dispatch("db_remove_trip_collaborator")
db_reorder_itinerary_items = _make_async_dispatch("db_reorder_itinerary_items")
db_replica_health_check = _make_async_dispatch("db_replica_health_check")
db_replication_lag_check = _make_async_dispatch("db_replication_lag_check")
db_restore_trip = _make_async_dispatch("db_restore_trip")
db_restore_trip_version = _make_async_dispatch("db_restore_trip_version")
db_retry_trip_planning = _make_async_dispatch("db_retry_trip_planning")
db_revoke_role = _make_async_dispatch("db_revoke_role")
db_save_active_session = _make_async_dispatch("db_save_active_session")
db_save_cancellation_token = _make_async_dispatch("db_save_cancellation_token")
db_save_delegated_permission = _make_async_dispatch("db_save_delegated_permission")
db_save_idp_config = _make_async_dispatch("db_save_idp_config")
db_save_invitation = _make_async_dispatch("db_save_invitation")
db_save_mfa_factor = _make_async_dispatch("db_save_mfa_factor")
db_save_scim_group = _make_async_dispatch("db_save_scim_group")
db_save_scim_token = _make_async_dispatch("db_save_scim_token")
db_save_scim_user = _make_async_dispatch("db_save_scim_user")
db_save_trip_share = _make_async_dispatch("db_save_trip_share")
db_save_user_password = _make_async_dispatch("db_save_user_password")
db_save_user_preferences = _make_async_dispatch("db_save_user_preferences")
db_soft_delete_trip = _make_async_dispatch("db_soft_delete_trip")
db_start_trip_planning = _make_async_dispatch("db_start_trip_planning")
db_unlink_federated_identity = _make_async_dispatch("db_unlink_federated_identity")
db_update_budget_entry = _make_async_dispatch("db_update_budget_entry")
db_update_domain_attempt_state = _make_async_dispatch("db_update_domain_attempt_state")
db_update_itinerary_item = _make_async_dispatch("db_update_itinerary_item")
db_update_trip_metadata = _make_async_dispatch("db_update_trip_metadata")
db_upsert_user_profile = _make_async_dispatch("db_upsert_user_profile")
db_verify_domain = _make_async_dispatch("db_verify_domain")
get_admin_conn = _make_context_dispatch("get_admin_conn")
get_db_connection = _make_context_dispatch("get_db_connection")
get_db_metrics = _make_sync_dispatch("get_db_metrics")
get_tenant_conn = _make_context_dispatch("get_tenant_conn")
get_trip_by_id = _make_async_dispatch("get_trip_by_id")
init_admin_pool = _make_async_dispatch("init_admin_pool")
init_db_pool = _make_async_dispatch("init_db_pool")
record_llm_usage = _make_async_dispatch("record_llm_usage")
record_trip_event = _make_async_dispatch("record_trip_event")
relay_outbox = _make_async_dispatch("relay_outbox")
require_trip_permission = _make_async_dispatch("require_trip_permission")
transition_trip = _make_async_dispatch("transition_trip")
upsert_trip_result = _make_async_dispatch("upsert_trip_result")
write_outbox = _make_async_dispatch("write_outbox")


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(name)
    if name in _CONTEXT_MANAGERS:
        return _make_context_dispatch(name)
    if name in _ASYNC_CALLS:
        return _make_async_dispatch(name)
    if name in _SYNC_CALLS:
        return _make_sync_dispatch(name)
    raise AttributeError(name)
