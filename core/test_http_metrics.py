from unittest.mock import Mock, patch

from django.http import HttpResponse
from django.test import SimpleTestCase, override_settings
from django.urls import path
from prometheus_client.parser import text_string_to_metric_families

from Putevka.http_metrics import metrics


def fail(request):
    raise RuntimeError("test view failed")


urlpatterns = [
    path("metrics", metrics),
    path("healthz", lambda request: HttpResponse("ok")),
    path("readyz", lambda request: HttpResponse("ready")),
    path("test/<int:status>/", lambda request, status: HttpResponse(status=status)),
    path("error/", fail),
]


@override_settings(
    ROOT_URLCONF=__name__,
    MIDDLEWARE=["Putevka.http_metrics.HttpMetricsMiddleware"],
)
class HttpMetricsTests(SimpleTestCase):
    def setUp(self):
        snapshot = patch("core.queue_metrics.read_snapshot", side_effect=TimeoutError)
        snapshot.start()
        self.addCleanup(snapshot.stop)

    @patch("django.core.handlers.exception.log_response")
    @patch("django.core.handlers.base.log_response")
    def test_request_statuses_and_operational_paths(self, _base_log, _exception_log):
        self.client.raise_request_exception = False
        observations = {status: Mock() for status in ("2xx", "3xx", "4xx", "5xx", "other")}
        with patch("Putevka.http_metrics.OBSERVATIONS", observations):
            for url, status in (
                ("/test/200/?id=private", 200), ("/test/302/", 302),
                ("/missing/", 404), ("/error/", 500),
                ("/healthz", 200), ("/readyz", 200), ("/metrics", 200),
                ("/healthz/", 404), ("/readyz/", 404), ("/metrics/", 404),
            ):
                self.assertEqual(self.client.get(url).status_code, status)

        for status in ("2xx", "3xx", "4xx", "5xx"):
            observations[status].observe.assert_called_once()
            self.assertGreaterEqual(observations[status].observe.call_args.args[0], 0)
        observations["other"].observe.assert_not_called()

    def test_http_metrics_survive_queue_database_timeout(self):
        response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response.headers["Content-Type"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        families = list(text_string_to_metric_families(response.content.decode()))
        self.assertEqual(families[0].name, "putevka_django_http_request_duration_seconds")
        labels = {sample.labels["status_class"] for sample in families[0].samples}
        self.assertEqual(labels, {"1xx", "2xx", "3xx", "4xx", "5xx", "other"})
        alert_bucket_labels = {
            sample.labels["status_class"] for sample in families[0].samples
            if sample.labels.get("le") == "2.0"
        }
        self.assertEqual(alert_bucket_labels, labels)
        queue_families = [family for family in families if family.name.startswith("putevka_queue_")]
        self.assertEqual([family.name for family in queue_families], ["putevka_queue_available"])
        self.assertEqual(
            {sample.labels["queue"]: sample.value for sample in queue_families[0].samples},
            {"ai": 0, "telegram": 0},
        )

    def test_count_is_visible_in_next_scrape(self):
        def count():
            content = self.client.get("/metrics").content.decode()
            return next(sample.value for family in text_string_to_metric_families(content)
                        for sample in family.samples
                        if sample.name.endswith("_count") and sample.labels["status_class"] == "2xx")

        previous = count()
        self.assertEqual(self.client.get("/test/200/").status_code, 200)
        self.assertEqual(count(), previous + 1)
