from __future__ import annotations

import json
import logging
import threading
from collections import deque
from typing import Any

from core.rate_limit import get_redis_client

logger = logging.getLogger(__name__)

DISPATCH_QUEUE_KEY = "tomato:queue:dispatch"

_mem_lock = threading.Lock()
_mem_queue: deque[dict[str, Any]] = deque()
_wakeup_event = threading.Event()


def enqueue_dispatch_job(payload: dict[str, Any]) -> None:
    """Push a dispatch job onto Redis queue (or in-process fallback) and wake worker immediately."""
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            redis_client.rpush(DISPATCH_QUEUE_KEY, json.dumps(payload))
            _wakeup_event.set()
            return
        except Exception as exc:
            logger.warning("Redis queue push failed (%s); falling back to memory queue.", exc)

    with _mem_lock:
        _mem_queue.append(payload)
    _wakeup_event.set()


def dequeue_dispatch_job(timeout_seconds: float = 0.5) -> dict[str, Any] | None:
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            raw = redis_client.lpop(DISPATCH_QUEUE_KEY)
            if raw:
                return json.loads(raw)
        except Exception as exc:
            logger.warning("Redis queue pop failed (%s); checking memory queue.", exc)

    with _mem_lock:
        if _mem_queue:
            return _mem_queue.popleft()

    _wakeup_event.wait(timeout=max(0.05, timeout_seconds))
    _wakeup_event.clear()

    if redis_client is not None:
        try:
            raw = redis_client.lpop(DISPATCH_QUEUE_KEY)
            if raw:
                return json.loads(raw)
        except Exception:
            pass

    with _mem_lock:
        if _mem_queue:
            return _mem_queue.popleft()
    return None


def wake_dispatch_worker() -> None:
    _wakeup_event.set()


def clear_dispatch_queue() -> None:
    with _mem_lock:
        _mem_queue.clear()
    _wakeup_event.clear()
