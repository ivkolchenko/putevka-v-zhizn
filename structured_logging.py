import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from uuid import UUID


EVENTS = {
    "http_request", "task_finished", "task_poll_failed", "task_heartbeat_failed",
    "process_failed", "thread_failed", "database_waiting", "database_ready",
    "database_check_failed", "worker_started", "telegram_polling_disabled",
}
TASK_TYPES = {
    "motivation_letter_review", "interview_transcription",
    "scholar_video_transcription", "interview_result_fill",
    "telegram_outgoing", "telegram_update",
}
RESULTS = {"success", "task_error", "report_error"}
STRUCTURED = os.getenv("PUTEVKA_STRUCTURED_LOGS") == "1"
LOG_STDOUT = sys.stdout
LOG_STDERR = sys.stderr


def technical_id(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            pass
    return None


class JsonFormatter(logging.Formatter):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        event = getattr(record, "event", None)
        registered = isinstance(event, str) and event in EVENTS
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "event": event if registered else "application_log",
        }
        if event == "http_request":
            data.update(
                request_id=record.request_id,
                route=record.route,
                status=record.status,
                duration_ms=record.duration_ms,
            )
        if event == "task_finished":
            data.update(
                task_id=technical_id(record.task_id),
                task_type=record.task_type if record.task_type in TASK_TYPES else "unknown",
                result=record.result if record.result in RESULTS else "unknown",
            )
        if record.exc_info and record.exc_info[0]:
            data["error_type"] = record.exc_info[0].__name__
        if not registered and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9.]*", record.name):
            data["logger"] = record.name
        return json.dumps(data, ensure_ascii=True, separators=(",", ":"))


def event_log(logger, level, event, *, exc_info=None, **fields):
    logger.log(level, event, exc_info=exc_info, extra={"event": event, **fields})


def below_error(record):
    return record.levelno < logging.ERROR


def production_config(service, level):
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter, "service": service}},
        "filters": {"below_error": {"()": lambda: below_error}},
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler", "stream": LOG_STDOUT,
                "formatter": "json", "filters": ["below_error"],
            },
            "stderr": {
                "class": "logging.StreamHandler", "stream": LOG_STDERR,
                "formatter": "json", "level": "ERROR",
            },
            "discard": {"class": "logging.NullHandler"},
        },
        "root": {"handlers": ["stdout", "stderr"], "level": level},
        "loggers": {
            "production_entry": {"level": "ERROR"},
            "django": {"handlers": [], "level": os.getenv("DJANGO_LOG_LEVEL", level).upper()},
            "django.server": {"handlers": ["discard"], "propagate": False},
            "django.request": {"level": "ERROR"},
            "httpx": {"level": os.getenv("AI_HTTP_LOG_LEVEL", "WARNING").upper()},
            "openai": {"level": os.getenv("OPENAI_LOG_LEVEL", "WARNING").upper()},
        },
    }
