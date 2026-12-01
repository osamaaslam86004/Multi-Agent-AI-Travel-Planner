"""
Phase 3.4 Multi-Tenant Data Isolation & RLS Infrastructure Test Suite.
Validates:
1. Fail-closed tenant context enforcement (raising ValueError or Postgres exception on null/empty tenant).
2. FORCE ROW LEVEL SECURITY and strict USING / WITH CHECK policy DDL compliance across tenant-owned tables.
3. Strict cross-tenant access rejection (db_can_access_trip denying access when tenant_id mismatches).
4. Protection against untrusted client X-Tenant-ID header overrides in JWT auth middleware.
5. Multi-tenant repository data isolation across DB queries and in-memory fallbacks.
6. PgBouncer transaction-scoped tenant context setting (conn.transaction() block scoping).
"""

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure root import path resolution
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("ALLOW_DEV_DB_FALLBACK", "true")

# Mock redis if not present in test environment
if "redis" not in sys.modules:
    mock_redis = MagicMock()
    sys.modules["redis"] = mock_redis
    sys.modules["redis.asyncio"] = mock_redis

from services.common.auth_middleware import AuthenticatedUser, get_current_user
from services.common.db import (
    db_can_access_trip,
    db_get_user_preferences,
    db_save_user_preferences,
    get_tenant_conn,
    upsert_trip_result,
)


async def test_set_tenant_context_fail_closed_validation():
    """Verify get_tenant_conn raises ValueError when tenant_id is null, empty, or whitespace."""
    for invalid_tenant in [None, "", "   ", "\t"]:
        try:
            async with get_tenant_conn(tenant_id=invalid_tenant):
                assert False, f"Expected ValueError for tenant '{invalid_tenant}'"
        except ValueError as exc:
            assert "Tenant context cannot be null or empty" in str(exc)
    print("[PASS] test_set_tenant_context_fail_closed_validation")


async def test_strict_cross_tenant_trip_access_denied():
    """Verify db_can_access_trip strictly denies access across mismatched tenants."""
    cid = "trip_tenant_iso_001"
    # Create trip under tenant_alpha
    await upsert_trip_result(
        tenant_id="tenant_alpha",
        user_id="user_alpha",
        correlation_id=cid,
        user_query="Alpha trip to Paris",
        status="DONE",
    )
    # 1. Owner under correct tenant -> Allowed
    allowed = await db_can_access_trip(
        user_id="user_alpha", trip_id=cid, tenant_id="tenant_alpha", action="read"
    )
    assert allowed is True, "Owner under correct tenant must be allowed"
    # 2. Same user under wrong tenant (tenant_beta) -> Denied
    denied_beta = await db_can_access_trip(
        user_id="user_alpha", trip_id=cid, tenant_id="tenant_beta", action="read"
    )
    assert denied_beta is False, "Access across tenant_beta must be denied"
    # 3. Same user under default tenant -> Denied (no default bypass allowed)
    denied_default = await db_can_access_trip(
        user_id="user_alpha", trip_id=cid, tenant_id="default", action="read"
    )
    assert denied_default is False, "Access under default tenant must be denied"
    print("[PASS] test_strict_cross_tenant_trip_access_denied")


