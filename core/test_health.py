import asyncio
import logging
from unittest.mock import AsyncMock, patch

from django.conf import settings
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase

from Putevka.utils.telegram_logging_handler import TelegramHandler


class HealthTests(SimpleTestCase):
    def test_liveness_does_not_use_the_database_even_with_a_session_cookie(self):
        self.client.cookies[settings.SESSION_COOKIE_NAME] = "a" * 32

        response = self.client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")

    @patch("core.health_views.connection", vendor="sqlite")
    def test_readiness_returns_503_on_database_error(self, database):
        database.cursor.side_effect = OperationalError("database is down")
        handler = TelegramHandler(token="", chat_id="test")
        logger = logging.getLogger("django.request")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        with patch("core.telegram_tasks.enqueue_admin_message") as enqueue:
            response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"unavailable")
        enqueue.assert_not_called()

    @patch("core.health_views.POSTGRES_PROBE_TIMEOUT", 0.05)
    @patch("core.health_views.psycopg.AsyncConnection.connect")
    @patch("core.health_views.connection", vendor="postgresql")
    def test_readiness_closes_a_stalled_postgresql_connection(self, database, connect):
        async def stall(query):
            await asyncio.Event().wait()

        database.get_connection_params.return_value = {"dbname": "test"}
        probe = AsyncMock()
        probe.__aenter__.return_value = probe
        probe.execute.side_effect = stall
        connect.return_value = probe

        response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"unavailable")
        probe.execute.assert_awaited_once_with("SELECT 1")
        probe.close.assert_awaited_once()


class ReadinessTests(TestCase):
    def test_readiness_returns_200_with_a_working_database(self):
        response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ready")
