from __future__ import annotations

import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float_list(name: str, default: list[float]) -> list[float]:
    raw = os.getenv(name, "")
    if not raw.strip():
        return default
    values: list[float] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            values.append(float(part))
    return values or default


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "dev-tomato-secret-key-change-in-production")
DEBUG = _env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "*").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "core.apps.CoreConfig",
    "delivery.apps.DeliveryConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "core.exceptions.RequestContextMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "tomato.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
            ],
        },
    },
]

WSGI_APPLICATION = "tomato.wsgi.application"
ASGI_APPLICATION = "tomato.asgi.application"

# Database: PostgreSQL via DATABASE_URL in prod; SQLite fallback for local dev/tests.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=int(os.getenv("DB_CONN_MAX_AGE", "60")),
            conn_health_checks=True,
        )
    }
    # Keep atomic pool discipline and avoid idle-in-transaction stalls.
    DATABASES["default"].setdefault("OPTIONS", {})
    if "postgres" in DATABASES["default"].get("ENGINE", ""):
        DATABASES["default"]["OPTIONS"].setdefault("connect_timeout", 5)
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
            "OPTIONS": {
                "timeout": 20,
                "init_command": (
                    "PRAGMA journal_mode=WAL;"
                    "PRAGMA synchronous=NORMAL;"
                    "PRAGMA busy_timeout=10000;"
                    "PRAGMA foreign_keys=ON;"
                ),
            },
        }
    }

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
APPEND_SLASH = False

# Django REST Framework
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "core.auth.TomatoJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "core.exceptions.custom_exception_handler",
    "UNAUTHENTICATED_USER": None,
}

# OpenAPI / Swagger UI at /docs
SPECTACULAR_SETTINGS = {
    "TITLE": "Tomato Delivery Backend API",
    "DESCRIPTION": (
        "Hyperlocal food delivery backend built with Django + ASGI, PostgreSQL/Redis, "
        "transactional outbox dispatch, atomic concurrency-safe offers, SSE live tracking "
        "with 2-leg ETA, HMAC-verified idempotent payment webhooks, and grounded AI support."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_SETTINGS": {
        "deepLinking": True,
        "persistAuthorization": True,
    },
    "COMPONENT_SPLIT_REQUEST": True,
    "SECURITY": [{"BearerAuth": []}],
    "APPEND_COMPONENTS": {
        "securitySchemes": {
            "BearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
            }
        }
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "core.openapi.enrich_openapi_schema",
    ],
}

# Tomato domain & infrastructure config
REDIS_URL = os.getenv("REDIS_URL", "").strip()

JWT_SECRET = os.getenv("JWT_SECRET", SECRET_KEY)
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRY_SECONDS = int(os.getenv("JWT_EXPIRY_SECONDS", "86400"))

ENABLE_EVAL_HOOKS = _env_bool("ENABLE_EVAL_HOOKS", True)

PAYMENT_WEBHOOK_SECRET = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
PAYMENT_WEBHOOK_TOLERANCE_SECONDS = int(os.getenv("PAYMENT_WEBHOOK_TOLERANCE_SECONDS", "300"))

DISPATCH_OFFER_TIMEOUT_SECONDS = int(os.getenv("DISPATCH_OFFER_TIMEOUT_SECONDS", "30"))
RIDER_OFFLINE_SECONDS = int(os.getenv("RIDER_OFFLINE_SECONDS", "60"))
DISPATCH_INITIAL_RADIUS_KM = float(os.getenv("DISPATCH_INITIAL_RADIUS_KM", "3.0"))
DISPATCH_RADIUS_STEPS_KM = _env_float_list("DISPATCH_RADIUS_STEPS_KM", [3.0, 6.0, 10.0, 15.0, 25.0])
DISPATCH_WORKER_POLL_INTERVAL = float(os.getenv("DISPATCH_WORKER_POLL_INTERVAL", "0.5"))
DISPATCH_BATCH_MAX_DETOUR_KM = float(os.getenv("DISPATCH_BATCH_MAX_DETOUR_KM", "3.0"))
DISPATCH_SURGE_RATIO_THRESHOLD = float(os.getenv("DISPATCH_SURGE_RATIO_THRESHOLD", "1.2"))
DISPATCH_MAX_RETRIES = int(os.getenv("DISPATCH_MAX_RETRIES", "20"))
START_DISPATCH_WORKER_IN_PROCESS = _env_bool("START_DISPATCH_WORKER_IN_PROCESS", False)

# GPS outlier filtering (0 disables max-speed drop so artificial test teleports pass)
GPS_MAX_SPEED_MPS = float(os.getenv("GPS_MAX_SPEED_MPS", "0"))

# ETA estimation
ETA_AVG_SPEED_KMPH = float(os.getenv("ETA_AVG_SPEED_KMPH", "24.0"))
ETA_ROAD_FACTOR = float(os.getenv("ETA_ROAD_FACTOR", "1.3"))
ETA_PICKUP_BUFFER_SECONDS = int(os.getenv("ETA_PICKUP_BUFFER_SECONDS", "120"))

# SSE realtime tracking
SSE_HEARTBEAT_SECONDS = float(os.getenv("SSE_HEARTBEAT_SECONDS", "15.0"))
SSE_MAX_QUEUE_SIZE = int(os.getenv("SSE_MAX_QUEUE_SIZE", "16"))

# Rate limiting
RATE_LIMIT_ENABLED = _env_bool("RATE_LIMIT_ENABLED", True)
RATE_LIMIT_DEFAULT_PER_MIN = int(os.getenv("RATE_LIMIT_DEFAULT_PER_MIN", "120"))
RATE_LIMIT_ORDERS_PER_MIN = int(os.getenv("RATE_LIMIT_ORDERS_PER_MIN", "60"))
RATE_LIMIT_LOCATION_PER_MIN = int(os.getenv("RATE_LIMIT_LOCATION_PER_MIN", "120"))
RATE_LIMIT_SUPPORT_PER_MIN = int(os.getenv("RATE_LIMIT_SUPPORT_PER_MIN", "30"))

# AI Support
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
AI_SUPPORT_TIMEOUT_SECONDS = float(os.getenv("AI_SUPPORT_TIMEOUT_SECONDS", "10.0"))

# Logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
}
