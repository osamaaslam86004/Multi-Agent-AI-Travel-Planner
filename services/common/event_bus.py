"""Production Redis Streams Event Bus supporting Consumer Groups, PubSub & CloudEvents."""

import asyncio
import json
import logging
from typing import Any

aioredis: Any = None
try:
    import redis.asyncio as aioredis
except ImportError:
    aioredis = None
from services.common.schemas import CloudEvent
from services.core.config import get_settings

logger = logging.getLogger("travelbrain.event_bus")
DLQ_STREAM = "stream:travel:dlq"


class EventBus:
    """Production Redis Streams Event Bus supporting Consumer Groups & CloudEvents."""

    def __init__(self, redis_url: str | None = None, password: str | None = None):
        settings = get_settings()
        self.redis_url = redis_url or settings.redis.url
        self.password = password if password is not None else settings.redis.password
        self.client: Any = None
        self._last_percentages: dict[tuple[str, str], int] = {}

    @property
    def _allow_dummy_mode(self) -> bool:
        settings = get_settings()
        env = settings.app.environment.lower()
        return (env in ("development", "testing")) or bool(
            settings.db.allow_dev_fallback
        )

    @property
    def is_connected(self) -> bool:
        """True only while a successfully pinged Redis client is retained."""
        return self.client is not None

    async def health_check(self) -> bool:
        if not self.client:
            return self._allow_dummy_mode
        try:
            return bool(await self.client.ping())
        except Exception:  # noqa: BLE001
            return False

    async def connect(self) -> None:
        if aioredis is None:
            if self._allow_dummy_mode:
                logger.warning(
                    "Redis client unavailable; explicit development-only dummy mode enabled."
                )
                return
            raise RuntimeError(
                "Redis client unavailable; refusing volatile event-bus fallback"
            )
        if not self.client:
            client = aioredis.from_url(
                self.redis_url,
                password=self.password or None,
                encoding="utf-8",
                decode_responses=True,
            )
            try:
                await client.ping()
            except Exception as exc:
                try:
                    await client.aclose()
                except Exception:  # noqa: BLE001
                    logger.debug("Failed to close unavailable EventBus Redis client")
                if self._allow_dummy_mode:
                    logger.warning(
                        "Redis unavailable; explicit development-only dummy mode enabled: %s",
                        exc,
                    )
                    return
                raise RuntimeError(
                    "Redis unavailable; refusing volatile event-bus fallback"
                ) from exc
            self.client = client
            logger.info("Connected to EventBus Redis")

    async def create_consumer_group(self, stream_name: str, group_name: str) -> None:
        if not self.client:
            await self.connect()
        if self.client:
            try:
                await self.client.xgroup_create(
                    stream_name, group_name, id="0", mkstream=True
                )
            except Exception:  # noqa: BLE001, S110
                pass

    async def read_group(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str = "default",
        count: int = 10,
        block_ms: int = 2000,
    ) -> list[tuple[str, Any]]:
        if not self.client:
            await self.connect()
        if not self.client:
            return []
        try:
            entries = await self.client.xreadgroup(
                groupname=group_name,
                consumername=consumer_name,
                streams={stream_name: ">"},
                count=count,
                block=block_ms,
            )
            res = []
            if entries:
                for _, messages in entries:
                    for msg_id, fields in messages:
                        raw_event = fields.get("event") or fields.get("data")
                        res.append((msg_id, raw_event))
            return res
        except Exception:  # noqa: BLE001
            return []

    async def close(self) -> None:
        if self.client:
            await self.client.aclose()
            self.client = None
            logger.info("Closed EventBus connection.")

    async def publish(
        self, stream_name: str, event: CloudEvent[Any], maxlen: int = 10000
    ) -> str:
        if not self.client:
            await self.connect()
        if not self.client:
            if self._allow_dummy_mode:
                return "dummy-msg-id"
            raise RuntimeError("Redis unavailable; event publication is fail-closed")
        if not event.subject and isinstance(event.data, dict):
            event.subject = event.data.get("correlation_id")
        elif not event.subject and hasattr(event.data, "correlation_id"):
            event.subject = event.data.correlation_id
        payload = event.model_dump()
        message_id = await self.client.xadd(
            stream_name,
            {"event": json.dumps(payload)},
            maxlen=maxlen,
            approximate=True,
        )
        return str(message_id)

    async def subscribe(
        self,
        channel_name: str = "default",
        stream_name: str | None = None,
        group_name: str | None = None,
        consumer_name: str | None = None,
        handler: Any = None,
        stop_event: Any = None,
        payload_type: Any = None,
    ) -> Any:
        """Subscribe to PubSub channel for real-time SSE streaming."""
        if not self.client:
            await self.connect()
        if not self.client:
            if self._allow_dummy_mode:

                class DummyPubSub:
                    async def subscribe(self, *a: Any, **kw: Any) -> Any:
                        pass

                    async def get_message(self, *a: Any, **kw: Any) -> Any:
                        return None

                return DummyPubSub()
            raise RuntimeError("Redis EventBus is disconnected.")
        pubsub = self.client.pubsub()
        await pubsub.subscribe(channel_name)
        return pubsub

    async def publish_progress(
        self, correlation_id: str, update: dict[str, Any], *, tenant_id: str
    ) -> str:
        if not self.client:
            await self.connect()
        if not self.client:
            if self._allow_dummy_mode:
                return "0-0"
            raise RuntimeError("Redis unavailable; progress publication is fail-closed")
        cid = correlation_id.replace("trip:stream:", "").replace("trip:events:", "")
        stream_name = f"tenant:{tenant_id}:trip:events:{cid}"
        raw_pct = update.get("percentage", 0)
        progress_key = (tenant_id, cid)
        last_pct = self._last_percentages.get(progress_key, 0)
        mono_pct = max(last_pct, raw_pct)
        self._last_percentages[progress_key] = mono_pct
        update["percentage"] = mono_pct
        update["correlation_id"] = cid
        msg_payload = json.dumps(update)
        msg_id = await self.client.xadd(
            stream_name,
            {"data": msg_payload},
            maxlen=1000,
            approximate=True,
        )
        await self.client.expire(stream_name, 86400)
        pubsub_channel_broad = f"travel:tenant_{tenant_id}:events"
        await self.client.publish(pubsub_channel_broad, msg_payload)
        pubsub_channel_compat = f"tenant:{tenant_id}:events:{cid}"
        await self.client.publish(pubsub_channel_compat, msg_payload)
        pubsub_channel_canonical = f"trip:stream:{tenant_id}:{cid}"
        await self.client.publish(pubsub_channel_canonical, msg_payload)
        return str(msg_id)

    async def claim_pending_entries(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str,
        min_idle_time_ms: int = 60000,
    ) -> list[tuple[str, dict[str, Any]]]:
        if not self.client:
            return []
        claimed_msgs = []
        try:
            res = await self.client.xautoclaim(
                stream_name,
                group_name,
                consumer_name,
                min_idle_time=min_idle_time_ms,
                start_id="0-0",
                count=10,
            )
            if res and len(res) >= 2:
                messages = res[1]
                for msg in messages:
                    if isinstance(msg, (tuple, list)) and len(msg) >= 2:
                        msg_id, fields = msg[0], msg[1]
                        claimed_msgs.append((msg_id, fields))
        except (AttributeError, aioredis.RedisError, RuntimeError) as exc:
            logger.debug(
                f"XAUTOCLAIM fallback check on {stream_name}/{group_name}: {exc}"
            )
        return claimed_msgs

    async def consume(
        self,
        stream_name: str,
        group_name: str,
        consumer_name: str,
        handler: Any,
        stop_event: Any = None,
    ) -> None:
        if not self.client:
            await self.connect()
        if not self.client:
            if self._allow_dummy_mode:
                logger.warning(
                    "Redis client unavailable; development-only consume loop exiting."
                )
                return
            raise RuntimeError(
                "Redis unavailable; consumer cannot start in fail-closed mode"
            )
        try:
            await self.client.xgroup_create(
                stream_name, group_name, id="0", mkstream=True
            )
        except (aioredis.RedisError, RuntimeError, ValueError, AttributeError) as exc:
            logger.debug(
                "Redis consumer group '%s' creation skipped or already exists: %s",
                group_name,
                exc,
            )
        logger.info(
            f"Consumer '{consumer_name}' started listening on '{stream_name}' (group: '{group_name}')"
        )
        last_claim_ts = 0.0
        while stop_event is None or not stop_event.is_set():
            try:
                loop_now = asyncio.get_running_loop().time()
                if loop_now - last_claim_ts > 30.0:
                    last_claim_ts = loop_now
                    claimed_entries = await self.claim_pending_entries(
                        stream_name, group_name, consumer_name
                    )
                    for msg_id, fields in claimed_entries:
                        raw_event = fields.get("event") or fields.get("data")
                        try:
                            if raw_event:
                                event_dict = (
                                    json.loads(raw_event)
                                    if isinstance(raw_event, str)
                                    else raw_event
                                )
                                if (
                                    isinstance(event_dict, dict)
                                    and "specversion" in event_dict
                                ):
                                    ce = CloudEvent[Any](**event_dict)
                                else:
                                    ce = CloudEvent[Any](
                                        data=event_dict,
                                        source=stream_name,
                                        type="custom",
                                    )
                                await handler(ce)
                            await self.client.xack(stream_name, group_name, msg_id)
                        except (
                            RuntimeError,
                            ValueError,
                            KeyError,
                            TypeError,
                            AttributeError,
                            OSError,
                        ) as exc:
                            logger.error(
                                f"Error handling claimed pending message {msg_id} on {stream_name}: {exc}"
                            )
                            await self.client.xadd(
                                DLQ_STREAM,
                                {
                                    "original_stream": stream_name,
                                    "msg_id": msg_id,
                                    "error": str(exc),
                                    "event": str(raw_event),
                                },
                            )
                            await self.client.xack(stream_name, group_name, msg_id)
                entries = await self.client.xreadgroup(
                    groupname=group_name,
                    consumername=consumer_name,
                    streams={stream_name: ">"},
                    count=10,
                    block=2000,
                )
                if not entries:
                    continue
                for _, messages in entries:
                    for msg_id, fields in messages:
                        raw_event = fields.get("event") or fields.get("data")
                        try:
                            if raw_event:
                                event_dict = (
                                    json.loads(raw_event)
                                    if isinstance(raw_event, str)
                                    else raw_event
                                )
                                if (
                                    isinstance(event_dict, dict)
                                    and "specversion" in event_dict
                                ):
                                    ce = CloudEvent[Any](**event_dict)
                                else:
                                    ce = CloudEvent[Any](
                                        data=event_dict,
                                        source=stream_name,
                                        type="custom",
                                    )
                                await handler(ce)
                            await self.client.xack(stream_name, group_name, msg_id)
                        except (
                            RuntimeError,
                            ValueError,
                            KeyError,
                            TypeError,
                            AttributeError,
                            OSError,
                        ) as exc:
                            logger.error(
                                f"Error handling message {msg_id} on {stream_name}: {exc}"
                            )
                            await self.client.xadd(
                                DLQ_STREAM,
                                {
                                    "original_stream": stream_name,
                                    "msg_id": msg_id,
                                    "error": str(exc),
                                    "event": str(raw_event),
                                },
                            )
                            await self.client.xack(stream_name, group_name, msg_id)
            except (
                aioredis.RedisError,
                ConnectionError,
                RuntimeError,
                ValueError,
                OSError,
                AttributeError,
            ) as exc:
                if stop_event and stop_event.is_set():
                    break
                logger.error(f"Error in EventBus.consume loop for {stream_name}: {exc}")
                await asyncio.sleep(1)
