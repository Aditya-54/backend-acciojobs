from __future__ import annotations

import signal
import threading

from django.core.management.base import BaseCommand

from delivery.dispatch import run_worker_forever


class Command(BaseCommand):
    help = "Run the asynchronous Tomato dispatch worker (outbox relay, offer expiry, nearest-rider matching)."

    def handle(self, *args, **options) -> None:
        stop_event = threading.Event()

        def _handle_stop(signum, frame):
            self.stdout.write(self.style.WARNING(f"Received signal {signum}; shutting down gracefully..."))
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_stop)
        signal.signal(signal.SIGTERM, _handle_stop)

        self.stdout.write(self.style.SUCCESS("Starting Tomato async dispatch worker..."))
        run_worker_forever(stop_event=stop_event)
