"""Repository interface for personalization profiles and tenant hard-constraint policies."""

from typing import Any

from services.common.db import (
    db_delete_tenant_policy,
    db_delete_user_preferences,
    db_get_tenant_policy,
    db_get_user_preferences,
    db_save_tenant_policy,
    db_save_user_preferences,
)
from services.common.personalization.models import TenantPolicyConstraint


class PersonalizationRepository:
    """Async repository layer managing preference profiles and tenant policy constraints."""

    async def get_user_preferences(
        self, user_id: str, tenant_id: str = "default"
    ) -> dict[str, Any] | None:
        return await db_get_user_preferences(user_id, tenant_id=tenant_id)

    async def save_user_preferences(self, prefs: dict[str, Any]) -> None:
        await db_save_user_preferences(prefs)

    async def delete_user_preferences(self, user_id: str, tenant_id: str = "default") -> bool:
        return await db_delete_user_preferences(user_id, tenant_id=tenant_id)

    async def get_tenant_policy(self, tenant_id: str = "default") -> TenantPolicyConstraint | None:
        data = await db_get_tenant_policy(tenant_id=tenant_id)
        if data:
            return TenantPolicyConstraint.from_dict(tenant_id, data)
        return None

    async def save_tenant_policy(
        self, tenant_id: str, policy: TenantPolicyConstraint | dict[str, Any]
    ) -> None:
        if isinstance(policy, TenantPolicyConstraint):
            policy_dict = policy.to_dict()
        else:
            policy_dict = policy
        await db_save_tenant_policy(tenant_id, policy_dict)

    async def delete_tenant_policy(self, tenant_id: str = "default") -> bool:
        return await db_delete_tenant_policy(tenant_id=tenant_id)
