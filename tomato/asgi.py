import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tomato.settings")

django_asgi_app = get_asgi_application()


def _maybe_start_embedded_worker() -> None:
    from django.conf import settings

    if getattr(settings, "START_DISPATCH_WORKER_IN_PROCESS", False):
        from delivery.dispatch import start_embedded_worker

        start_embedded_worker()


_maybe_start_embedded_worker()

application = django_asgi_app
