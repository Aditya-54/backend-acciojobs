from __future__ import annotations

from delivery.models import ActorRole, OrderStatus

# Strictly legal transitions in the Tomato order state machine.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    OrderStatus.PLACED: frozenset({OrderStatus.ACCEPTED, OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
    OrderStatus.READY: frozenset({OrderStatus.PICKED_UP, OrderStatus.CANCELLED}),
    OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

# Which roles are allowed to trigger each (from -> to) transition.
TRANSITION_ROLES: dict[tuple[str, str], frozenset[str]] = {
    (OrderStatus.PLACED, OrderStatus.ACCEPTED): frozenset({ActorRole.RESTAURANT, ActorRole.ADMIN}),
    (OrderStatus.ACCEPTED, OrderStatus.READY): frozenset({ActorRole.RESTAURANT, ActorRole.ADMIN}),
    (OrderStatus.READY, OrderStatus.PICKED_UP): frozenset({ActorRole.RIDER, ActorRole.ADMIN}),
    (OrderStatus.PICKED_UP, OrderStatus.DELIVERED): frozenset({ActorRole.RIDER, ActorRole.ADMIN}),
    (OrderStatus.PLACED, OrderStatus.CANCELLED): frozenset(
        {ActorRole.CUSTOMER, ActorRole.RESTAURANT, ActorRole.ADMIN}
    ),
    (OrderStatus.ACCEPTED, OrderStatus.CANCELLED): frozenset(
        {ActorRole.CUSTOMER, ActorRole.RESTAURANT, ActorRole.ADMIN}
    ),
    (OrderStatus.READY, OrderStatus.CANCELLED): frozenset({ActorRole.RESTAURANT, ActorRole.ADMIN}),
}

TERMINAL_ORDER_STATUSES = frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})


def is_transition_allowed(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED_TRANSITIONS.get(from_status, frozenset())


def allowed_roles_for_transition(from_status: str, to_status: str) -> frozenset[str]:
    return TRANSITION_ROLES.get((from_status, to_status), frozenset())
