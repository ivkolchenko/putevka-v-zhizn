import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx
import requests
from django.test import SimpleTestCase

from ai_service import worker as ai
from telegram_service import worker as telegram
from worker_activity import record_success


class WorkerActivityTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.marker = Path(directory.name) / "last-success"
        environment = patch.dict(os.environ, {"WORKER_ACTIVITY_FILE": str(self.marker)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_ai_empty_poll_and_failed_poll(self):
        client = Mock()
        client.claim.return_value = None
        self.assertFalse(ai.run_once(client))
        self.assertTrue(self.marker.exists())
        os.utime(self.marker, (1, 1))
        client.claim.side_effect = httpx.ConnectError("offline")
        with patch.object(ai.time, "sleep"), self.assertLogs(ai.logger, "WARNING"):
            self.assertFalse(ai.run_once(client))
        self.assertEqual(self.marker.stat().st_mtime, 1)

    def test_ai_only_successful_heartbeat_refreshes_marker(self):
        client = Mock()
        client.claim.return_value = {"id": "test", "type": "test"}
        heartbeat_status = httpx.Response(409, request=httpx.Request("POST", "https://example.invalid"))
        client.heartbeat.side_effect = [httpx.HTTPStatusError("rejected", request=heartbeat_status.request,
                                                            response=heartbeat_status), None]
        marker_at_calls = []

        def observe_heartbeat():
            marker_at_calls.append(self.marker.stat().st_mtime)
            if len(marker_at_calls) == 1:
                os.utime(self.marker, (1, 1))

        def wait(_):
            if client.heartbeat.call_count == 2:
                return True
            observe_heartbeat()
            return False

        with (
            patch.object(ai.threading, "Event") as event_type,
            patch.object(ai.threading, "Thread") as thread_type,
            patch.object(ai, "execute_task", return_value={}),
            self.assertLogs(ai.logger, "ERROR"),
        ):
            event_type.return_value.wait.side_effect = wait
            thread_type.side_effect = lambda *, target, daemon: Mock(start=target)
            self.assertTrue(ai.run_once(client))
        self.assertGreater(marker_at_calls[0], 1)
        self.assertEqual(marker_at_calls[1], 1)
        self.assertGreater(self.marker.stat().st_mtime, 1)
        client.complete.assert_called_once_with("test", {})

    def test_telegram_claim_marks_empty_and_nonempty_responses(self):
        for message in (None, {"id": "test", "bot_kind": "users", "chat_id": "1"}):
            with self.subTest(has_message=bool(message)):
                self.marker.unlink(missing_ok=True)
                client = Mock()
                client.claim.side_effect = [message, StopIteration]
                with patch.object(telegram.time, "sleep"), patch.object(telegram, "send_message") as send:
                    with self.assertRaises(StopIteration):
                        telegram.run_outgoing_worker(client, {})
                self.assertTrue(self.marker.exists())
                self.assertEqual(send.call_count, int(bool(message)))
                self.assertEqual(client.complete.call_count, int(bool(message)))
                client.fail.assert_not_called()

    def test_telegram_failed_poll_does_not_create_marker(self):
        client = Mock()
        client.claim.side_effect = [requests.ConnectionError("offline"), StopIteration]
        with patch.object(telegram.time, "sleep"), self.assertLogs(telegram.logger, "WARNING"):
            with self.assertRaises(StopIteration):
                telegram.run_outgoing_worker(client, {})
        self.assertFalse(self.marker.exists())

    def test_marker_error_is_logged_without_raising(self):
        with patch.object(Path, "touch", side_effect=OSError("unwritable")), self.assertLogs(
            "worker_activity", "WARNING",
        ):
            record_success()
