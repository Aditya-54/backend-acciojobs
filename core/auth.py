from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Iterable

import jwt
from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

VALID_ROLES = frozenset({"customer", "restaurant", "rider", "admin"})


@dataclass(frozen=True, slots=True)
class TomatoPrincipal:
    id: str
    role: str
    capacity: int | None = None
    jti: str = ""

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False

    def __str__(self) -> str:
        return f"{self.role}:{self.id}"


def issue_token(actor_id: str, role: str, capacity: int | None = None, ttl_seconds: int | None = None) -> str:
    if role not in VALID_ROLES:
        raise ValueError(f"Unsupported role: {role}")
    now = int(time.time())
    exp = now + (ttl_seconds if ttl_seconds is not None else settings.JWT_EXPIRY_SECONDS)
    payload: dict[str, object] = {
        "sub": str(actor_id),
        "role": role,
        "iat": now,
        "exp": exp,
        "jti": uuid.uuid4().hex,
    }
    if capacity is not None:
        payload["cap"] = int(capacity)
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> TomatoPrincipal:
    if not token or not isinstance(token, str):
        raise AuthenticationFailed("Missing authentication token.")
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationFailed("Authentication token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationFailed("Invalid authentication token.") from exc

    sub = str(payload.get("sub", "")).strip()
    role = str(payload.get("role", "")).strip()
    if not sub or role not in VALID_ROLES:
        raise AuthenticationFailed("Malformed authentication token claims.")
    cap = payload.get("cap")
    return TomatoPrincipal(
        id=sub,
        role=role,
        capacity=int(cap) if cap is not None else None,
        jti=str(payload.get("jti", "")),
    )


def extract_bearer_token(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None


class TomatoJWTAuthentication(BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return None
        parts = auth_header.strip().split(" ")
        if len(parts) != 2 or parts[0].lower() != self.keyword.lower():
            raise AuthenticationFailed("Authorization header must be 'Bearer <token>'.")
        principal = decode_token(parts[1].strip())
        return (principal, parts[1].strip())

    def authenticate_header(self, request) -> str:
        return self.keyword


try:
    from drf_spectacular.extensions import OpenApiAuthenticationExtension

    class TomatoJWTAuthScheme(OpenApiAuthenticationExtension):
        target_class = "core.auth.TomatoJWTAuthentication"
        name = "BearerAuth"

        def get_security_definition(self, auto_schema):
            return {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
            }
except ImportError:  # pragma: no cover
    pass


def require_roles(roles: Iterable[str]):
    allowed = frozenset(roles)

    class RolePermission(BasePermission):
        message = f"Requires one of roles: {', '.join(sorted(allowed))}."

        def has_permission(self, request, view) -> bool:
            user = getattr(request, "user", None)
            if not isinstance(user, TomatoPrincipal):
                return False
            return user.role in allowed

    return RolePermission
