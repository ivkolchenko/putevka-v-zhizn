import io
import json
import logging
from unittest.mock import Mock, patch

from django.http import HttpResponseRedirect
from django.test import Client, SimpleTestCase, override_settings
from django.urls import path

from structured_logging import JsonFormatter


MARKER = "adm68-private-marker"
TASK_ID = "ba0f7139-63bd-4eee-adcb-fb756ad6ed06"


def fail_view(request):
    raise ValueError(MARKER)


urlpatterns = [
    path("redirect/", lambda request: HttpResponseRedirect("/"), name="redirect"),
    path("error/", fail_view, name="explode"),
]


def capture(logger, service):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(service))
    return stream, patch.multiple(
        logger, handlers=[handler], propagate=False, level=logging.DEBUG, disabled=False,
    )


class StructuredLoggingTests(SimpleTestCase):
    @override_settings(
        ROOT_URLCONF=__name__,
        MIDDLEWARE=["Putevka.utils.request_logging.RequestLoggingMiddleware"],
    )
    def test_http_results_and_request_id(self):
        stream, logger_patch = capture(logging.getLogger("http_access"), "web")
        client = Client(raise_request_exception=False)
        with logger_patch:
            for url, status, route in [
                ("/redirect/", 302, "redirect"),
                ("/private/", 404, None),
                ("/error/", 500, "explode"),
            ]:
                response = client.post(url + "?param=" + MARKER, {"body": MARKER}, HTTP_X_REQUEST_ID=MARKER)
                record = json.loads(stream.getvalue().splitlines()[-1])
                self.assertEqual((response.status_code, record["status"], record["route"]), (status, status, route))
                self.assertEqual(record["request_id"], response.headers["X-Request-ID"])
                self.assertNotEqual(record["request_id"], MARKER)
                self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertEqual(len(stream.getvalue().splitlines()), 3)
        self.assertNotIn(MARKER, stream.getvalue())

    def test_worker_results_exclude_payload_and_errors(self):
        from ai_service import worker as ai
        from telegram_service import worker as telegram

        ai_stream, ai_patch = capture(ai.logger, "ai-worker")
        telegram_stream, telegram_patch = capture(telegram.logger, "telegram-service")
        with ai_patch, telegram_patch:
            for execution_fails, report_fails, expected in [
                (False, False, "success"),
                (True, False, "task_error"),
                (False, True, "report_error"),
                (True, True, "report_error"),
            ]:
                with self.subTest(execution_fails=execution_fails, report_fails=report_fails):
                    ai_client, telegram_client = Mock(), Mock()
                    ai_client.claim.return_value = {"id": TASK_ID, "type": "interview_transcription"}
                    task_error = ValueError(MARKER) if execution_fails else None
                    if report_fails:
                        for client in (ai_client, telegram_client):
                            report = client.fail if execution_fails else client.complete
                            report.side_effect = ValueError(MARKER)
                    with (
                        patch.object(ai, "execute_task", side_effect=task_error, return_value={}),
                        patch.object(telegram, "send_message", side_effect=task_error),
                    ):
                        self.assertTrue(ai.run_once(ai_client))
                        telegram.process_outgoing_task(
                            telegram_client, {}, {"id": TASK_ID, "chat_id": MARKER, "text": MARKER},
                        )
                    for stream in (ai_stream, telegram_stream):
                        record = json.loads(stream.getvalue().splitlines()[-1])
                        self.assertEqual((record["event"], record["result"], record["task_id"]), (
                            "task_finished", expected, TASK_ID,
                        ))
                        self.assertNotIn(MARKER, stream.getvalue())

    def test_telegram_submission_uses_update_id(self):
        from telegram_service import worker
        from telegram_service.telegram_runtime import UsersBot
        from telebot import TeleBot

        message = Mock(json={"message_id": 987, "text": MARKER})
        updates = [Mock(update_id=123, message=message)]
        with patch.object(TeleBot, "process_new_updates"):
            UsersBot.__new__(UsersBot).process_new_updates(updates)

        bot, client = Mock(), Mock()
        bot.message_handler.return_value = lambda callback: callback(message)
        stream, logger_patch = capture(worker.logger, "telegram-service")
        with logger_patch:
            worker.run_update_polling(client, bot)

        self.assertEqual(client.submit_update.call_args.args[0]["update_id"], 123)
        record = json.loads(stream.getvalue().splitlines()[0])
        self.assertEqual((record["task_type"], record["task_id"]), ("telegram_update", 123))
        self.assertNotIn(MARKER, stream.getvalue())
