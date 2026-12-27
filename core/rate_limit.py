from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque

from django.conf import settings

from core.exceptions import TomatoAPIError

logger = logging.getLogger(__name__)

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover
    redis = None  # type: ignore


_REDIS_CLIENT = None
_REDIS_CHECKED = False
_REDIS_LOCK = threading.Lock()


def get_redis_client():
    """Returns a shared Redis client when REDIS_URL is configured and reachable, else None."""
    global _REDIS_CLIENT, _REDIS_CHECKED
    url = getattr(settings, "REDIS_URL", "").strip()
    if not url or redis is None:
        return None
    if _REDIS_CHECKED:
        return _REDIS_CLIENT
    with _REDIS_LOCK:
        if _REDIS_CHECKED:
            return _REDIS_CLIENT
        try:
            client = redis.Redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                health_check_interval=30,
            )
            client.ping()
            _REDIS_CLIENT = client
            logger.info("Connected to Redis backend.")
        except Exception as exc:
            logger.warning("Redis unavailable (%s); falling back to in-process backend.", exc)
            _REDIS_CLIENT = None
        _REDIS_CHECKED = True
    return _REDIS_CLIENT


def reset_redis_client_for_tests() -> None:
    global _REDIS_CLIENT, _REDIS_CHECKED
    with _REDIS_LOCK:
        _REDIS_CLIENT = None
        _REDIS_CHECKED = False


class _InMemoryRateLimiter:
    """Bounded sliding-window limiter with periodic cleanup so memory cannot grow unbounded."""

    def __init__(self, max_keys: int = 20_000) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._last_gc = time.monotonic()

    def check(self, key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int, int, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if now - self._last_gc > 30.0 or len(self._buckets) > self._max_keys:
                self._gc(now - window_seconds)
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(math.ceil((dq[0] + window_seconds) - now)))
                return (False, limit, 0, retry_after)
            dq.append(now)
            remaining = max(0, limit - len(dq))
            return (True, limit, remaining, 0)

    def _gc(self, cutoff: float) -> None:
        self._last_gc = time.monotonic()
        stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            self._buckets.pop(k, None)
        if len(self._buckets) > self._max_keys:
            # Evict oldest inserted keys as a hard memory cap.
            overflow = len(self._buckets) - self._max_keys
            for k in list(self._buckets.keys())[:overflow]:
                self._buckets.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


_memory_limiter = _InMemoryRateLimiter()


def clear_rate_limits() -> None:
    _memory_limiter.clear()


def check_rate_limit(*, scope: str, identifier: str, limit_per_min: int) -> tuple[bool, int, int, int]:
    if not getattr(settings, "RATE_LIMIT_ENABLED", True) or limit_per_min <= 0:
        return (True, limit_per_min, limit_per_min, 0)

    window = 60
    bucket = int(time.time() // window)
    redis_client = get_redis_client()
    if redis_client is not None:
        key = f"tomato:rl:{scope}:{identifier}:{bucket}"
        try:
            pipe = redis_client.pipeline()
            pipe.incr(key)
            pipe.expire(key, window + 5)
            count, _ = pipe.execute()
            count_int = int(count)
            if count_int > limit_per_min:
                retry_after = max(1, window - int(time.time() % window))
                return (False, limit_per_min, 0, retry_after)
            return (True, limit_per_min, max(0, limit_per_min - count_int), 0)
        except Exception as exc:
            logger.warning("Redis rate limit failed (%s); using in-process fallback.", exc)

    return _memory_limiter.check(f"{scope}:{identifier}", limit_per_min, window_seconds=window)


def enforce_rate_limit(request, *, scope: str, limit_per_min: int, identifier: str | None = None) -> None:
    if identifier is None:
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            identifier = f"{user.role}:{user.id}"
        else:
            xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
            identifier = xff.split(",")[0].strip() if xff else (request.META.get("REMOTE_ADDR") or "unknown")
    allowed, limit, remaining, retry_after = check_rate_limit(
        scope=scope,
        identifier=identifier,
        limit_per_min=limit_per_min,
    )
    if not allowed:
        raise TomatoAPIError(
            code="RATE_LIMITED",
            message=f"Rate limit exceeded for '{scope}'. Try again in {retry_after}s.",
            http_status=429,
            details={"scope": scope, "limit_per_min": limit, "remaining": remaining, "retry_after_seconds": retry_after},
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
            },
        )
