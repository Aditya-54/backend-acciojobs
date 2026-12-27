from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

from core.rate_limit import get_redis_client

logger = logging.getLogger(__name__)

CHANNEL_PREFIX = "tomato:order:track:"
TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})


@dataclass(eq=False)
class _CoalescingSubscriber:
    """Bounded SSE subscriber buffer implementing 'latest-coordinate-wins' backpressure.
    Non-coalescible events (status changes, rider assignments, terminal events) are preserved;
    stale intermediate location updates are replaced by the newest location ping so slow clients
    never bloat server RAM."""

    loop: asyncio.AbstractEventLoop
    max_events: int = 16
    events: deque[dict[str, Any]] = field(default_factory=deque)
    pending_location: dict[str, Any] | None = None
    notify_event: asyncio.Event = field(default_factory=asyncio.Event)
    closed: bool = False

    def push_threadsafe(self, event: dict[str, Any]) -> None:
        def _apply() -> None:
            if self.closed:
                return
            event_type = event.get("event", "update")
            if event_type == "location":
                # Latest-coordinate-wins coalescing: O(1) memory even if client stalls!
                self.pending_location = event
            else:
                if len(self.events) >= self.max_events:
                    # Drop oldest non-terminal update only as absolute safety valve.
                    if self.events and not self.events[0].get("terminal"):
                        self.events.popleft()
                self.events.append(event)
            self.notify_event.set()

        try:
            self.loop.call_soon_threadsafe(_apply)
        except RuntimeError:
            self.closed = True

    def pop_next(self) -> dict[str, Any] | None:
        if self.events:
            return self.events.popleft()
        if self.pending_location is not None:
            loc = self.pending_location
            self.pending_location = None
            return loc
        return None

    def has_data(self) -> bool:
        return bool(self.events) or self.pending_location is not None


class RealtimeHub:
    """Thread-safe in-process pub/sub hub paired with Redis Pub/Sub for multi-worker scale."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[_CoalescingSubscriber]] = {}

    def subscribe(self, order_id: str, loop: asyncio.AbstractEventLoop) -> _CoalescingSubscriber:
        max_q = int(getattr(settings, "SSE_MAX_QUEUE_SIZE", 16))
        sub = _CoalescingSubscriber(loop=loop, max_events=max(4, max_q))
        with self._lock:
            self._subscribers.setdefault(order_id, set()).add(sub)
        return sub

    def unsubscribe(self, order_id: str, sub: _CoalescingSubscriber) -> None:
        sub.closed = True
        with self._lock:
            subs = self._subscribers.get(order_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    self._subscribers.pop(order_id, None)

    def publish_local(self, order_id: str, event: dict[str, Any]) -> int:
        with self._lock:
            subs = list(self._subscribers.get(order_id, ()))
        for sub in subs:
            sub.push_threadsafe(event)
        return len(subs)

    def active_subscribers(self, order_id: str | None = None) -> int:
        with self._lock:
            if order_id is not None:
                return len(self._subscribers.get(order_id, ()))
            return sum(len(s) for s in self._subscribers.values())


hub = RealtimeHub()

_REDIS_SUB_LOCK = threading.Lock()
_REDIS_SUB_STARTED = False


def _ensure_redis_subscriber_loop() -> None:
    """Single shared PSUBSCRIBE thread per web process (1 Redis connection for ALL SSE clients!).
    Ensures events emitted by a separate dispatch worker container reach every open SSE stream."""
    global _REDIS_SUB_STARTED
    if _REDIS_SUB_STARTED:
        return
    with _REDIS_SUB_LOCK:
        if _REDIS_SUB_STARTED:
            return
        redis_client = get_redis_client()
        if redis_client is None:
            return

        def _listen() -> None:
            while True:
                try:
                    pubsub = redis_client.pubsub(ignore_subscribe_messages=True)
                    pubsub.psubscribe(f"{CHANNEL_PREFIX}*")
                    for message in pubsub.listen():
                        if message.get("type") != "pmessage":
                            continue
                        raw_channel = str(message.get("channel", ""))
                        order_id = raw_channel.removeprefix(CHANNEL_PREFIX)
                        raw_data = message.get("data")
                        if not order_id or not raw_data:
                            continue
                        payload = json.loads(raw_data)
                        hub.publish_local(order_id, payload)
                except Exception as exc:
                    logger.warning("Redis Pub/Sub listener reconnecting after error: %s", exc)
                    time.sleep(1.0)

        t = threading.Thread(target=_listen, name="tomato-redis-pubsub", daemon=True)
        t.start()
        _REDIS_SUB_STARTED = True


def ensure_realtime_listener() -> None:
    _ensure_redis_subscriber_loop()


def publish_order_event(
    *,
    order_id: str,
    event_type: str,
    data: dict[str, Any],
    terminal: bool = False,
) -> None:
    payload = {
        "event": event_type,
        "order_id": str(order_id),
        "ts": time.time(),
        "terminal": terminal,
        "data": data,
    }
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            # Publish to Redis when configured; if subscriber loop is active it fans out locally
            # so avoid duplicate local delivery when listener is running.
            redis_client.publish(f"{CHANNEL_PREFIX}{order_id}", json.dumps(payload))
            if _REDIS_SUB_STARTED:
                return
        except Exception as exc:
            logger.warning("Redis publish failed for order %s (%s); delivering locally.", order_id, exc)
    hub.publish_local(str(order_id), payload)


def format_sse_frame(event_name: str, data: dict[str, Any], event_id: str | None = None) -> bytes:
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'), default=str)}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")
