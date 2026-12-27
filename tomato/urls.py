from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from delivery.demo_view import demo_console_view
from delivery.views import HealthView, ReadinessView

urlpatterns = [
    path("health", HealthView.as_view(), name="health"),
    path("ready", ReadinessView.as_view(), name="ready"),
    path("demo", demo_console_view, name="demo-console"),
    path("demo/", demo_console_view, name="demo-console-slash"),
    path("api/schema", SpectacularAPIView.as_view(), name="schema"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema-slash"),
    path("docs", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui-slash"),
    path("api/", include("delivery.urls")),
]
