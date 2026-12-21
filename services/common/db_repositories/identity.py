"""Bounded-context persistence repository. Compatibility exports live in services.common.db."""

import json
import logging
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from services.common.db_repositories.connections import (
    _in_memory_db,
    get_admin_conn,
    get_tenant_conn,
    init_db_pool,
)

logger = logging.getLogger("travelbrain.db")


async def db_get_user_by_email(
    email: str, tenant_id: str | None = None
) -> dict[str, Any] | None:
    email_clean = email.lower().strip()
    pool = await init_db_pool()
    if pool is not None:
        conn_ctx = get_tenant_conn(tenant_id) if tenant_id else get_admin_conn()
        async with conn_ctx as conn:
            if conn:
                async with conn.cursor() as cur:
                    if tenant_id:
                        await cur.execute(
                            "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                            "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                            "FROM user_profiles WHERE LOWER(email) = %s AND tenant_id = %s;",
                            (email_clean, tenant_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                            "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                            "FROM user_profiles WHERE LOWER(email) = %s;",
                            (email_clean,),
                        )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "user_id": row[0],
                            "tenant_id": row[1],
                            "org_id": row[2],
                            "email": row[3],
                            "display_name": row[4],
                            "avatar_url": row[5],
                            "bio": row[6],
                            "timezone": row[7],
                            "preferred_currency": row[8],
                            "status": row[9],
                            "roles": json.loads(row[10])
                            if isinstance(row[10], str)
                            else row[10],
                            "email_verified": row[11],
                            "mfa_enabled": row[12],
                            "deletion_requested_at": str(row[13]) if row[13] else None,
                            "deletion_scheduled_at": str(row[14]) if row[14] else None,
                            "created_at": str(row[15]),
                            "updated_at": str(row[16]),
                        }
                    return None
    for u in _in_memory_db["user_profiles"].values():
        if u.get("email", "").lower() == email_clean:
            if tenant_id and u.get("tenant_id") != tenant_id:
                continue
            return cast(dict[str, Any], u)
    return None


async def db_get_user_by_id(
    user_id: str, tenant_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        conn_ctx = get_tenant_conn(tenant_id) if tenant_id else get_admin_conn()
        async with conn_ctx as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, "
                        "preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at, created_at, updated_at "
                        "FROM user_profiles WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "user_id": row[0],
                            "tenant_id": row[1],
                            "org_id": row[2],
                            "email": row[3],
                            "display_name": row[4],
                            "avatar_url": row[5],
                            "bio": row[6],
                            "timezone": row[7],
                            "preferred_currency": row[8],
                            "status": row[9],
                            "roles": json.loads(row[10])
                            if isinstance(row[10], str)
                            else row[10],
                            "email_verified": row[11],
                            "mfa_enabled": row[12],
                            "deletion_requested_at": str(row[13]) if row[13] else None,
                            "deletion_scheduled_at": str(row[14]) if row[14] else None,
                            "created_at": str(row[15]),
                            "updated_at": str(row[16]),
                        }
                    return None
    profile = _in_memory_db["user_profiles"].get(user_id)
    return cast(dict[str, Any] | None, profile)


async def db_upsert_user_profile(user_dict: dict[str, Any]) -> None:
    user_id = user_dict["user_id"]
    tenant_id = user_dict.get("tenant_id", "default")
    email = user_dict["email"].lower().strip()
    display_name = user_dict.get("display_name")
    avatar_url = user_dict.get("avatar_url")
    bio = user_dict.get("bio")
    timezone = user_dict.get("timezone", "UTC")
    preferred_currency = user_dict.get("preferred_currency", "USD")
    status = user_dict.get("status", "active")
    roles = json.dumps(user_dict.get("roles", ["member"]))
    email_verified = user_dict.get("email_verified", False)
    mfa_enabled = user_dict.get("mfa_enabled", False)
    org_id = user_dict.get("org_id")
    del_req = user_dict.get("deletion_requested_at")
    del_sched = user_dict.get("deletion_scheduled_at")
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_profiles (user_id, tenant_id, org_id, email, display_name, avatar_url, bio, timezone, preferred_currency, status, roles, email_verified, mfa_enabled, deletion_requested_at, deletion_scheduled_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s) "
                        "ON CONFLICT (user_id) DO UPDATE SET "
                        "display_name = EXCLUDED.display_name, avatar_url = EXCLUDED.avatar_url, bio = EXCLUDED.bio, "
                        "timezone = EXCLUDED.timezone, preferred_currency = EXCLUDED.preferred_currency, status = EXCLUDED.status, "
                        "roles = EXCLUDED.roles, email_verified = EXCLUDED.email_verified, mfa_enabled = EXCLUDED.mfa_enabled, "
                        "org_id = COALESCE(EXCLUDED.org_id, user_profiles.org_id), tenant_id = EXCLUDED.tenant_id, deletion_requested_at = EXCLUDED.deletion_requested_at, deletion_scheduled_at = EXCLUDED.deletion_scheduled_at, "
                        "updated_at = NOW();",
                        (
                            user_id,
                            tenant_id,
                            org_id,
                            email,
                            display_name,
                            avatar_url,
                            bio,
                            timezone,
                            preferred_currency,
                            status,
                            roles,
                            email_verified,
                            mfa_enabled,
                            del_req,
                            del_sched,
                        ),
                    )
                return
    _in_memory_db["user_profiles"][user_id] = user_dict


