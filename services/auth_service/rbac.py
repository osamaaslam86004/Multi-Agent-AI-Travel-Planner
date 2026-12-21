"""
Authorization Architecture, Role-Based Access Control (RBAC), and Policy Registry.
Defines platform, organization, tenant, and resource-level roles, permission inheritance,
role rank hierarchy, escalation ceiling checks, and trip resource access control.
"""

import logging
from typing import Any

from services.auth_service.models import RoleDefinition

logger = logging.getLogger("travelbrain.auth.rbac")
ROLES_CATALOG: dict[str, RoleDefinition] = {
    "platform_owner": RoleDefinition(
        name="Platform Owner",
        scope="platform",
        description="Full platform super-admin access",
        permissions=["*"],
    ),
    "platform_administrator": RoleDefinition(
        name="Platform Administrator",
        scope="platform",
        description="Platform operational administration",
        permissions=[
            "platform:admin",
            "org:manage",
            "users:manage",
            "trips:manage",
            "audit:read",
        ],
    ),
    "organization_owner": RoleDefinition(
        name="Organization Owner",
        scope="organization",
        description="Full organization administration & billing",
        inherits=["organization_administrator"],
        permissions=["org:owner", "sso:manage", "scim:manage"],
    ),
    "organization_administrator": RoleDefinition(
        name="Organization Administrator",
        scope="organization",
        description="Organization management & user assignment",
        inherits=["travel_manager"],
        permissions=[
            "org:manage",
            "users:manage",
            "sso:read",
            "scim:read",
            "audit:read",
        ],
    ),
    "travel_manager": RoleDefinition(
        name="Travel Manager",
        scope="organization",
        description="Managed travelers & corporate travel policy",
        inherits=["travel_planner"],
        permissions=["trips:manage", "trips:assign", "users:read"],
    ),
    "travel_planner": RoleDefinition(
        name="Travel Planner",
        scope="organization",
        description="Create and manage assigned trips",
        inherits=["member"],
        permissions=[
            "trips:create",
            "trips:edit",
            "trips:read",
            "trips:share",
            "trips:delete",
        ],
    ),
    "member": RoleDefinition(
        name="Member",
        scope="tenant",
        description="Personal trip planner & member resources",
        permissions=[
            "trips:create",
            "trips:edit",
            "trips:read",
            "profile:edit",
        ],
    ),
    "guest": RoleDefinition(
        name="Guest",
        scope="tenant",
        description="Read-only shared trip access",
        permissions=["trips:read"],
    ),
    "owner": RoleDefinition(
        name="Trip Owner",
        scope="resource",
        description="Trip owner with full administrative rights",
        permissions=[
            "trips:read",
            "trips:edit",
            "trips:plan",
            "trips:cancel",
            "trips:archive",
            "trips:restore",
            "trips:delete",
            "trips:share",
        ],
    ),
    "co_owner": RoleDefinition(
        name="Trip Co-Owner",
        scope="resource",
        description="Co-owner with owner-equivalent management rights",
        permissions=[
            "trips:read",
            "trips:edit",
            "trips:plan",
            "trips:cancel",
            "trips:archive",
            "trips:restore",
            "trips:delete",
            "trips:share",
        ],
    ),
    "editor": RoleDefinition(
        name="Trip Editor",
        scope="resource",
        description="Editor with trip editing, planning, and regeneration rights",
        permissions=["trips:read", "trips:edit", "trips:plan", "trips:retry"],
    ),
    "viewer": RoleDefinition(
        name="Trip Viewer",
        scope="resource",
        description="Viewer with read-only access to trip details and stream",
        permissions=["trips:read"],
    ),
}
ROLE_RANK_HIERARCHY: dict[str, int] = {
    "platform_owner": 100,
    "platform_administrator": 90,
    "organization_owner": 80,
    "organization_administrator": 70,
    "travel_manager": 50,
    "travel_planner": 40,
    "member": 20,
    "guest": 10,
    "owner": 60,
    "co_owner": 55,
    "editor": 35,
    "viewer": 15,
}


def get_role_rank(role_name: str) -> int:
    return ROLE_RANK_HIERARCHY.get(role_name.lower().strip(), 0)


def get_max_caller_rank(caller_roles: list[str]) -> int:
    if not caller_roles:
        return 0
    return max(get_role_rank(r) for r in caller_roles)


def validate_role_assignment(
    caller_roles: list[str],
    target_role: str,
    caller_org_id: str | None = None,
    target_org_id: str | None = None,
) -> bool:
    caller_rank = get_max_caller_rank(caller_roles)
    target_rank = get_role_rank(target_role)
    if "platform_owner" in [r.lower() for r in caller_roles]:
        return True
    if (
        caller_org_id
        and target_org_id
        and caller_org_id != target_org_id
        and "platform_administrator" not in [r.lower() for r in caller_roles]
    ):
        return False
    return caller_rank > target_rank


class AuthorizationPolicyRegistry:
    def __init__(self) -> None:
        self.roles = ROLES_CATALOG

    def resolve_effective_permissions(self, user_roles: list[str]) -> set[str]:
        effective: set[str] = set()

        def _expand(role_key: str) -> Any:
            r_clean = role_key.lower().strip()
            role_def = self.roles.get(r_clean)
            if not role_def:
                return
            for p in role_def.permissions:
                effective.add(p)
            for parent in role_def.inherits:
                _expand(parent)

        for r in user_roles:
            _expand(r)
        return effective

    def has_permission(self, user_roles: list[str], required_permission: str) -> bool:
        perms = self.resolve_effective_permissions(user_roles)
        if "*" in perms:
            return True
        if required_permission in perms:
            return True
        domain_wildcard = required_permission.split(":")[0] + ":*"
        return domain_wildcard in perms

    def can_access_trip(
        self,
        user_id: str,
        user_roles: list[str],
        trip_owner_id: str,
        shared_permissions: dict[str, str] | None = None,
        required_action: str = "read",
    ) -> bool:
        if self.has_permission(user_roles, "*") or self.has_permission(
            user_roles, "trips:manage"
        ):
            return True
        if user_id == trip_owner_id:
            return True
        if shared_permissions and user_id in shared_permissions:
            perm_level = shared_permissions[user_id].lower().strip()
            action = required_action.lower().strip()
            action_mapping = {
                "read": {
                    "read",
                    "viewer",
                    "write",
                    "editor",
                    "admin",
                    "co_owner",
                    "owner",
                },
                "edit": {"write", "editor", "admin", "co_owner", "owner"},
                "plan": {"write", "editor", "admin", "co_owner", "owner"},
                "retry": {"write", "editor", "admin", "co_owner", "owner"},
                "cancel": {"admin", "co_owner", "owner"},
                "archive": {"admin", "co_owner", "owner"},
                "restore": {"admin", "co_owner", "owner"},
                "delete": {"admin", "co_owner", "owner"},
                "share": {"admin", "co_owner", "owner"},
            }
            allowed_roles = action_mapping.get(action, {"admin", "co_owner", "owner"})
            if perm_level in allowed_roles:
                return True
        return False


policy_registry = AuthorizationPolicyRegistry()
