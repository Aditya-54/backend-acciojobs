from __future__ import annotations

import math

from django.conf import settings

EARTH_RADIUS_KM = 6371.0088


def is_valid_lat_lng(lat: object, lng: object) -> bool:
    if isinstance(lat, bool) or isinstance(lng, bool):
        return False
    try:
        lat_f = float(lat)  # type: ignore[arg-type]
        lng_f = float(lng)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
        return False
    return -90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def travel_seconds(distance_km: float) -> int:
    speed_kmph = max(5.0, float(settings.ETA_AVG_SPEED_KMPH))
    road_factor = max(1.0, float(settings.ETA_ROAD_FACTOR))
    effective_km = max(0.0, distance_km) * road_factor
    return int(round((effective_km / speed_kmph) * 3600.0))


def calculate_order_eta_seconds(
    *,
    status: str,
    pickup_lat: float,
    pickup_lng: float,
    delivery_lat: float,
    delivery_lng: float,
    rider_lat: float | None = None,
    rider_lng: float | None = None,
) -> int | None:
    """Two-leg ETA before pickup (rider->restaurant + buffer + restaurant->customer),
    one-leg after pickup (rider->customer), 0 when delivered/cancelled."""
    if status in {"DELIVERED", "CANCELLED"}:
        return 0

    last_mile_km = haversine_km(pickup_lat, pickup_lng, delivery_lat, delivery_lng)

    if status == "PICKED_UP":
        if rider_lat is not None and rider_lng is not None:
            return max(30, travel_seconds(haversine_km(rider_lat, rider_lng, delivery_lat, delivery_lng)))
        return max(60, travel_seconds(last_mile_km))

    if rider_lat is not None and rider_lng is not None:
        first_mile_km = haversine_km(rider_lat, rider_lng, pickup_lat, pickup_lng)
        buffer_s = int(settings.ETA_PICKUP_BUFFER_SECONDS)
        return max(60, travel_seconds(first_mile_km) + buffer_s + travel_seconds(last_mile_km))

    # No assigned rider yet: estimate baseline prep/pickup buffer + last mile.
    prep_buffer = int(settings.ETA_PICKUP_BUFFER_SECONDS) + (300 if status in {"PLACED", "ACCEPTED"} else 180)
    return max(120, prep_buffer + travel_seconds(last_mile_km))


def calculate_batch_detour_km(
    *,
    rider_lat: float,
    rider_lng: float,
    active_pickup_lat: float,
    active_pickup_lng: float,
    active_delivery_lat: float,
    active_delivery_lng: float,
    active_picked_up: bool,
    new_pickup_lat: float,
    new_pickup_lng: float,
    new_delivery_lat: float,
    new_delivery_lng: float,
) -> float:
    """FoodMatch-inspired marginal detour cost (km) to stack a 2nd order onto a rider's route.
    Evaluates feasible pickup-before-dropoff permutations and returns the minimum extra km."""
    if active_picked_up:
        base = haversine_km(rider_lat, rider_lng, active_delivery_lat, active_delivery_lng)
        # Option 1: pick up new, drop active, drop new
        route1 = (
            haversine_km(rider_lat, rider_lng, new_pickup_lat, new_pickup_lng)
            + haversine_km(new_pickup_lat, new_pickup_lng, active_delivery_lat, active_delivery_lng)
            + haversine_km(active_delivery_lat, active_delivery_lng, new_delivery_lat, new_delivery_lng)
        )
        # Option 2: drop active first, then pick up & drop new
        route2 = (
            base
            + haversine_km(active_delivery_lat, active_delivery_lng, new_pickup_lat, new_pickup_lng)
            + haversine_km(new_pickup_lat, new_pickup_lng, new_delivery_lat, new_delivery_lng)
        )
        # Marginal detour relative to finishing active and starting new from active dropoff
        standalone_new = haversine_km(new_pickup_lat, new_pickup_lng, new_delivery_lat, new_delivery_lng)
        best_combined = min(route1, route2)
        return max(0.0, best_combined - (base + standalone_new))

    base_a = haversine_km(rider_lat, rider_lng, active_pickup_lat, active_pickup_lng) + haversine_km(
        active_pickup_lat, active_pickup_lng, active_delivery_lat, active_delivery_lng
    )
    standalone_b = haversine_km(new_pickup_lat, new_pickup_lng, new_delivery_lat, new_delivery_lng)

    # Feasible routes picking up both before dropping either
    # P1 -> P2 -> D1 -> D2
    r1 = (
        haversine_km(rider_lat, rider_lng, active_pickup_lat, active_pickup_lng)
        + haversine_km(active_pickup_lat, active_pickup_lng, new_pickup_lat, new_pickup_lng)
        + haversine_km(new_pickup_lat, new_pickup_lng, active_delivery_lat, active_delivery_lng)
        + haversine_km(active_delivery_lat, active_delivery_lng, new_delivery_lat, new_delivery_lng)
    )
    # P1 -> P2 -> D2 -> D1
    r2 = (
        haversine_km(rider_lat, rider_lng, active_pickup_lat, active_pickup_lng)
        + haversine_km(active_pickup_lat, active_pickup_lng, new_pickup_lat, new_pickup_lng)
        + standalone_b
        + haversine_km(new_delivery_lat, new_delivery_lng, active_delivery_lat, active_delivery_lng)
    )
    # P2 -> P1 -> D1 -> D2
    r3 = (
        haversine_km(rider_lat, rider_lng, new_pickup_lat, new_pickup_lng)
        + haversine_km(new_pickup_lat, new_pickup_lng, active_pickup_lat, active_pickup_lng)
        + haversine_km(active_pickup_lat, active_pickup_lng, active_delivery_lat, active_delivery_lng)
        + haversine_km(active_delivery_lat, active_delivery_lng, new_delivery_lat, new_delivery_lng)
    )
    return max(0.0, min(r1, r2, r3) - (base_a + standalone_b))