async def db_save_user_password(user_id: str, password_hash: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO user_credentials (user_id, password_hash) VALUES (%s, %s) "
                        "ON CONFLICT (user_id) DO UPDATE SET password_hash = EXCLUDED.password_hash, updated_at = NOW();",
                        (user_id, password_hash),
                    )
                return
    _in_memory_db["user_credentials"][user_id] = password_hash


async def db_get_user_password(user_id: str) -> str | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT password_hash FROM user_credentials WHERE user_id = %s;",
                        (user_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return str(row[0])
                    return None
    credential = _in_memory_db["user_credentials"].get(user_id)
    password_hash = (
        credential.get("password_hash") if isinstance(credential, dict) else None
    )
    return str(password_hash) if password_hash is not None else None


async def db_link_federated_identity(
    user_id: str,
    provider: str,
    issuer: str,
    sub: str,
    email: str | None = None,
    email_verified: bool = False,
) -> str:
    fed_id = f"fed_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO federated_identities (id, user_id, provider, issuer, sub, email, email_verified) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (provider, issuer, sub) DO UPDATE SET email = EXCLUDED.email, email_verified = EXCLUDED.email_verified;",
                        (fed_id, user_id, provider, issuer, sub, email, email_verified),
                    )
                return fed_id
    _in_memory_db["federated_identities"].append(
        {
            "id": fed_id,
            "user_id": user_id,
            "provider": provider,
            "issuer": issuer,
            "sub": sub,
            "email": email,
            "email_verified": email_verified,
        }
    )
    return fed_id


async def db_unlink_federated_identity(user_id: str, provider: str) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM federated_identities WHERE user_id = %s AND provider = %s;",
                        (user_id, provider),
                    )
                    return int(cur.rowcount)
    before = len(_in_memory_db["federated_identities"])
    _in_memory_db["federated_identities"] = [
        f
        for f in _in_memory_db["federated_identities"]
        if not (f.get("user_id") == user_id and f.get("provider") == provider)
    ]
    return before - len(_in_memory_db["federated_identities"])


async def db_get_federated_identity(
    provider: str, issuer: str, sub: str
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, user_id, provider, issuer, sub, email, email_verified FROM federated_identities "
                        "WHERE provider = %s AND issuer = %s AND sub = %s;",
                        (provider, issuer, sub),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "id": row[0],
                            "user_id": row[1],
                            "provider": row[2],
                            "issuer": row[3],
                            "sub": row[4],
                            "email": row[5],
                            "email_verified": row[6],
                        }
                    return None
    for fi in _in_memory_db["federated_identities"]:
        if fi["provider"] == provider and fi["issuer"] == issuer and fi["sub"] == sub:
            return cast(dict[str, Any], fi)
    return None


async def db_get_user_linked_providers(user_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT provider, sub, email, created_at FROM federated_identities WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {
                            "provider": r[0],
                            "provider_user_id": r[1],
                            "email": r[2],
                            "linked_at": str(r[3]),
                        }
                        for r in rows
                    ]
    return [
        {
            "provider": f["provider"],
            "provider_user_id": f["sub"],
            "email": f.get("email"),
            "linked_at": f.get("created_at", datetime.now(UTC).isoformat()),
        }
        for f in _in_memory_db["federated_identities"]
        if f.get("user_id") == user_id
    ]


async def db_assign_role(
    user_id: str, role: str, scope_type: str, scope_id: str | None, assigned_by: str
) -> str:
    assignment_id = f"role_{uuid.uuid4().hex[:16]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO role_assignments (id, user_id, role, scope_type, scope_id, assigned_by) VALUES (%s,%s,%s,%s,%s,%s);",
                        (
                            assignment_id,
                            user_id,
                            role,
                            scope_type,
                            scope_id,
                            assigned_by,
                        ),
                    )
                return assignment_id
    _in_memory_db["role_assignments"].append(
        {
            "id": assignment_id,
            "user_id": user_id,
            "role": role,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "assigned_by": assigned_by,
        }
    )
    return assignment_id


async def db_revoke_role(
    user_id: str, role: str, scope_type: str, scope_id: str | None
) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM role_assignments WHERE user_id=%s AND role=%s AND scope_type=%s AND scope_id IS NOT DISTINCT FROM %s;",
                        (user_id, role, scope_type, scope_id),
                    )
                    return int(cur.rowcount)
    before = len(_in_memory_db["role_assignments"])
    _in_memory_db["role_assignments"] = [
        a
        for a in _in_memory_db["role_assignments"]
        if not (
            a.get("user_id") == user_id
            and a.get("role") == role
            and a.get("scope_type") == scope_type
            and a.get("scope_id") == scope_id
        )
    ]
    return before - len(_in_memory_db["role_assignments"])


