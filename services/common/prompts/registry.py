"""Governed prompt registry combining immutable definitions, rendering, DB activation pointers, policy checks, and audit history."""

import logging
from typing import Any

from services.common.prompts.models import (
    ActivationScope,
    PromptActivationAudit,
    PromptActivePointer,
    PromptError,
    PromptNotFoundError,
    PromptRevision,
    PromptRevisionNotFoundError,
    RenderedPrompt,
)
from services.common.prompts.policy import PromptPolicy
from services.common.prompts.renderer import PromptRenderer
from services.common.prompts.repository import PromptActivationRepository

logger = logging.getLogger(__name__)


class PromptRegistry:
    """Central registry and governance engine for versioned prompts."""

    def __init__(
        self,
        repository: PromptActivationRepository | None = None,
        policy: PromptPolicy | None = None,
    ) -> None:
        self.repository = repository or PromptActivationRepository()
        self.policy = policy or PromptPolicy()
        # Immutable registered revisions indexed by prompt_id -> revision_id -> PromptRevision
        self._revisions: dict[str, dict[str, PromptRevision]] = {}
        # Default active revision when no DB pointer exists yet
        self._default_active_revisions: dict[str, str] = {}

    def register_revision(self, revision: PromptRevision, set_as_default: bool = False) -> None:
        """Register an immutable PromptRevision definition."""
        pid = revision.prompt_id
        rev = revision.revision
        if pid not in self._revisions:
            self._revisions[pid] = {}
        self._revisions[pid][rev] = revision
        if set_as_default or pid not in self._default_active_revisions:
            self._default_active_revisions[pid] = rev
        logger.info("Registered prompt revision '%s' for prompt '%s'", rev, pid)

    def get(self, prompt_id: str, revision: str) -> PromptRevision:
        """Retrieve a specific registered prompt revision (alias for get_revision)."""
        return self.get_revision(prompt_id, revision)

    def get_revision(self, prompt_id: str, revision: str) -> PromptRevision:
        """Retrieve a specific registered prompt revision."""
        if prompt_id not in self._revisions:
            raise PromptNotFoundError(prompt_id)
        if revision not in self._revisions[prompt_id]:
            raise PromptRevisionNotFoundError(prompt_id, revision)
        return self._revisions[prompt_id][revision]

    def list_revisions(self, prompt_id: str) -> list[PromptRevision]:
        """List all registered revisions for a prompt ID."""
        if prompt_id not in self._revisions:
            raise PromptNotFoundError(prompt_id)
        return list(self._revisions[prompt_id].values())

    async def get_active_revision(
        self,
        prompt_id: str,
        tenant_id: str | None = None,
        environment: str = "production",
    ) -> tuple[PromptRevision, ActivationScope]:
        """Resolve the active PromptRevision for a given tenant/environment context.
        Resolution Order:
        1. Tenant Override pointer (if present in DB/repository)
        2. Environment Default pointer (if present in DB/repository)
        3. Global Default pointer (if present in DB/repository)
        4. In-Memory Registered Default revision
        """
        if prompt_id not in self._revisions:
            raise PromptNotFoundError(prompt_id)
        # Fetch active pointer from durable repository
        pointer = await self.repository.get_active_pointer(
            prompt_id=prompt_id,
            tenant_id=tenant_id,
            environment=environment,
        )
        active_rev_id: str
        scope: ActivationScope
        if pointer:
            active_rev_id = pointer.active_revision
            scope = pointer.scope
        else:
            active_rev_id = self._default_active_revisions.get(prompt_id, "")
            scope = ActivationScope.GLOBAL
            if not active_rev_id:
                raise PromptError(
                    f"No active revision configured or registered for prompt '{prompt_id}'."
                )
        revision = self.get_revision(prompt_id, active_rev_id)
        return revision, scope

    async def render_active_prompt(
        self,
        prompt_id: str,
        variables: dict[str, Any],
        tenant_id: str | None = None,
        environment: str = "production",
    ) -> RenderedPrompt:
        """Resolve the active prompt revision and render it with strict variable validation."""
        revision, _ = await self.get_active_revision(
            prompt_id=prompt_id,
            tenant_id=tenant_id,
            environment=environment,
        )
        return PromptRenderer.render(revision, variables)

    async def activate_revision(
        self,
        prompt_id: str,
        revision: str,
        scope: ActivationScope = ActivationScope.GLOBAL,
        tenant_id: str | None = None,
        environment: str = "production",
        performed_by: str = "system",
        reason: str | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> PromptActivePointer:
        """Activate a registered revision, validating policy and writing DB pointer + audit log."""
        # 1. Ensure revision is registered
        target_revision = self.get_revision(prompt_id, revision)
        # 2. Resolve current active revision to track from_revision accurately
        try:
            current_rev, _ = await self.get_active_revision(
                prompt_id, tenant_id=tenant_id, environment=environment
            )
            from_rev_id = current_rev.revision
        except PromptError:
            from_rev_id = None
        # 3. Check policy if scope is TENANT
        if scope == ActivationScope.TENANT:
            if not tenant_id:
                raise PromptError(
                    "tenant_id must be provided when activating a TENANT scope override."
                )
            self.policy.validate_tenant_override(
                tenant_id=tenant_id,
                prompt_id=prompt_id,
                revision=target_revision,
            )
        # 4. Persist pointer update & audit trail in repository
        pointer = await self.repository.activate_revision(
            prompt_id=prompt_id,
            revision=revision,
            scope=scope,
            tenant_id=tenant_id if scope == ActivationScope.TENANT else None,
            environment=environment,
            from_revision=from_rev_id,
            performed_by=performed_by,
            reason=reason,
            metadata_json=metadata_json,
        )
        logger.info(
            "Activated prompt '%s' revision '%s' (Scope: %s, Tenant: %s)",
            prompt_id,
            revision,
            scope.value,
            tenant_id,
        )
        return pointer

    async def rollback_revision(
        self,
        prompt_id: str,
        tenant_id: str | None = None,
        environment: str = "production",
        performed_by: str = "system",
        reason: str | None = None,
    ) -> PromptActivePointer:
        """Rollback prompt pointer to its previous revision."""
        pointer = await self.repository.rollback_revision(
            prompt_id=prompt_id,
            tenant_id=tenant_id,
            environment=environment,
            performed_by=performed_by,
            reason=reason,
        )
        logger.info(
            "Rolled back prompt '%s' to revision '%s' (Tenant: %s)",
            prompt_id,
            pointer.active_revision,
            tenant_id,
        )
        return pointer

    async def remove_tenant_override(
        self,
        prompt_id: str,
        tenant_id: str,
        environment: str = "production",
        performed_by: str = "system",
        reason: str | None = None,
    ) -> bool:
        """Remove a tenant-specific override pointer."""
        removed = await self.repository.remove_tenant_override(
            prompt_id=prompt_id,
            tenant_id=tenant_id,
            environment=environment,
            performed_by=performed_by,
            reason=reason,
        )
        if removed:
            logger.info(
                "Removed tenant override for prompt '%s', tenant '%s'", prompt_id, tenant_id
            )
        return removed

    async def get_audit_trail(
        self,
        prompt_id: str | None = None,
        tenant_id: str | None = None,
        limit: int = 50,
    ) -> list[PromptActivationAudit]:
        """Query audit history log entries."""
        return await self.repository.get_audit_history(
            prompt_id=prompt_id,
            tenant_id=tenant_id,
            limit=limit,
        )


default_prompt_registry = PromptRegistry()
try:
    from services.common.prompts.definitions.synthesis import register_synthesis_prompts

    register_synthesis_prompts(default_prompt_registry)
except ImportError:
    pass
