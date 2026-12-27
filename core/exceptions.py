from __future__ import annotations

import logging
import uuid
from typing import Any

from django.http import JsonResponse
from rest_framework import status
from rest_framework.exceptions import (
    APIException,
    AuthenticationFailed,
    MethodNotAllowed,
    NotAuthenticated,
    NotFound,
    ParseError,
    PermissionDenied,
    Throttled,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class TomatoAPIError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "BAD_REQUEST"
    default_detail = "The request could not be processed."

    def __init__(
        self,
        code: str = "BAD_REQUEST",
        message: str = "The request could not be processed.",
        http_status: int = status.HTTP_400_BAD_REQUEST,
        details: dict[str, Any] | list[Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.error_code = code
        self.error_message = message
        self.status_code = http_status
        self.error_details = details if details is not None else {}
        self.extra_headers = headers or {}
        super().__init__(detail=message, code=code)


def build_error_payload(
    *,
    code: str,
    message: str,
    details: dict[str, Any] | list[Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details if details is not None else {},
            "request_id": request_id or "",
        }
    }


def _extract_request_id(context: dict[str, Any]) -> str:
    request = context.get("request")
    if request is None:
        return ""
    return getattr(request, "request_id", "") or getattr(
        getattr(request, "_request", None), "request_id", ""
    )


def custom_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    request_id = _extract_request_id(context)

    if isinstance(exc, TomatoAPIError):
        resp = Response(
            build_error_payload(
                code=exc.error_code,
                message=exc.error_message,
                details=exc.error_details,
                request_id=request_id,
            ),
            status=exc.status_code,
        )
        for key, val in exc.extra_headers.items():
            resp[key] = val
        return resp

    drf_response = exception_handler(exc, context)

    if isinstance(exc, ValidationError):
        return Response(
            build_error_payload(
                code="VALIDATION_ERROR",
                message="Invalid request payload or parameters.",
                details=exc.detail if isinstance(exc.detail, (dict, list)) else {"detail": str(exc.detail)},
                request_id=request_id,
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, ParseError):
        return Response(
            build_error_payload(
                code="INVALID_JSON",
                message=str(exc.detail),
                details={},
                request_id=request_id,
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )

    if isinstance(exc, (NotAuthenticated, AuthenticationFailed)):
        return Response(
            build_error_payload(
                code="UNAUTHORIZED",
                message=str(exc.detail),
                details={},
                request_id=request_id,
            ),
            status=status.HTTP_401_UNAUTHORIZED,
        )

    if isinstance(exc, PermissionDenied):
        return Response(
            build_error_payload(
                code="FORBIDDEN",
                message=str(exc.detail),
                details={},
                request_id=request_id,
            ),
            status=status.HTTP_403_FORBIDDEN,
        )

    if isinstance(exc, NotFound):
        return Response(
            build_error_payload(
                code="NOT_FOUND",
                message=str(exc.detail),
                details={},
                request_id=request_id,
            ),
            status=status.HTTP_404_NOT_FOUND,
        )

    if isinstance(exc, MethodNotAllowed):
        return Response(
            build_error_payload(
                code="METHOD_NOT_ALLOWED",
                message=str(exc.detail),
                details={},
                request_id=request_id,
            ),
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    if isinstance(exc, Throttled):
        resp = Response(
            build_error_payload(
                code="RATE_LIMITED",
                message="Too many requests. Please slow down.",
                details={"retry_after_seconds": exc.wait},
                request_id=request_id,
            ),
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        if exc.wait is not None:
            resp["Retry-After"] = str(int(max(1, exc.wait)))
        return resp

    if drf_response is not None:
        return Response(
            build_error_payload(
                code=getattr(exc, "default_code", "API_ERROR").upper(),
                message=str(drf_response.data.get("detail", "Request failed."))
                if isinstance(drf_response.data, dict)
                else str(drf_response.data),
                details=drf_response.data if isinstance(drf_response.data, (dict, list)) else {},
                request_id=request_id,
            ),
            status=drf_response.status_code,
        )

    logger.exception("Unhandled exception [request_id=%s]", request_id, exc_info=exc)
    return Response(
        build_error_payload(
            code="INTERNAL_ERROR",
            message="An unexpected internal error occurred.",
            details={},
            request_id=request_id,
        ),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


class RequestContextMiddleware:
    """Attaches a request_id, security headers, and guarantees JSON errors for 404/500."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        request_id = incoming_id[:64] if incoming_id else uuid.uuid4().hex
        request.request_id = request_id

        response = self.get_response(request)
        response["X-Request-ID"] = request_id
        response["X-Content-Type-Options"] = "nosniff"
        return response

    def process_exception(self, request, exception):
        request_id = getattr(request, "request_id", "")
        logger.exception("Unhandled middleware exception [request_id=%s]", request_id, exc_info=exception)
        return JsonResponse(
            build_error_payload(
                code="INTERNAL_ERROR",
                message="An unexpected internal error occurred.",
                details={},
                request_id=request_id,
            ),
            status=500,
        )