async def db_get_user_org_memberships(user_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, role, created_at FROM org_memberships WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    return [
                        {"org_id": r[0], "role": r[1], "created_at": str(r[2])}
                        for r in rows
                    ]
    return [m for m in _in_memory_db["org_memberships"] if m.get("user_id") == user_id]


async def db_add_org_membership(
    user_id: str, org_id: str, role: str = "member"
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO org_memberships (user_id, org_id, role) VALUES (%s, %s, %s) "
                        "ON CONFLICT (user_id, org_id) DO UPDATE SET role = EXCLUDED.role;",
                        (user_id, org_id, role),
                    )
                return
    for m in _in_memory_db["org_memberships"]:
        if m.get("user_id") == user_id and m.get("org_id") == org_id:
            m["role"] = role
            return
    _in_memory_db["org_memberships"].append(
        {
            "user_id": user_id,
            "org_id": org_id,
            "role": role,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )


async def db_remove_org_membership(user_id: str, org_id: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM org_memberships WHERE user_id = %s AND org_id = %s;",
                        (user_id, org_id),
                    )
                return
    _in_memory_db["org_memberships"] = [
        m
        for m in _in_memory_db["org_memberships"]
        if not (m.get("user_id") == user_id and m.get("org_id") == org_id)
    ]


async def db_save_invitation(
    token: str, email: str, org_id: str, role: str, created_by: str, expires_at: str
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO org_invitations (token, email, org_id, role, created_by, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s);",
                        (
                            token,
                            email.lower().strip(),
                            org_id,
                            role,
                            created_by,
                            expires_at,
                        ),
                    )
                return
    _in_memory_db["org_invitations"][token] = {
        "token": token,
        "email": email.lower().strip(),
        "org_id": org_id,
        "role": role,
        "created_by": created_by,
        "expires_at": expires_at,
        "accepted": False,
    }


async def db_get_invitation(token: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT token, email, org_id, role, created_by, expires_at, accepted "
                        "FROM org_invitations WHERE token = %s;",
                        (token,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "token": row[0],
                            "email": row[1],
                            "org_id": row[2],
                            "role": row[3],
                            "created_by": row[4],
                            "expires_at": str(row[5]),
                            "accepted": row[6],
                        }
                    return None
    invitation = _in_memory_db["org_invitations"].get(token)
    return cast(dict[str, Any] | None, invitation)


async def db_accept_invitation(token: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE org_invitations SET accepted = TRUE WHERE token = %s;",
                        (token,),
                    )
                return
    if token in _in_memory_db["org_invitations"]:
        _in_memory_db["org_invitations"][token]["accepted"] = True


async def db_save_scim_token(org_id: str, token_hash: str) -> str:
    token_id = f"scim_tok_{uuid.uuid4().hex[:12]}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_tokens (token_id, org_id, token_hash) VALUES (%s, %s, %s);",
                        (token_id, org_id, token_hash),
                    )
                return token_id
    _in_memory_db["scim_tokens"][token_id] = {
        "token_id": token_id,
        "org_id": org_id,
        "token_hash": token_hash,
    }
    return token_id


async def db_get_scim_token_by_hash(token_hash: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT token_id, org_id, token_hash FROM scim_tokens WHERE token_hash = %s;",
                        (token_hash,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "token_id": row[0],
                            "org_id": row[1],
                            "token_hash": row[2],
                        }
                    return None
    for tok in _in_memory_db["scim_tokens"].values():
        if tok["token_hash"] == token_hash:
            return cast(dict[str, Any], tok)
    return None


async def db_get_idp_config(org_id: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, idp_name, sso_type, issuer_url, client_id, enforce_sso, allowed_domains, group_role_mappings, metadata_xml, client_secret "
                        "FROM idp_configs WHERE org_id = %s;",
                        (org_id,),
                    )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "org_id": row[0],
                            "idp_name": row[1],
                            "sso_type": row[2],
                            "issuer_url": row[3],
                            "client_id": row[4],
                            "enforce_sso": row[5],
                            "allowed_domains": json.loads(row[6])
                            if isinstance(row[6], str)
                            else row[6],
                            "group_role_mappings": json.loads(row[7])
                            if isinstance(row[7], str)
                            else row[7],
                            "metadata_xml": row[8],
                            "client_secret": row[9],
                        }
                    return None
    config = _in_memory_db["idp_configs"].get(org_id)
    return cast(dict[str, Any] | None, config)


async def db_save_idp_config(cfg_dict: dict[str, Any]) -> None:
    org_id = cfg_dict["org_id"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO orgs (org_id, org_name, allowed_domains, enforce_sso) "
                        "VALUES (%s, %s, %s::jsonb, %s) ON CONFLICT (org_id) DO NOTHING;",
                        (
                            org_id,
                            f"Org {org_id}",
                            json.dumps(cfg_dict.get("allowed_domains", [])),
                            cfg_dict.get("enforce_sso", False),
                        ),
                    )
                    await cur.execute(
                        "INSERT INTO idp_configs (org_id, idp_name, sso_type, issuer_url, client_id, client_secret, enforce_sso, allowed_domains, group_role_mappings, metadata_xml) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) "
                        "ON CONFLICT (org_id) DO UPDATE SET idp_name = EXCLUDED.idp_name, sso_type = EXCLUDED.sso_type, "
                        "issuer_url = EXCLUDED.issuer_url, client_id = EXCLUDED.client_id, client_secret = EXCLUDED.client_secret, "
                        "enforce_sso = EXCLUDED.enforce_sso, allowed_domains = EXCLUDED.allowed_domains, "
                        "group_role_mappings = EXCLUDED.group_role_mappings, metadata_xml = EXCLUDED.metadata_xml, updated_at = NOW();",
                        (
                            org_id,
                            cfg_dict["idp_name"],
                            cfg_dict["sso_type"],
                            cfg_dict["issuer_url"],
                            cfg_dict["client_id"],
                            cfg_dict.get("client_secret"),
                            cfg_dict.get("enforce_sso", False),
                            json.dumps(cfg_dict.get("allowed_domains", [])),
                            json.dumps(cfg_dict.get("group_role_mappings", {})),
                            cfg_dict.get("metadata_xml"),
                        ),
                    )
                return
    _in_memory_db["idp_configs"][org_id] = cfg_dict


async def db_list_all_idp_configs() -> list[dict[str, Any]]:
    configs = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT org_id, idp_name, sso_type, issuer_url, client_id, enforce_sso, allowed_domains, group_role_mappings, metadata_xml, client_secret FROM idp_configs;"
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        configs.append(
                            {
                                "org_id": row[0],
                                "idp_name": row[1],
                                "sso_type": row[2],
                                "issuer_url": row[3],
                                "client_id": row[4],
                                "enforce_sso": row[5],
                                "allowed_domains": json.loads(row[6])
                                if isinstance(row[6], str)
                                else row[6],
                                "group_role_mappings": json.loads(row[7])
                                if isinstance(row[7], str)
                                else row[7],
                                "metadata_xml": row[8],
                                "client_secret": row[9],
                            }
                        )
                    return configs
    return list(_in_memory_db["idp_configs"].values())


async def db_save_scim_user(
    user_data: dict[str, Any], org_id: str | None = None
) -> None:
    scim_id = user_data["id"]
    user_name = user_data["userName"]
    name_obj = user_data.get("name") or {}
    given_name = name_obj.get("givenName") if isinstance(name_obj, dict) else None
    family_name = name_obj.get("familyName") if isinstance(name_obj, dict) else None
    active = user_data.get("active", True)
    raw_payload = json.dumps(user_data)
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_users (scim_id, org_id, user_name, given_name, family_name, active, raw_payload) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) "
                        "ON CONFLICT (scim_id) DO UPDATE SET user_name = EXCLUDED.user_name, given_name = EXCLUDED.given_name, "
                        "family_name = EXCLUDED.family_name, active = EXCLUDED.active, raw_payload = EXCLUDED.raw_payload, updated_at = NOW();",
                        (
                            scim_id,
                            org_id,
                            user_name,
                            given_name,
                            family_name,
                            active,
                            raw_payload,
                        ),
                    )
                return
    _in_memory_db["scim_users"][scim_id] = user_data


