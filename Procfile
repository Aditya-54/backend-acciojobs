web: python manage.py migrate --noinput && uvicorn tomato.asgi:application --host 0.0.0.0 --port ${PORT:-8000}
worker: python manage.py run_dispatch_worker