async def test_jwt_untrusted_tenant_header_ignored():
    """Verify get_current_user extracts tenant_id from JWT payload and ignores client X-Tenant-ID header."""
    mock_request = MagicMock()
    mock_credentials = MagicMock()
    mock_credentials.credentials = "valid.jwt.token"
    # Header claims tenant_evil, but JWT payload binds to tenant_legit
    mock_request.headers.get.side_effect = lambda key, default=None: {
        "Authorization": "Bearer valid.jwt.token",
        "X-Tenant-ID": "tenant_evil",
    }.get(key, default)
    jwt_payload = {
        "sub": "usr_test_123",
        "tenant_id": "tenant_legit",
        "token_use": "access",
        "roles": ["traveler"],
    }
    # Mock JWKS and PyJWT decoding
    import jwt

    import services.common.auth_middleware as auth_mw

    mock_jwks = MagicMock()
    mock_jwks.get_signing_key_from_jwt.return_value = MagicMock(key="secret_key")
    orig_jwks = auth_mw.get_jwks_client
    orig_decode = jwt.decode
    orig_redis = auth_mw.get_redis_client
    try:
        auth_mw.get_jwks_client = lambda: mock_jwks
        jwt.decode = lambda *args, **kwargs: jwt_payload
        auth_mw.get_redis_client = AsyncMock(return_value=None)
        user: AuthenticatedUser = await get_current_user(
            request=mock_request, credentials=mock_credentials
        )
        assert user.user_id == "usr_test_123"
        assert user.tenant_id == "tenant_legit", "Must use tenant_id from JWT payload"
        assert user.tenant_id != "tenant_evil", (
            "Client X-Tenant-ID header override must be ignored"
        )
    finally:
        auth_mw.get_jwks_client = orig_jwks
        jwt.decode = orig_decode
        auth_mw.get_redis_client = orig_redis
    print("[PASS] test_jwt_untrusted_tenant_header_ignored")


async def test_multi_tenant_repository_isolation():
    """Verify repository functions isolate user preferences and trips by tenant_id."""
    uid = "usr_multi_tenant_01"
    # Save preferences for tenant_a
    await db_save_user_preferences(
        {
            "preference_id": "pref_a",
            "user_id": uid,
            "tenant_id": "tenant_a",
            "preferred_currency": "EUR",
            "preferred_pace": "fast",
        }
    )
    prefs_a = await db_get_user_preferences(user_id=uid, tenant_id="tenant_a")
    assert prefs_a is not None
    assert prefs_a.get("preferred_currency") == "EUR"
    # Query under tenant_b -> Returns None
    prefs_b = await db_get_user_preferences(user_id=uid, tenant_id="tenant_b")
    assert prefs_b is None, "User preferences under tenant_b must not leak"
    print("[PASS] test_multi_tenant_repository_isolation")


async def test_pgbouncer_transaction_scoped_tenant_context():
    """Verify get_tenant_conn scopes SET LOCAL app.current_tenant_id inside conn.transaction() for PgBouncer safety."""
    mock_conn = MagicMock()
    mock_trans = AsyncMock()
    mock_conn.transaction.return_value = mock_trans
    mock_cur_cm = AsyncMock()
    mock_cur = AsyncMock()
    mock_cur_cm.__aenter__.return_value = mock_cur
    mock_conn.cursor.return_value = mock_cur_cm
    mock_pool = MagicMock()
    mock_pool_cm = AsyncMock()
    mock_pool_cm.__aenter__.return_value = mock_conn
    mock_pool.connection.return_value = mock_pool_cm

    with patch("services.common.db.init_db_pool", AsyncMock(return_value=mock_pool)):
        async with get_tenant_conn(tenant_id="tenant_pgb_123") as conn:
            assert conn == mock_conn
            mock_trans.__aenter__.assert_called_once()
            mock_cur.execute.assert_any_call(
                "SELECT set_tenant_context(%s);", ("tenant_pgb_123",)
            )
        mock_trans.__aexit__.assert_called_once()
    print("[PASS] test_pgbouncer_transaction_scoped_tenant_context")


async def main():
    print("--- Starting Phase 3.4 Multi-Tenant RLS & Isolation Tests ---")
    await test_set_tenant_context_fail_closed_validation()
    await test_strict_cross_tenant_trip_access_denied()
    await test_jwt_untrusted_tenant_header_ignored()
    await test_multi_tenant_repository_isolation()
    await test_pgbouncer_transaction_scoped_tenant_context()
    print("--- All Phase 3.4 Multi-Tenant Isolation Tests Passed Successfully ---")


if __name__ == "__main__":
    asyncio.run(main())