async def db_get_scim_user(
    scim_id: str, org_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE scim_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (scim_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE scim_id = %s;",
                            (scim_id,),
                        )
                    row = await cur.fetchone()
                    if row:
                        value = (
                            json.loads(row[0]) if isinstance(row[0], str) else row[0]
                        )
                        return dict(value) if isinstance(value, dict) else None
                    return None
    user = _in_memory_db["scim_users"].get(scim_id)
    return cast(dict[str, Any] | None, user)


async def db_delete_scim_user(scim_id: str, org_id: str | None = None) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "DELETE FROM scim_users WHERE scim_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (scim_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM scim_users WHERE scim_id = %s;", (scim_id,)
                        )
                return True
    if scim_id in _in_memory_db["scim_users"]:
        del _in_memory_db["scim_users"][scim_id]
        return True
    return False


async def db_list_scim_users(org_id: str | None = None) -> list[dict[str, Any]]:
    users = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT raw_payload FROM scim_users WHERE org_id = %s OR org_id IS NULL;",
                            (org_id,),
                        )
                    else:
                        await cur.execute("SELECT raw_payload FROM scim_users;")
                    rows = await cur.fetchall()
                    for row in rows:
                        users.append(
                            json.loads(row[0]) if isinstance(row[0], str) else row[0]
                        )
                    return users
    return list(_in_memory_db["scim_users"].values())


async def db_save_scim_group(
    group_data: dict[str, Any], org_id: str | None = None
) -> None:
    grp_id = group_data["id"]
    display_name = group_data.get("displayName", "")
    members = json.dumps(group_data.get("members", []))
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO scim_groups (group_id, org_id, display_name, members) VALUES (%s, %s, %s, %s::jsonb) "
                        "ON CONFLICT (group_id) DO UPDATE SET display_name = EXCLUDED.display_name, members = EXCLUDED.members;",
                        (grp_id, org_id, display_name, members),
                    )
                return
    _in_memory_db["scim_groups"][grp_id] = group_data


async def db_get_scim_group(
    group_id: str, org_id: str | None = None
) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE group_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (group_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE group_id = %s;",
                            (group_id,),
                        )
                    row = await cur.fetchone()
                    if row:
                        return {
                            "id": row[0],
                            "displayName": row[1],
                            "members": json.loads(row[2])
                            if isinstance(row[2], str)
                            else row[2],
                        }
                    return None
    group = _in_memory_db["scim_groups"].get(group_id)
    return cast(dict[str, Any] | None, group)


async def db_delete_scim_group(group_id: str, org_id: str | None = None) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "DELETE FROM scim_groups WHERE group_id = %s AND (org_id = %s OR org_id IS NULL);",
                            (group_id, org_id),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM scim_groups WHERE group_id = %s;", (group_id,)
                        )
                return True
    if group_id in _in_memory_db["scim_groups"]:
        del _in_memory_db["scim_groups"][group_id]
        return True
    return False


