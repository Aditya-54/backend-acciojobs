from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from django.conf import settings

from core.geo import haversine_km
from core.rate_limit import get_redis_client

logger = logging.getLogger(__name__)

GEO_KEY = "tomato:riders:geo"
LAST_SEEN_KEY = "tomato:riders:last_seen"
META_KEY_PREFIX = "tomato:rider:meta:"


@dataclass(frozen=True, slots=True)
class RiderLocation:
    rider_id: str
    lat: float
    lng: float
    ts: float
    is_online: bool
    accuracy_m: float | None = None
    heading: float | None = None
    speed_mps: float | None = None


@dataclass(frozen=True, slots=True)
class NearbyRider:
    rider_id: str
    lat: float
    lng: float
    distance_km: float
    last_seen_ts: float


@dataclass(frozen=True, slots=True)
class LocationUpdateResult:
    accepted: bool
    reason: str
    location: RiderLocation | None
    storage_backend: str


class _InMemoryLocationStore:
    """Thread-safe fallback mirroring Redis GEO + last_seen ZSET semantics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, float, float, float | None, float | None, float | None]] = {}

    def update(
        self,
        *,
        rider_id: str,
        lat: float,
        lng: float,
        ts: float,
        offline_seconds: float,
        max_speed_mps: float,
        accuracy_m: float | None,
        heading: float | None,
        speed_mps: float | None,
        check_timestamp: bool,
    ) -> LocationUpdateResult:
        now = time.time()
        with self._lock:
            existing = self._entries.get(rider_id)
            if existing is not None:
                prev_lat, prev_lng, prev_ts, _, _, _ = existing
                if check_timestamp and ts < prev_ts:
                    loc = RiderLocation(
                        rider_id=rider_id,
                        lat=prev_lat,
                        lng=prev_lng,
                        ts=prev_ts,
                        is_online=(now - prev_ts) <= offline_seconds,
                    )
                    return LocationUpdateResult(
                        accepted=False,
                        reason="out_of_order_timestamp",
                        location=loc,
                        storage_backend="memory",
                    )
                if max_speed_mps > 0 and check_timestamp:
                    dt = ts - prev_ts
                    if dt > 0:
                        dist_m = haversine_km(prev_lat, prev_lng, lat, lng) * 1000.0
                        implied_speed = dist_m / dt
                        if implied_speed > max_speed_mps:
                            loc = RiderLocation(
                                rider_id=rider_id,
                                lat=prev_lat,
                                lng=prev_lng,
                                ts=prev_ts,
                                is_online=(now - prev_ts) <= offline_seconds,
                            )
                            return LocationUpdateResult(
                                accepted=False,
                                reason="outlier_impossible_jump",
                                location=loc,
                                storage_backend="memory",
                            )
            effective_ts = ts if check_timestamp else now
            self._entries[rider_id] = (lat, lng, effective_ts, accuracy_m, heading, speed_mps)
            loc = RiderLocation(
                rider_id=rider_id,
                lat=lat,
                lng=lng,
                ts=effective_ts,
                is_online=True,
                accuracy_m=accuracy_m,
                heading=heading,
                speed_mps=speed_mps,
            )
            return LocationUpdateResult(
                accepted=True,
                reason="accepted",
                location=loc,
                storage_backend="memory",
            )

    def get(self, rider_id: str, now_ts: float, offline_seconds: float) -> RiderLocation | None:
        with self._lock:
            entry = self._entries.get(rider_id)
            if entry is None:
                return None
            lat, lng, ts, acc, heading, speed = entry
            return RiderLocation(
                rider_id=rider_id,
                lat=lat,
                lng=lng,
                ts=ts,
                is_online=(now_ts - ts) <= offline_seconds,
                accuracy_m=acc,
                heading=heading,
                speed_mps=speed,
            )

    def find_nearest(
        self,
        *,
        lat: float,
        lng: float,
        radius_km: float,
        limit: int,
        now_ts: float,
        offline_seconds: float,
    ) -> list[NearbyRider]:
        cutoff = now_ts - offline_seconds
        matches: list[NearbyRider] = []
        with self._lock:
            for rider_id, (rlat, rlng, ts, _, _, _) in self._entries.items():
                if ts < cutoff:
                    continue
                dist = haversine_km(lat, lng, rlat, rlng)
                if dist <= radius_km:
                    matches.append(
                        NearbyRider(
                            rider_id=rider_id,
                            lat=rlat,
                            lng=rlng,
                            distance_km=dist,
                            last_seen_ts=ts,
                        )
                    )
        matches.sort(key=lambda r: r.distance_km)
        return matches[:limit]

    def count_online(self, now_ts: float, offline_seconds: float) -> int:
        cutoff = now_ts - offline_seconds
        with self._lock:
            return sum(1 for (_, _, ts, _, _, _) in self._entries.values() if ts >= cutoff)

    def prune_offline(self, now_ts: float, offline_seconds: float) -> int:
        cutoff = now_ts - (offline_seconds * 2.0)
        with self._lock:
            stale = [rid for rid, (_, _, ts, _, _, _) in self._entries.items() if ts < cutoff]
            for rid in stale:
                self._entries.pop(rid, None)
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def set_last_seen(self, rider_id: str, ts: float) -> bool:
        with self._lock:
            entry = self._entries.get(rider_id)
            if entry is None:
                return False
            lat, lng, _, acc, heading, speed = entry
            self._entries[rider_id] = (lat, lng, ts, acc, heading, speed)
            return True


_memory_store = _InMemoryLocationStore()


def clear_location_store() -> None:
    _memory_store.clear()


def set_rider_last_seen_ts(rider_id: str, ts: float) -> bool:
    """Test/ops helper to simulate passage of time (silence) without triggering out-of-order rejection."""
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            pipe = redis_client.pipeline()
            pipe.zadd(LAST_SEEN_KEY, {rider_id: ts})
            pipe.hset(_meta_key(rider_id), "ts", str(ts))
            pipe.execute()
            return True
        except Exception:
            pass
    return _memory_store.set_last_seen(rider_id, ts)


def _meta_key(rider_id: str) -> str:
    return f"{META_KEY_PREFIX}{rider_id}"


def update_rider_location(
    *,
    rider_id: str,
    lat: float,
    lng: float,
    client_ts: float | None = None,
    accuracy_m: float | None = None,
    heading: float | None = None,
    speed_mps: float | None = None,
) -> LocationUpdateResult:
    now_ts = time.time()
    offline_s = float(settings.RIDER_OFFLINE_SECONDS)
    max_speed_mps = float(settings.GPS_MAX_SPEED_MPS)
    check_ts = client_ts is not None
    ts = float(client_ts) if client_ts is not None else now_ts

    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            prev_meta = redis_client.hgetall(_meta_key(rider_id))
            if prev_meta:
                prev_ts = float(prev_meta.get("ts", "0"))
                prev_lat = float(prev_meta.get("lat", "0"))
                prev_lng = float(prev_meta.get("lng", "0"))
                if check_ts and ts < prev_ts:
                    loc = RiderLocation(
                        rider_id=rider_id,
                        lat=prev_lat,
                        lng=prev_lng,
                        ts=prev_ts,
                        is_online=(now_ts - prev_ts) <= offline_s,
                    )
                    return LocationUpdateResult(
                        accepted=False,
                        reason="out_of_order_timestamp",
                        location=loc,
                        storage_backend="redis",
                    )
                if max_speed_mps > 0 and check_ts:
                    dt = ts - prev_ts
                    if dt > 0:
                        dist_m = haversine_km(prev_lat, prev_lng, lat, lng) * 1000.0
                        if (dist_m / dt) > max_speed_mps:
                            loc = RiderLocation(
                                rider_id=rider_id,
                                lat=prev_lat,
                                lng=prev_lng,
                                ts=prev_ts,
                                is_online=(now_ts - prev_ts) <= offline_s,
                            )
                            return LocationUpdateResult(
                                accepted=False,
                                reason="outlier_impossible_jump",
                                location=loc,
                                storage_backend="redis",
                            )

            effective_ts = ts if check_ts else now_ts
            pipe = redis_client.pipeline()
            pipe.geoadd(GEO_KEY, (lng, lat, rider_id))
            pipe.zadd(LAST_SEEN_KEY, {rider_id: effective_ts})
            meta_mapping: dict[str, str] = {
                "lat": str(lat),
                "lng": str(lng),
                "ts": str(effective_ts),
            }
            if accuracy_m is not None:
                meta_mapping["accuracy_m"] = str(accuracy_m)
            if heading is not None:
                meta_mapping["heading"] = str(heading)
            if speed_mps is not None:
                meta_mapping["speed_mps"] = str(speed_mps)
            pipe.hset(_meta_key(rider_id), mapping=meta_mapping)
            # Keep metadata auto-expiring after 3x offline threshold to avoid unbounded RAM.
            pipe.expire(_meta_key(rider_id), int(max(180, offline_s * 3)))
            pipe.execute()

            return LocationUpdateResult(
                accepted=True,
                reason="accepted",
                location=RiderLocation(
                    rider_id=rider_id,
                    lat=lat,
                    lng=lng,
                    ts=effective_ts,
                    is_online=True,
                    accuracy_m=accuracy_m,
                    heading=heading,
                    speed_mps=speed_mps,
                ),
                storage_backend="redis",
            )
        except Exception as exc:
            logger.warning("Redis GEO write failed (%s); falling back to memory store.", exc)

    return _memory_store.update(
        rider_id=rider_id,
        lat=lat,
        lng=lng,
        ts=ts,
        offline_seconds=offline_s,
        max_speed_mps=max_speed_mps,
        accuracy_m=accuracy_m,
        heading=heading,
        speed_mps=speed_mps,
        check_timestamp=check_ts,
    )


def get_rider_location(rider_id: str, now_ts: float | None = None) -> RiderLocation | None:
    now = time.time() if now_ts is None else now_ts
    offline_s = float(settings.RIDER_OFFLINE_SECONDS)
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            meta = redis_client.hgetall(_meta_key(rider_id))
            if not meta:
                score = redis_client.zscore(LAST_SEEN_KEY, rider_id)
                pos = redis_client.geopos(GEO_KEY, rider_id)
                if score is None or not pos or pos[0] is None:
                    return None
                lng, lat = pos[0]
                return RiderLocation(
                    rider_id=rider_id,
                    lat=float(lat),
                    lng=float(lng),
                    ts=float(score),
                    is_online=(now - float(score)) <= offline_s,
                )
            ts = float(meta["ts"])
            return RiderLocation(
                rider_id=rider_id,
                lat=float(meta["lat"]),
                lng=float(meta["lng"]),
                ts=ts,
                is_online=(now - ts) <= offline_s,
                accuracy_m=float(meta["accuracy_m"]) if "accuracy_m" in meta else None,
                heading=float(meta["heading"]) if "heading" in meta else None,
                speed_mps=float(meta["speed_mps"]) if "speed_mps" in meta else None,
            )
        except Exception as exc:
            logger.warning("Redis get_rider_location failed (%s); checking memory store.", exc)

    return _memory_store.get(rider_id, now, offline_s)


def find_nearest_online_riders(
    *,
    lat: float,
    lng: float,
    radius_km: float,
    limit: int = 50,
    now_ts: float | None = None,
) -> list[NearbyRider]:
    now = time.time() if now_ts is None else now_ts
    offline_s = float(settings.RIDER_OFFLINE_SECONDS)
    cutoff = now - offline_s

    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            results = redis_client.geosearch(
                GEO_KEY,
                longitude=lng,
                latitude=lat,
                radius=radius_km,
                unit="km",
                sort="ASC",
                count=max(limit * 2, 50),
                withdist=True,
                withcoord=True,
            )
            if not results:
                return []
            candidate_ids = [item[0] for item in results]
            pipe = redis_client.pipeline()
            for rid in candidate_ids:
                pipe.zscore(LAST_SEEN_KEY, rid)
            scores = pipe.execute()

            nearby: list[NearbyRider] = []
            for item, score in zip(results, scores):
                if score is None or float(score) < cutoff:
                    continue
                rid, dist_km, (rlng, rlat) = item
                nearby.append(
                    NearbyRider(
                        rider_id=str(rid),
                        lat=float(rlat),
                        lng=float(rlng),
                        distance_km=float(dist_km),
                        last_seen_ts=float(score),
                    )
                )
                if len(nearby) >= limit:
                    break
            return nearby
        except Exception as exc:
            logger.warning("Redis GEOSEARCH failed (%s); using memory store.", exc)

    return _memory_store.find_nearest(
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        limit=limit,
        now_ts=now,
        offline_seconds=offline_s,
    )


def count_online_riders(now_ts: float | None = None) -> int:
    now = time.time() if now_ts is None else now_ts
    offline_s = float(settings.RIDER_OFFLINE_SECONDS)
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            return int(redis_client.zcount(LAST_SEEN_KEY, now - offline_s, "+inf"))
        except Exception as exc:
            logger.warning("Redis count_online_riders failed (%s); using memory store.", exc)
    return _memory_store.count_online(now, offline_s)


def prune_offline_riders(now_ts: float | None = None) -> int:
    now = time.time() if now_ts is None else now_ts
    offline_s = float(settings.RIDER_OFFLINE_SECONDS)
    redis_client = get_redis_client()
    if redis_client is not None:
        try:
            cutoff = now - (offline_s * 2.0)
            stale_ids = redis_client.zrangebyscore(LAST_SEEN_KEY, "-inf", cutoff)
            if not stale_ids:
                return 0
            pipe = redis_client.pipeline()
            pipe.zrem(LAST_SEEN_KEY, *stale_ids)
            pipe.zrem(GEO_KEY, *stale_ids)
            for rid in stale_ids:
                pipe.delete(_meta_key(str(rid)))
            pipe.execute()
            return len(stale_ids)
        except Exception as exc:
            logger.warning("Redis prune_offline_riders failed (%s); using memory store.", exc)
    return _memory_store.prune_offline(now, offline_s)
