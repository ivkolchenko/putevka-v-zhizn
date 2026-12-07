import os
from time import perf_counter

from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Histogram, generate_latest
from prometheus_client.multiprocess import MultiProcessCollector

from core.queue_metrics import render_queue_metrics


REGISTRY = CollectorRegistry()
STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx", "other")
OPERATIONAL_PATHS = {"/healthz", "/readyz", "/metrics"}
REQUEST_DURATION = Histogram(
    "putevka_django_http_request_duration_seconds",
    "Time in seconds until Django returns the HTTP response.",
    ("status_class",),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 2.5, 5, 10, 30, 60),
    registry=REGISTRY,
)
OBSERVATIONS = {status: REQUEST_DURATION.labels(status) for status in STATUS_CLASSES}


class HttpMetricsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.rstrip("/") in OPERATIONAL_PATHS:
            return self.get_response(request)

        started = perf_counter()
        response = self.get_response(request)
        status = f"{response.status_code // 100}xx"
        OBSERVATIONS.get(status, OBSERVATIONS["other"]).observe(perf_counter() - started)
        return response


@require_GET
@never_cache
def metrics(request):
    registry = REGISTRY
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        MultiProcessCollector(registry)
    response = HttpResponse(generate_latest(registry) + render_queue_metrics(), content_type=CONTENT_TYPE_LATEST)
    if generation := os.environ.get("DJANGO_HTTP_METRICS_GENERATION"):
        response["X-Putevka-Metrics-Generation"] = generation
    return response