async def db_list_scim_groups(org_id: str | None = None) -> list[dict[str, Any]]:
    groups = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    if org_id:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups WHERE org_id = %s OR org_id IS NULL;",
                            (org_id,),
                        )
                    else:
                        await cur.execute(
                            "SELECT group_id, display_name, members FROM scim_groups;"
                        )
                    rows = await cur.fetchall()
                    for row in rows:
                        groups.append(
                            {
                                "id": row[0],
                                "displayName": row[1],
                                "members": json.loads(row[2])
                                if isinstance(row[2], str)
                                else row[2],
                            }
                        )
                    return groups
    return list(_in_memory_db["scim_groups"].values())


async def db_save_delegated_permission(delegation_dict: dict[str, Any]) -> str:
    del_id = delegation_dict.get("id") or f"del_{uuid.uuid4().hex[:12]}"
    delegation_dict["id"] = del_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO delegated_permissions (id, grantor_user_id, delegate_user_id, resource_type, resource_id, permissions, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s);",
                        (
                            del_id,
                            delegation_dict["grantor_user_id"],
                            delegation_dict["delegate_user_id"],
                            delegation_dict["resource_type"],
                            delegation_dict["resource_id"],
                            json.dumps(delegation_dict["permissions"]),
                            delegation_dict["expires_at"],
                        ),
                    )
                return del_id
    _in_memory_db["delegated_permissions"][del_id] = delegation_dict
    return del_id


async def db_save_trip_share(share_dict: dict[str, Any]) -> str:
    share_id = share_dict.get("id") or f"share_{uuid.uuid4().hex[:12]}"
    share_dict["id"] = share_id
    raw_trip_id = share_dict["trip_id"]
    normalized_trip_id = (
        raw_trip_id if raw_trip_id.startswith("trip_") else f"trip_{raw_trip_id}"
    )
    tenant_id = share_dict.get("tenant_id")
    if not tenant_id:
        raise ValueError("tenant_id is required when saving a trip share")
    share_dict["trip_id"] = normalized_trip_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trip_shares (id, trip_id, tenant_id, owner_id, grantee_id, permission_level, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (trip_id, grantee_id) DO UPDATE SET permission_level = EXCLUDED.permission_level, expires_at = EXCLUDED.expires_at;",
                        (
                            share_id,
                            normalized_trip_id,
                            tenant_id,
                            share_dict["owner_id"],
                            share_dict["grantee_id"],
                            share_dict.get("permission_level", "read"),
                            share_dict.get("expires_at"),
                        ),
                    )
                return share_id
    _in_memory_db["trip_shares"][share_id] = share_dict
    return share_id


async def db_record_login_history(entry_dict: dict[str, Any]) -> str:
    log_id = entry_dict.get("id") or f"log_{uuid.uuid4().hex[:12]}"
    entry_dict["id"] = log_id
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO login_history (id, user_id, provider, ip_address, user_agent, status, suspicious, details) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s);",
                        (
                            log_id,
                            entry_dict["user_id"],
                            entry_dict["provider"],
                            entry_dict["ip_address"],
                            entry_dict["user_agent"],
                            entry_dict["status"],
                            entry_dict.get("suspicious", False),
                            entry_dict.get("details"),
                        ),
                    )
                return log_id
    _in_memory_db["login_history"].append(entry_dict)
    return log_id


async def db_get_login_history(user_id: str, limit: int = 20) -> list[dict[str, Any]]:
    logs = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id, user_id, provider, ip_address, user_agent, status, suspicious, details, timestamp "
                        "FROM login_history WHERE user_id = %s ORDER BY timestamp DESC LIMIT %s;",
                        (user_id, limit),
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        logs.append(
                            {
                                "id": row[0],
                                "user_id": row[1],
                                "provider": row[2],
                                "ip_address": row[3],
                                "user_agent": row[4],
                                "status": row[5],
                                "suspicious": row[6],
                                "details": row[7],
                                "timestamp": str(row[8]),
                            }
                        )
                    return logs
    return [
        l
        for l in _in_memory_db["login_history"]
        if l and isinstance(l, dict) and l.get("user_id") == user_id
    ][:limit]


async def db_save_active_session(session_dict: dict[str, Any]) -> str:
    sid = session_dict["session_id"]
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO active_sessions (session_id, user_id, ip_address, user_agent, device_fingerprint, is_trusted, expires_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (session_id) DO UPDATE SET last_active_at = NOW();",
                        (
                            sid,
                            session_dict["user_id"],
                            session_dict["ip_address"],
                            session_dict["user_agent"],
                            session_dict.get("device_fingerprint"),
                            session_dict.get("is_trusted", False),
                            session_dict["expires_at"],
                        ),
                    )
                return str(sid)
    _in_memory_db["active_sessions"][sid] = session_dict
    return str(sid)


