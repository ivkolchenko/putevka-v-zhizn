from datetime import timedelta

import psycopg
from django.db import DatabaseError, connection
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily

from core.health_views import query_postgresql


# Match the eligibility rules in claim_next_task and claim_next_telegram_message,
# including their different comparisons for an expiring lease.
# Keep recent failures separate so PostgreSQL can use the partial timestamp indexes.
SNAPSHOT_SQL = """
WITH sample AS (
    SELECT %s AS sampled_at, %s AS window_start
),
ai AS (
    SELECT
        created_at,
        status = 'PROCESSING' AND locked_until < sampled_at AS expired,
        attempts < max_attempts AND (
            status IN ('PENDING', 'RETRY') OR (status = 'PROCESSING' AND locked_until < sampled_at)
        ) AS ready
    FROM core_aitask CROSS JOIN sample
    WHERE status IN ('PENDING', 'RETRY', 'PROCESSING')
),
telegram AS (
    SELECT
        created_at,
        status = 'PROCESSING' AND locked_until <= sampled_at AS expired,
        status IN ('PENDING', 'RETRY') AS pending,
        status = 'PENDING'
            OR (status = 'RETRY' AND (locked_until <= sampled_at OR locked_until IS NULL))
            OR (status = 'PROCESSING' AND locked_until <= sampled_at) AS ready
    FROM core_telegrammessagetask CROSS JOIN sample
    WHERE status IN ('PENDING', 'RETRY', 'PROCESSING')
)
SELECT 'ai', COUNT(*) FILTER (WHERE ready), MIN(created_at) FILTER (WHERE ready),
    COUNT(*) FILTER (WHERE expired),
    (SELECT COUNT(*) FROM core_aitask
     WHERE status = 'FAILED'
       AND finished_at BETWEEN (SELECT window_start FROM sample) AND (SELECT sampled_at FROM sample))
FROM ai
UNION ALL
SELECT 'telegram', COUNT(*) FILTER (WHERE pending OR expired), MIN(created_at) FILTER (WHERE ready),
    COUNT(*) FILTER (WHERE expired),
    (SELECT COUNT(*) FROM core_telegrammessagetask
     WHERE status = 'FAILED'
       AND failed_at BETWEEN (SELECT window_start FROM sample) AND (SELECT sampled_at FROM sample))
FROM telegram
"""

QUEUES = ("ai", "telegram")
MEASUREMENTS = (
    ("backlog", "Waiting tasks, including deferred retries and reclaimable leases."),
    ("oldest_ready_age_seconds", "Age in seconds of the oldest claimable task."),
    ("expired_leases", "Processing tasks whose lease has expired."),
    ("final_failures_15m", "Tasks with a final failure in the preceding 15 minutes."),
)


def read_snapshot(now):
    timestamps = (now, now - timedelta(minutes=15))
    if connection.vendor == "postgresql":
        return query_postgresql(SNAPSHOT_SQL, timestamps, fetch=True)
    parameters = tuple(connection.ops.adapt_datetimefield_value(value) for value in timestamps)
    with connection.cursor() as cursor:
        cursor.execute(SNAPSHOT_SQL, parameters)
        return cursor.fetchall()


def age_seconds(now, oldest):
    if oldest is None:
        return None
    if isinstance(oldest, str):
        oldest = parse_datetime(oldest)
        if timezone.is_naive(oldest) and timezone.is_aware(now):
            oldest = timezone.make_aware(oldest, connection.timezone)
    return max(0, (now - oldest).total_seconds())


class QueueCollector:
    def collect(self):
        now = timezone.now()
        available = GaugeMetricFamily(
            "putevka_queue_available", "Whether queue data is available.", labels=["queue"],
        )
        try:
            rows = read_snapshot(now)
        except (DatabaseError, psycopg.Error, TimeoutError):
            for queue in QUEUES:
                available.add_metric([queue], 0)
            yield available
            return

        measurements = [
            GaugeMetricFamily(f"putevka_queue_{name}", description, labels=["queue"])
            for name, description in MEASUREMENTS
        ]
        for queue, backlog, oldest, expired, failures in rows:
            available.add_metric([queue], 1)
            values = (backlog, age_seconds(now, oldest), expired, failures)
            for metric, value in zip(measurements, values):
                if value is not None:
                    metric.add_metric([queue], value)
        yield available
        yield from measurements


REGISTRY = CollectorRegistry()
REGISTRY.register(QueueCollector())


def render_queue_metrics():
    return generate_latest(REGISTRY)
