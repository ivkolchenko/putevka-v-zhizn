from datetime import timedelta
from unittest.mock import patch

from django.test import TransactionTestCase
from django.utils import timezone
from prometheus_client.parser import text_string_to_metric_families

from core.models import AiTask, TelegramMessageTask
from core.telegram_tasks import fail_telegram_message


class QueueMetricsTests(TransactionTestCase):
    maxDiff = None

    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)

    def samples(self):
        with patch("core.queue_metrics.timezone.now", return_value=self.now):
            response = self.client.get("/metrics")
        self.assertEqual(response.status_code, 200)
        samples = {"ai": {}, "telegram": {}}
        for family in text_string_to_metric_families(response.content.decode()):
            for sample in family.samples:
                if sample.name.startswith("putevka_queue_"):
                    name = sample.name.removeprefix("putevka_queue_")
                    samples[sample.labels["queue"]][name] = sample.value
        return samples

    def add_task(self, model, age, **fields):
        if model is AiTask:
            origin = {"source_app": "core", "source_model": "Test", "source_object_id": 1}
        else:
            origin = {"bot_kind": "admin", "chat_id": "1"}
        task = model.objects.create(**origin, **fields)
        model.objects.filter(pk=task.pk).update(created_at=self.now - timedelta(seconds=age))
        return task

    def test_empty_queues_have_no_oldest_task(self):
        empty = {"available": 1, "backlog": 0, "expired_leases": 0, "final_failures_15m": 0}
        self.assertEqual(self.samples(), {"ai": empty, "telegram": empty})

    def test_queue_metrics_follow_claim_rules_and_failure_window(self):
        expired = self.now - timedelta(seconds=1)
        future = self.now + timedelta(seconds=1)
        boundary = self.now - timedelta(minutes=15)
        self.add_task(AiTask, 80, status="RETRY")
        self.add_task(AiTask, 180, status="PROCESSING", locked_until=expired, attempts=1)
        self.add_task(AiTask, 260, status="PROCESSING", locked_until=expired, attempts=3)
        self.add_task(AiTask, 350, status="PROCESSING", locked_until=self.now, attempts=1)
        self.add_task(AiTask, 500, status="FAILED", finished_at=boundary)
        self.add_task(AiTask, 500, status="FAILED", finished_at=boundary - timedelta(seconds=1))
        self.add_task(AiTask, 600, status="FAILED", finished_at=future)
        self.add_task(TelegramMessageTask, 240, status="RETRY", locked_until=future)
        self.add_task(TelegramMessageTask, 120, status="RETRY", locked_until=None)
        self.add_task(TelegramMessageTask, 180, status="PROCESSING", locked_until=self.now, attempts=3)
        self.add_task(TelegramMessageTask, 320, status="PROCESSING", locked_until=future)
        self.add_task(TelegramMessageTask, 500, status="FAILED", failed_at=boundary)
        self.add_task(TelegramMessageTask, 500, status="FAILED", failed_at=boundary - timedelta(seconds=1))
        self.assertEqual(
            self.samples(),
            {
                "ai": {"available": 1, "backlog": 2, "oldest_ready_age_seconds": 180,
                       "expired_leases": 2, "final_failures_15m": 1},
                "telegram": {"available": 1, "backlog": 3, "oldest_ready_age_seconds": 180,
                             "expired_leases": 1, "final_failures_15m": 1},
            },
        )

    def test_telegram_records_first_terminal_failure(self):
        task = self.add_task(TelegramMessageTask, 300, status="PROCESSING", attempts=1)
        with patch("core.telegram_tasks.timezone.now", return_value=self.now):
            retry = fail_telegram_message(task.pk, "worker", "retry")
            self.assertIsNone(retry.failed_at)
            failed = fail_telegram_message(task.pk, "worker", "final", retryable=False)
        with patch("core.telegram_tasks.timezone.now", return_value=self.now + timedelta(minutes=1)):
            repeat = fail_telegram_message(task.pk, "worker", "duplicate")
        self.assertEqual(failed.failed_at, self.now)
        self.assertEqual(repeat.failed_at, self.now)
        self.assertEqual(repeat.status, TelegramMessageTask.Status.FAILED)