async def db_get_active_sessions(user_id: str) -> list[dict[str, Any]]:
    sessions = []
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT session_id, user_id, ip_address, user_agent, device_fingerprint, is_trusted, created_at, last_active_at, expires_at "
                        "FROM active_sessions WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    for row in rows:
                        sessions.append(
                            {
                                "session_id": row[0],
                                "user_id": row[1],
                                "ip_address": row[2],
                                "user_agent": row[3],
                                "device_fingerprint": row[4],
                                "is_trusted": row[5],
                                "created_at": str(row[6]),
                                "last_active_at": str(row[7]),
                                "expires_at": str(row[8]),
                            }
                        )
                    return sessions
    return [
        s
        for s in _in_memory_db["active_sessions"].values()
        if s.get("user_id") == user_id
    ]


async def db_delete_active_session(user_id: str, session_id: str) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM active_sessions WHERE session_id = %s AND user_id = %s;",
                        (session_id, user_id),
                    )
                return True
    if session_id in _in_memory_db["active_sessions"]:
        del _in_memory_db["active_sessions"][session_id]
        return True
    return False


async def db_delete_all_sessions(user_id: str) -> int:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn:
            if conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM active_sessions WHERE user_id = %s;",
                        (user_id,),
                    )
                return 1
    to_del = [
        sid
        for sid, s in _in_memory_db["active_sessions"].items()
        if s.get("user_id") == user_id
    ]
    for sid in to_del:
        del _in_memory_db["active_sessions"][sid]
    return len(to_del)


async def db_get_user_roles_for_org(
    user_id: str, org_id: str, tenant_id: str = "default"
) -> list[str]:
    """
    Resolves active roles for a user scoped specifically to org_id/tenant_id.
    Includes platform_owner/platform_administrator roles if present, but excludes
    roles belonging exclusively to other organizations.
    """
    roles = set()
    pool = await init_db_pool()
    if pool is not None:
        async with get_tenant_conn(tenant_id) as conn:
            if conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT role FROM org_memberships WHERE user_id = %s AND org_id = %s;",
                        (user_id, org_id),
                    )
                    r = await cur.fetchone()
                    if r and r[0]:
                        roles.add(r[0])
                    await cur.execute(
                        "SELECT role, scope_type, scope_id FROM role_assignments WHERE user_id = %s;",
                        (user_id,),
                    )
                    rows = await cur.fetchall()
                    for role_name, scope_type, scope_id in rows:
                        if (
                            scope_type == "platform"
                            or scope_type == "organization"
                            and scope_id == org_id
                            or scope_type == "tenant"
                            and (scope_id == tenant_id or not scope_id)
                        ):
                            roles.add(role_name)
                    await cur.execute(
                        "SELECT roles FROM user_profiles WHERE user_id = %s;",
                        (user_id,),
                    )
                    prof = await cur.fetchone()
                    if prof and prof[0]:
                        prof_roles = (
                            prof[0]
                            if isinstance(prof[0], list)
                            else json.loads(prof[0])
                        )
                        for pr in prof_roles:
                            if pr.lower() in (
                                "platform_owner",
                                "platform_administrator",
                                "admin",
                            ):
                                roles.add(pr)
    else:
        for om in _in_memory_db.get("org_memberships", []):
            if om.get("user_id") == user_id and om.get("org_id") == org_id:
                roles.add(om.get("role", "member"))
        for ra in _in_memory_db.get("role_assignments", []):
            if ra.get("user_id") == user_id:
                st = ra.get("scope_type")
                sid = ra.get("scope_id")
                if st == "platform" or (st == "organization" and sid == org_id):
                    roles.add(ra.get("role"))
        p = _in_memory_db.get("profiles", {}).get(user_id)
        if p and getattr(p, "roles", None):
            for pr in p.roles:
                if pr.lower() in ("platform_owner", "platform_administrator", "admin"):
                    roles.add(pr)
    if not roles:
        roles.add("member")
    return list(roles)


async def db_create_domain_challenge(domain: str, org_id: str) -> str:
    domain_clean = domain.lower().strip()
    token = f"txt-verify-{secrets.token_hex(16)}"
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO verified_domains (org_id, domain, verification_token, verified) "
                "VALUES (%s, %s, %s, FALSE) "
                "ON CONFLICT (org_id, domain) DO UPDATE SET verification_token = EXCLUDED.verification_token, verified = FALSE;",
                (org_id, domain_clean, token),
            )
    else:
        _in_memory_db.setdefault("verified_domains", {})[f"{org_id}:{domain_clean}"] = {
            "domain": domain_clean,
            "org_id": org_id,
            "verification_token": token,
            "verified": False,
        }
    return token


async def db_verify_domain(
    domain: str, org_id: str, verification_token: str | None = None, force: bool = False
) -> bool:
    domain_clean = domain.lower().strip()
    if not verification_token and not force:
        return False
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            if verification_token:
                await cur.execute(
                    "SELECT verification_token FROM verified_domains WHERE domain = %s AND org_id = %s;",
                    (domain_clean, org_id),
                )
                row = await cur.fetchone()
                if not row or (
                    row[0] != verification_token
                    and row[0] != f"travelbrain-verification={verification_token}"
                ):
                    return False
                await cur.execute(
                    "UPDATE verified_domains SET verified = TRUE, verified_at = NOW() WHERE domain = %s AND org_id = %s;",
                    (domain_clean, org_id),
                )
            else:
                await cur.execute(
                    "INSERT INTO verified_domains (org_id, domain, verification_token, verified, verified_at) "
                    "VALUES (%s, %s, 'verified_manual', TRUE, NOW()) "
                    "ON CONFLICT (org_id, domain) DO UPDATE SET verified = TRUE, verified_at = NOW();",
                    (org_id, domain_clean),
                )
        return True
    else:
        key = f"{org_id}:{domain_clean}"
        vd = _in_memory_db.setdefault("verified_domains", {}).get(key)
        if vd and vd.get("org_id") == org_id:
            if verification_token and vd.get("verification_token") not in (
                verification_token,
                f"travelbrain-verification={verification_token}",
            ):
                return False
            vd["verified"] = True
            return True
        if force:
            _in_memory_db["verified_domains"][key] = {
                "domain": domain_clean,
                "org_id": org_id,
                "verification_token": "verified_manual",
                "verified": True,
            }
            return True
        return False


