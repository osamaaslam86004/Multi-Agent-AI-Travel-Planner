import pytest
import json

from services.common.llm.routing import TaskProfile, configured_registry
from services.core.config.llm import LLMSettings


def test_model_registry_respects_operational_allowlist() -> None:
    settings = LLMSettings(enabled_models=["local_huggingface"])
    registry = configured_registry(settings)

    routed = registry.route(
        TaskProfile("itinerary_synthesis", structured=True, max_input_tokens=100, output_tokens=100),
        ["groq", "gemini", "local_huggingface"],
    )

    assert [model.provider for model in routed] == ["local_huggingface"]


@pytest.mark.asyncio
async def test_disabled_prompt_registry_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.synthesis_service import synthesizer

    settings = type("Settings", (), {"llm": LLMSettings(enable_prompt_registry=False)})()
    monkeypatch.setattr(synthesizer, "get_settings", lambda: settings)

    with pytest.raises(RuntimeError, match="Prompt registry is disabled"):
        await synthesizer.SynthesisEngine().synthesize_canonical("Plan a trip")


@pytest.mark.asyncio
async def test_operational_toggle_change_is_written_with_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.core import feature_flags

    class Pipeline:
        def __init__(self) -> None:
            self.commands: list[tuple[str, tuple, dict]] = []

        def set(self, *args: object, **kwargs: object) -> "Pipeline":
            self.commands.append(("set", args, kwargs))
            return self

        def xadd(self, *args: object, **kwargs: object) -> "Pipeline":
            self.commands.append(("xadd", args, kwargs))
            return self

        async def execute(self) -> list[object]:
            return [True, "audit-1"]

    class Redis:
        def __init__(self) -> None:
            self.commands: list[tuple[str, tuple, dict]] = []

        async def get(self, _key: str) -> bytes:
            return b"true"

        def pipeline(self, transaction: bool = False) -> Pipeline:
            assert transaction is True
            return pipeline

    pipeline = Pipeline()
    monkeypatch.setattr(feature_flags, "get_redis_client", lambda: _resolved(Redis()))
    manager = feature_flags.FeatureFlagManager()
    await manager.set_override(
        "enable_llm_failover", False, actor_id="admin-1", actor_roles={"tenant_admin"},
        tenant_id="tenant-1",
    )

    assert [item[0] for item in pipeline.commands] == ["set", "xadd"]
    audit_event = json.loads(pipeline.commands[1][1][1]["event"])
    assert audit_event["flag"] == "enable_llm_failover"
    assert audit_event["previous_value"] == "true"
    assert audit_event["new_value"] == "false"
    assert audit_event["actor_id"] == "admin-1"
    assert audit_event["tenant_id"] == "tenant-1"


async def _resolved(value: object) -> object:
    return value


@pytest.mark.asyncio
async def test_operational_toggle_rejects_non_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.core import feature_flags

    monkeypatch.setattr(feature_flags, "get_redis_client", lambda: _resolved(None))
    manager = feature_flags.FeatureFlagManager()
    with pytest.raises(PermissionError):
        await manager.set_override("enable_llm_failover", False, actor_id="user-1", actor_roles={"user"})
