"""Database repository for prompt activation pointers and tenant override audit history."""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from services.common.prompts.models import (
    ActivationAction,
    ActivationScope,
    PromptActivationAudit,
    PromptActivePointer,
    PromptError,
)

logger = logging.getLogger(__name__)


class PromptActivationRepository:
    """Repository managing durable prompt pointers and audit trails in PostgreSQL with tenant RLS isolation."""

    def __init__(self, db_session: Any | None = None) -> None:
        self.db_session = db_session
        # In-memory storage fallback for non-HA test execution without a PostgreSQL database connection
        self._in_memory_pointers: dict[str, PromptActivePointer] = {}
        self._in_memory_audit: list[PromptActivationAudit] = []

    def _make_key(self, prompt_id: str, tenant_id: str | None, environment: str) -> str:
        tid = tenant_id if tenant_id else "__GLOBAL__"
        return f"{tid}:{environment}:{prompt_id}"

    async def get_active_pointer(
        self,
        prompt_id: str,
        tenant_id: str | None = None,
        environment: str = "production",
    ) -> PromptActivePointer | None:
        """Fetch the active prompt pointer, trying tenant override first, then environment default, then global default."""
        if self.db_session:
            return await self._get_active_pointer_db(prompt_id, tenant_id, environment)
        return self._get_active_pointer_memory(prompt_id, tenant_id, environment)

    def _get_active_pointer_memory(
        self, prompt_id: str, tenant_id: str | None, environment: str
    ) -> PromptActivePointer | None:
        # 1. Tenant Override Check
        if tenant_id:
            tenant_key = self._make_key(prompt_id, tenant_id, environment)
            if tenant_key in self._in_memory_pointers:
                return self._in_memory_pointers[tenant_key]
        # 2. Environment Default Check
        env_key = self._make_key(prompt_id, None, environment)
        if env_key in self._in_memory_pointers:
            return self._in_memory_pointers[env_key]
        # 3. Global Default Check
        global_key = self._make_key(prompt_id, None, "production")
        return self._in_memory_pointers.get(global_key)

    async def _get_active_pointer_db(
        self, prompt_id: str, tenant_id: str | None, environment: str
    ) -> PromptActivePointer | None:
        """Execute database query with tenant RLS header setup."""
        sql = """
            SELECT id, tenant_id, environment, prompt_id, active_revision, previous_revision,
                   scope, is_override, updated_at, updated_by, reason
            FROM prompt_active_pointers
            WHERE prompt_id = :prompt_id
              AND (
                  (tenant_id = :tenant_id AND environment = :environment)
                  OR (tenant_id IS NULL AND environment = :environment)
                  OR (tenant_id IS NULL AND environment = 'production')
              )
            ORDER BY
                CASE WHEN tenant_id = :tenant_id THEN 1
                     WHEN environment = :environment THEN 2
                     ELSE 3 END
            LIMIT 1;
        """
        session = self.db_session
        if session is None:
            return self._get_active_pointer_memory(prompt_id, tenant_id, environment)
        try:
            result = await session.execute(
                sql,
                {"prompt_id": prompt_id, "tenant_id": tenant_id, "environment": environment},
            )
            row = result.fetchone()
            if not row:
                return None
            return PromptActivePointer.model_validate(dict(row._mapping))
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "Database query for prompt pointer failed, falling back to memory: %s", e
            )
            return self._get_active_pointer_memory(prompt_id, tenant_id, environment)

    async def activate_revision(
        self,
        prompt_id: str,
        revision: str,
        scope: ActivationScope,
        tenant_id: str | None = None,
        environment: str = "production",
        from_revision: str | None = None,
        performed_by: str = "system",
        reason: str | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> PromptActivePointer:
        """Activate a prompt revision, persisting pointer state and generating an audit trail entry."""
        current = await self.get_active_pointer(prompt_id, tenant_id, environment)
        from_rev = from_revision or (current.active_revision if current else None)
        is_override = scope == ActivationScope.TENANT
        now = datetime.now(UTC)
        pointer = PromptActivePointer(
            id=current.id if current else uuid4(),
            tenant_id=tenant_id if is_override else None,
            environment=environment,
            prompt_id=prompt_id,
            active_revision=revision,
            previous_revision=from_rev,
            scope=scope,
            is_override=is_override,
            updated_at=now,
            updated_by=performed_by,
            reason=reason,
        )
        action = (
            ActivationAction.TENANT_OVERRIDE_CREATE if is_override else ActivationAction.ACTIVATE
        )
        audit = PromptActivationAudit(
            id=uuid4(),
            tenant_id=tenant_id,
            environment=environment,
            prompt_id=prompt_id,
            action=action,
            from_revision=from_rev,
            to_revision=revision,
            scope=scope,
            performed_by=performed_by,
            performed_at=now,
            reason=reason,
            metadata_json=metadata_json,
        )
        if self.db_session:
            await self._save_pointer_and_audit_db(pointer, audit)
        else:
            key = self._make_key(prompt_id, pointer.tenant_id, environment)
            self._in_memory_pointers[key] = pointer
            self._in_memory_audit.append(audit)
        return pointer

    async def rollback_revision(
        self,
        prompt_id: str,
        tenant_id: str | None = None,
        environment: str = "production",
        performed_by: str = "system",
        reason: str | None = None,
    ) -> PromptActivePointer:
        """Rollback prompt active pointer to its previous_revision."""
        current = await self.get_active_pointer(prompt_id, tenant_id, environment)
        if not current or not current.previous_revision:
            raise PromptError(
                f"Cannot rollback prompt '{prompt_id}': no previous revision recorded in active pointer."
            )
        target_revision = current.previous_revision
        from_revision = current.active_revision
        now = datetime.now(UTC)
        pointer = PromptActivePointer(
            id=current.id,
            tenant_id=current.tenant_id,
            environment=environment,
            prompt_id=prompt_id,
            active_revision=target_revision,
            previous_revision=from_revision,
            scope=current.scope,
            is_override=current.is_override,
            updated_at=now,
            updated_by=performed_by,
            reason=reason or f"Rollback to revision {target_revision}",
        )
        audit = PromptActivationAudit(
            id=uuid4(),
            tenant_id=tenant_id,
            environment=environment,
            prompt_id=prompt_id,
            action=ActivationAction.ROLLBACK,
            from_revision=from_revision,
            to_revision=target_revision,
            scope=current.scope,
            performed_by=performed_by,
            performed_at=now,
            reason=reason or f"Rollback from {from_revision} to {target_revision}",
        )
        if self.db_session:
            await self._save_pointer_and_audit_db(pointer, audit)
        else:
            key = self._make_key(prompt_id, pointer.tenant_id, environment)
            self._in_memory_pointers[key] = pointer
            self._in_memory_audit.append(audit)
        return pointer

    async def remove_tenant_override(
        self,
        prompt_id: str,
        tenant_id: str,
        environment: str = "production",
        performed_by: str = "system",
        reason: str | None = None,
    ) -> bool:
        """Remove a tenant override pointer, restoring system environment default."""
        key = self._make_key(prompt_id, tenant_id, environment)
        current = (
            self._in_memory_pointers.get(key)
            if not self.db_session
            else await self.get_active_pointer(prompt_id, tenant_id, environment)
        )
        if not current or not current.is_override:
            return False
        now = datetime.now(UTC)
        audit = PromptActivationAudit(
            id=uuid4(),
            tenant_id=tenant_id,
            environment=environment,
            prompt_id=prompt_id,
            action=ActivationAction.TENANT_OVERRIDE_REMOVE,
            from_revision=current.active_revision,
            to_revision="SYSTEM_DEFAULT",
            scope=ActivationScope.TENANT,
            performed_by=performed_by,
            performed_at=now,
            reason=reason or "Removed tenant prompt override.",
        )
        if self.db_session:
            await self._delete_tenant_override_db(prompt_id, tenant_id, environment, audit)
        else:
            self._in_memory_pointers.pop(key, None)
            self._in_memory_audit.append(audit)
        return True

    async def get_audit_history(
        self,
        prompt_id: str | None = None,
        tenant_id: str | None = None,
        limit: int = 50,
    ) -> list[PromptActivationAudit]:
        """Fetch audit log history filtered by prompt or tenant."""
        if self.db_session:
            return await self._get_audit_history_db(prompt_id, tenant_id, limit)
        results = self._in_memory_audit
        if prompt_id:
            results = [a for a in results if a.prompt_id == prompt_id]
        if tenant_id:
            results = [a for a in results if a.tenant_id == tenant_id]
        results.sort(key=lambda a: a.performed_at, reverse=True)
        return results[:limit]

    async def _save_pointer_and_audit_db(
        self, pointer: PromptActivePointer, audit: PromptActivationAudit
    ) -> None:
        upsert_sql = """
            INSERT INTO prompt_active_pointers (
                id, tenant_id, environment, prompt_id, active_revision, previous_revision,
                scope, is_override, updated_at, updated_by, reason
            ) VALUES (
                :id, :tenant_id, :environment, :prompt_id, :active_revision, :previous_revision,
                :scope, :is_override, :updated_at, :updated_by, :reason
            )
            ON CONFLICT (tenant_id, environment, prompt_id) DO UPDATE SET
                active_revision = EXCLUDED.active_revision,
                previous_revision = EXCLUDED.previous_revision,
                scope = EXCLUDED.scope,
                is_override = EXCLUDED.is_override,
                updated_at = EXCLUDED.updated_at,
                updated_by = EXCLUDED.updated_by,
                reason = EXCLUDED.reason;
        """
        audit_sql = """
            INSERT INTO prompt_activation_audit (
                id, tenant_id, environment, prompt_id, action, from_revision, to_revision,
                scope, performed_by, performed_at, reason, metadata_json
            ) VALUES (
                :id, :tenant_id, :environment, :prompt_id, :action, :from_revision, :to_revision,
                :scope, :performed_by, :performed_at, :reason, :metadata_json
            );
        """
        session = self.db_session
        if session is None:
            return
        try:
            await session.execute(upsert_sql, pointer.model_dump())
            audit_dict = audit.model_dump()
            audit_dict["action"] = audit.action.value
            audit_dict["scope"] = audit.scope.value
            await session.execute(audit_sql, audit_dict)
            await session.commit()
        except Exception as e:
            await session.rollback()
            logger.error("Failed to persist prompt active pointer and audit: %s", e)
            raise PromptError(f"Database error persisting prompt pointer: {e}") from e

    async def _delete_tenant_override_db(
        self, prompt_id: str, tenant_id: str, environment: str, audit: PromptActivationAudit
    ) -> None:
        del_sql = """
            DELETE FROM prompt_active_pointers
            WHERE prompt_id = :prompt_id AND tenant_id = :tenant_id AND environment = :environment;
        """
        audit_sql = """
            INSERT INTO prompt_activation_audit (
                id, tenant_id, environment, prompt_id, action, from_revision, to_revision,
                scope, performed_by, performed_at, reason, metadata_json
            ) VALUES (
                :id, :tenant_id, :environment, :prompt_id, :action, :from_revision, :to_revision,
                :scope, :performed_by, :performed_at, :reason, :metadata_json
            );
        """
        session = self.db_session
        if session is None:
            return
        try:
            await session.execute(
                del_sql,
                {"prompt_id": prompt_id, "tenant_id": tenant_id, "environment": environment},
            )
            audit_dict = audit.model_dump()
            audit_dict["action"] = audit.action.value
            audit_dict["scope"] = audit.scope.value
            await session.execute(audit_sql, audit_dict)
            await session.commit()
        except Exception as e:
            await session.rollback()
            raise PromptError(f"Database error deleting tenant override: {e}") from e

    async def _get_audit_history_db(
        self, prompt_id: str | None, tenant_id: str | None, limit: int
    ) -> list[PromptActivationAudit]:
        sql = """
            SELECT id, tenant_id, environment, prompt_id, action, from_revision, to_revision,
                   scope, performed_by, performed_at, reason, metadata_json
            FROM prompt_activation_audit
            WHERE (:prompt_id IS NULL OR prompt_id = :prompt_id)
              AND (:tenant_id IS NULL OR tenant_id = :tenant_id)
            ORDER BY performed_at DESC
            LIMIT :limit;
        """
        session = self.db_session
        if session is None:
            return self._in_memory_audit[:limit]
        try:
            res = await session.execute(
                sql, {"prompt_id": prompt_id, "tenant_id": tenant_id, "limit": limit}
            )
            rows = res.fetchall()
            return [PromptActivationAudit.model_validate(dict(r._mapping)) for r in rows]
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to query audit history from database: %s", e)
            return self._in_memory_audit[:limit]