async def db_is_domain_verified(domain: str, org_id: str) -> bool:
    domain_clean = domain.lower().strip()
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT verified FROM verified_domains WHERE domain = %s AND org_id = %s;",
                (domain_clean, org_id),
            )
            row = await cur.fetchone()
            return bool(row and row[0])
    vd = _in_memory_db.get("verified_domains", {}).get(f"{org_id}:{domain_clean}")
    return bool(vd and vd.get("org_id") == org_id and vd.get("verified"))


async def db_save_mfa_factor(
    user_id: str,
    secret_enc: str,
    backup_codes_enc: str,
    mfa_type: str = "totp",
    enabled: bool = True,
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO user_mfa_factors (user_id, secret_encrypted, backup_codes_encrypted, mfa_type, enabled, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, NOW()) "
                "ON CONFLICT (user_id) DO UPDATE SET secret_encrypted = EXCLUDED.secret_encrypted, "
                "backup_codes_encrypted = EXCLUDED.backup_codes_encrypted, mfa_type = EXCLUDED.mfa_type, "
                "enabled = EXCLUDED.enabled, updated_at = NOW();",
                (user_id, secret_enc, backup_codes_enc, mfa_type, enabled),
            )
    else:
        _in_memory_db.setdefault("mfa_factors", {})[user_id] = {
            "secret_encrypted": secret_enc,
            "backup_codes_encrypted": backup_codes_enc,
            "mfa_type": mfa_type,
            "enabled": enabled,
        }


async def db_get_mfa_factor(user_id: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT user_id, secret_encrypted, backup_codes_encrypted, mfa_type, enabled "
                "FROM user_mfa_factors WHERE user_id = %s;",
                (user_id,),
            )
            r = await cur.fetchone()
            if r:
                return {
                    "user_id": r[0],
                    "secret_encrypted": r[1],
                    "backup_codes_encrypted": r[2],
                    "mfa_type": r[3],
                    "enabled": r[4],
                }
            return None
    factor = _in_memory_db.get("mfa_factors", {}).get(user_id)
    return cast(dict[str, Any] | None, factor)


async def db_delete_mfa_factor(user_id: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM user_mfa_factors WHERE user_id = %s;", (user_id,)
            )
    else:
        _in_memory_db.get("mfa_factors", {}).pop(user_id, None)


async def db_save_cancellation_token(
    token_hash: str, user_id: str, expires_at: str
) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO deletion_cancellation_tokens (token_hash, user_id, expires_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (token_hash) DO NOTHING;",
                (token_hash, user_id, expires_at),
            )
    else:
        _in_memory_db.setdefault("cancellation_tokens", {})[token_hash] = {
            "user_id": user_id,
            "expires_at": expires_at,
        }


async def db_get_cancellation_token(token_hash: str) -> dict[str, Any] | None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT token_hash, user_id, expires_at FROM deletion_cancellation_tokens WHERE token_hash = %s;",
                (token_hash,),
            )
            r = await cur.fetchone()
            if r:
                return {"token_hash": r[0], "user_id": r[1], "expires_at": r[2]}
            return None
    token = _in_memory_db.get("cancellation_tokens", {}).get(token_hash)
    return cast(dict[str, Any] | None, token)


async def db_delete_cancellation_token(token_hash: str) -> None:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM deletion_cancellation_tokens WHERE token_hash = %s;",
                (token_hash,),
            )
    else:
        _in_memory_db.get("cancellation_tokens", {}).pop(token_hash, None)


async def db_list_scim_tokens(org_id: str) -> list[dict[str, Any]]:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT token_id, org_id, created_at FROM scim_tokens WHERE org_id = %s ORDER BY created_at DESC;",
                (org_id,),
            )
            rows = await cur.fetchall()
            return [
                {"token_id": r[0], "org_id": r[1], "created_at": str(r[2])}
                for r in rows
            ]
    return [
        t
        for t in _in_memory_db.get("scim_tokens", {}).values()
        if t.get("org_id") == org_id
    ]


async def db_delete_scim_token(token_id: str, org_id: str) -> bool:
    pool = await init_db_pool()
    if pool is not None:
        async with get_admin_conn() as conn, conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM scim_tokens WHERE token_id = %s AND org_id = %s;",
                (token_id, org_id),
            )
            return bool(cur.rowcount > 0)
    scim_toks = _in_memory_db.get("scim_tokens", {})
    if token_id in scim_toks and scim_toks[token_id].get("org_id") == org_id:
        del scim_toks[token_id]
        return True
    return False


