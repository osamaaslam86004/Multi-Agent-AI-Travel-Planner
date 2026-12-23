import json

import pytest

from services.common.llm.routing import TaskProfile, configured_registry
from services.common.schemas import CloudEvent
from services.common.telemetry import traced_event_handler
from services.core.config.llm import LLMSettings


def test_model_registry_respects_operational_allowlist() -> None:
    settings = LLMSettings(enabled_models=["local_huggingface"])
    registry = configured_registry(settings)

    routed = registry.route(
        TaskProfile(
            "itinerary_synthesis", structured=True, max_input_tokens=100, output_tokens=100
        ),
        ["groq", "gemini", "local_huggingface"],
    )

    assert [model.provider for model in routed] == ["local_huggingface"]


@pytest.mark.asyncio
async def test_disabled_prompt_registry_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.synthesis_service import synthesizer

    settings = type("Settings", (), {"llm": LLMSettings(enable_prompt_registry=False)})()
    monkeypatch.setattr(synthesizer, "get_settings", lambda: settings)

    class DisabledPromptFlag:
        async def is_enabled(self, *_args: object, **_kwargs: object) -> bool:
            return False

    monkeypatch.setattr(synthesizer, "get_feature_flag_manager", lambda: DisabledPromptFlag())

    with pytest.raises(RuntimeError, match="Prompt registry is disabled"):
        await synthesizer.SynthesisEngine().synthesize_canonical("Plan a trip")


@pytest.mark.asyncio
async def test_operational_toggle_change_is_written_with_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        "enable_llm_failover",
        False,
        actor_id="admin-1",
        actor_roles={"tenant_admin"},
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
        await manager.set_override(
            "enable_llm_failover", False, actor_id="user-1", actor_roles={"user"}
        )


@pytest.mark.asyncio
async def test_required_agent_cannot_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.core import feature_flags

    monkeypatch.setattr(feature_flags, "get_redis_client", lambda: _resolved(None))
    manager = feature_flags.FeatureFlagManager()
    with pytest.raises(ValueError, match="cannot be disabled"):
        await manager.set_override(
            "enable_agent_travelbrain.requirements",
            False,
            actor_id="admin-1",
            actor_roles={"tenant_admin"},
            tenant_id="tenant-1",
        )


@pytest.mark.asyncio
async def test_event_trace_decorator_runs_handler_with_cloud_event() -> None:
    called: list[str] = []

    @traced_event_handler("test.consumer")
    async def consume(event: CloudEvent[dict[str, str]]) -> str:
        called.append(event.id)
        return "done"

    event = CloudEvent[dict[str, str]](
        id="evt-trace",
        source="test",
        type="test.event",
        traceparent=("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"),
        data={"trip_id": "trip-1"},
    )
    assert await consume(event) == "done"
    assert called == ["evt-trace"]


@pytest.mark.asyncio
async def test_tenant_model_override_is_applied_to_route(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from services.common import resilient_chain

    class Flags:
        async def is_enabled(self, flag_name: str, **_kwargs: object) -> bool:
            return flag_name != "enable_model_groq"

    settings = LLMSettings(enabled_models=["groq", "gemini", "local_huggingface"])
    monkeypatch.setattr(resilient_chain, "get_settings", lambda: SimpleNamespace(llm=settings))
    monkeypatch.setattr(resilient_chain, "get_feature_flag_manager", lambda: Flags())
    chain = resilient_chain.ResilientLLMChain()

    providers = await chain._route_providers(
        TaskProfile("summarization", max_input_tokens=100, output_tokens=100),
        False,
        {"max_tokens": 100},
        [],
        "tenant-1",
    )
    assert providers
    assert all(provider.provider_name != "groq" for provider in providers)


@pytest.mark.asyncio
async def test_outbox_relay_moves_traceparent_to_cloud_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from services.common.db_repositories import outbox
    from services.common.db_repositories.connections import _in_memory_db

    class EventBus:
        def __init__(self) -> None:
            self.events: list[object] = []

        async def publish(self, _stream: str, event: object) -> None:
            self.events.append(event)

    monkeypatch.setattr(outbox, "init_db_pool", lambda: _resolved(None))
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    item = {
        "id": "outbox-trace-1",
        "tenant_id": "tenant-1",
        "correlation_id": "corr-1",
        "stream_name": "stream:test",
        "event_type": "test.started",
        "processed": False,
        "payload": {"trip_id": "trip-1", "_traceparent": traceparent},
    }
    _in_memory_db["outbox"].append(item)
    bus = EventBus()
    try:
        await outbox.relay_outbox(bus)
    finally:
        _in_memory_db["outbox"].remove(item)

    assert len(bus.events) == 1
    assert bus.events[0].traceparent == traceparent