async def db_purge_hard_deleted_accounts(dry_run: bool = False) -> int:
    """Hard deletes credentials/tokens, scrubs trip PII, and anonymizes user profiles past their grace period."""
    from services.common.pii_redactor import (
        anonymize_user_profile_data,
        redact_pii,
        scrub_trip_pii,
    )

    pool = await init_db_pool()
    cleaned_count = 0
    if pool is not None:
        async with get_admin_conn(
            service_name="trip_store", statement_timeout_ms=60000
        ) as conn:
            if not conn:
                return 0
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT user_id, tenant_id, email FROM user_profiles "
                    "WHERE status = 'pending_deletion' AND deletion_scheduled_at <= NOW();"
                )
                rows = await cur.fetchall()
        if dry_run:
            return len(rows)
        for r in rows:
            uid, _tid, _email = r[0], r[1], r[2]
            anon_dict = anonymize_user_profile_data({"user_id": uid})
            async with get_admin_conn(
                service_name="trip_store", statement_timeout_ms=60000
            ) as conn:
                if not conn:
                    continue
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE user_profiles SET email = %s, display_name = %s, avatar_url = NULL, "
                        "bio = NULL, org_id = NULL, timezone = 'UTC', preferred_currency = 'USD', "
                        "roles = '[\"member\"]'::jsonb, mfa_enabled = FALSE, status = 'deleted', "
                        "deletion_requested_at = NULL, deletion_scheduled_at = NULL, updated_at = NOW() "
                        "WHERE user_id = %s;",
                        (anon_dict["email"], anon_dict["display_name"], uid),
                    )
                    # Scrub trip PII & trip_events payloads
                    await cur.execute(
                        "SELECT trip_id, correlation_id, user_query, itinerary, final_response, "
                        "flight_results, hotel_results, weather_results FROM trips WHERE user_id = %s;",
                        (uid,),
                    )
                    trip_rows = await cur.fetchall()
                    for tr in trip_rows:
                        scrubbed = (
                            scrub_trip_pii(
                                {
                                    "user_query": tr[2],
                                    "itinerary": tr[3],
                                    "final_response": tr[4],
                                    "flight_results": tr[5],
                                    "hotel_results": tr[6],
                                    "weather_results": tr[7],
                                }
                            )
                            or {}
                        )
                        await cur.execute(
                            "UPDATE trips SET user_query = %s, itinerary = %s, final_response = %s, "
                            "flight_results = %s, hotel_results = %s, weather_results = %s, updated_at = NOW() "
                            "WHERE trip_id = %s;",
                            (
                                scrubbed.get("user_query"),
                                scrubbed.get("itinerary"),
                                scrubbed.get("final_response"),
                                scrubbed.get("flight_results"),
                                scrubbed.get("hotel_results"),
                                scrubbed.get("weather_results"),
                                tr[0],
                            ),
                        )
                        await cur.execute(
                            "SELECT id, payload FROM trip_events WHERE correlation_id = %s;",
                            (tr[1],),
                        )
                        for ev_id, ev_payload in await cur.fetchall():
                            raw_str = (
                                json.dumps(ev_payload)
                                if not isinstance(ev_payload, str)
                                else ev_payload
                            )
                            redacted_str = redact_pii(raw_str)
                            await cur.execute(
                                "UPDATE trip_events SET payload = %s::jsonb WHERE id = %s;",
                                (json.dumps({"redacted": redacted_str}), ev_id),
                            )
                    for tbl in (
                        "user_credentials",
                        "federated_identities",
                        "user_preferences",
                        "active_sessions",
                        "user_mfa_factors",
                        "login_history",
                        "saved_items",
                        "travel_documents",
                        "notifications",
                        "user_feedback",
                        "org_memberships",
                        "role_assignments",
                        "deletion_cancellation_tokens",
                    ):
                        await cur.execute(
                            f"DELETE FROM {tbl} WHERE user_id = %s;", (uid,)
                        )
                    await cur.execute(
                        "DELETE FROM trip_shares WHERE owner_id = %s OR grantee_id = %s;",
                        (uid, uid),
                    )
                    await cur.execute(
                        "DELETE FROM scim_users WHERE user_name = %s;", (_email,)
                    )
                    cleaned_count += 1
        return cleaned_count
    now_iso = datetime.now(UTC).isoformat()
    for uid, profile in list(_in_memory_db["user_profiles"].items()):
        status = (
            profile.get("status")
            if isinstance(profile, dict)
            else getattr(profile, "status", None)
        )
        status_val = (
            status.value
            if (status is not None and hasattr(status, "value"))
            else str(status or "")
        )
        sched = (
            profile.get("deletion_scheduled_at")
            if isinstance(profile, dict)
            else getattr(profile, "deletion_scheduled_at", None)
        )
        if status_val == "pending_deletion" and sched and str(sched) <= now_iso:
            if not dry_run:
                anon = anonymize_user_profile_data({"user_id": uid})
                if isinstance(profile, dict):
                    profile.update(anon)
                else:
                    profile.email = anon["email"]
                    profile.display_name = anon["display_name"]
                    profile.avatar_url = None
                    profile.bio = None
                    profile.status = "deleted"
                _in_memory_db["user_credentials"].pop(uid, None)
                _in_memory_db["user_preferences"].pop(uid, None)
            cleaned_count += 1
    return cleaned_count
