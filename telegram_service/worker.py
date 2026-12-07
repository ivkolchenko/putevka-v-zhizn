import logging
import logging.config
import os
import threading
import time

import requests

from telegram_service.client import DjangoTelegramClient
from telegram_service.telegram_runtime import build_bots, to_telebot_markup
from structured_logging import STRUCTURED, event_log, production_config
from worker_activity import record_success


level = os.getenv("LOG_LEVEL", "INFO").upper()
if STRUCTURED:
    logging.config.dictConfig(production_config("telegram-service", level))
else:
    logging.basicConfig(level=level, format="[%(levelname)s] %(asctime)s %(name)s:%(lineno)s %(message)s")
logger = logging.getLogger(__name__)

POLLING_INTERVAL = int(os.getenv("TELEGRAM_WORKER_POLLING_INTERVAL", "5"))
LEASE_SECONDS = int(os.getenv("TELEGRAM_WORKER_LEASE_SECONDS", "120"))


def run_update_polling(client: DjangoTelegramClient, users_bot):
    if users_bot is None:
        event_log(logger, logging.WARNING, "telegram_polling_disabled")
        return

    users_bot.remove_webhook()

    @users_bot.message_handler(func=lambda message: True, content_types=["text", "contact", "video", "document"])
    def handle_message(message):
        update = {
            "update_id": message.telegram_update_id,
            "message": message.json,
        }
        fields = {"task_id": update["update_id"], "task_type": "telegram_update"}
        try:
            client.submit_update(update)
        except Exception:
            event_log(logger, logging.ERROR, "task_finished", exc_info=True, result="report_error", **fields)
        else:
            event_log(logger, logging.INFO, "task_finished", result="success", **fields)

    logger.info("Telegram users bot polling started")
    users_bot.infinity_polling()


def send_message(bots: dict, message: dict) -> None:
    bot_kind = message["bot_kind"]
    bot = bots.get(bot_kind)
    if bot is None:
        raise RuntimeError(f"Telegram bot token is not configured for kind={bot_kind}")

    bot.send_message(
        chat_id=message["chat_id"],
        text=message["text"],
        reply_markup=to_telebot_markup(message.get("reply_markup")),
        parse_mode=message.get("parse_mode") or None,
        disable_web_page_preview=bool(message.get("disable_web_page_preview", True)),
    )


def run_outgoing_worker(client: DjangoTelegramClient, bots: dict):
    event_log(logger, logging.INFO, "worker_started")
    while True:
        try:
            message = client.claim(LEASE_SECONDS)
        except requests.RequestException:
            event_log(logger, logging.WARNING, "task_poll_failed", exc_info=True)
            time.sleep(POLLING_INTERVAL)
            continue

        record_success()
        if not message:
            time.sleep(POLLING_INTERVAL)
            continue

        process_outgoing_task(client, bots, message)


def process_outgoing_task(client, bots, message):
    task_id = message["id"]
    fields = {"task_id": task_id, "task_type": "telegram_outgoing"}
    try:
        send_message(bots, message)
    except Exception as exc:
        task_error = (type(exc), exc, exc.__traceback__)
        try:
            client.fail(task_id, type(exc).__name__ if STRUCTURED else str(exc), retryable=True)
        except Exception:
            event_log(logger, logging.ERROR, "task_finished", exc_info=True, result="report_error", **fields)
        else:
            event_log(logger, logging.ERROR, "task_finished", exc_info=task_error, result="task_error", **fields)
    else:
        try:
            client.complete(task_id)
        except Exception:
            event_log(logger, logging.ERROR, "task_finished", exc_info=True, result="report_error", **fields)
        else:
            event_log(logger, logging.INFO, "task_finished", result="success", **fields)


def main():
    client = DjangoTelegramClient()
    bots = build_bots()

    update_thread = threading.Thread(target=run_update_polling, args=(client, bots.get("users")), daemon=True)
    update_thread.start()
    run_outgoing_worker(client, bots)


if __name__ == "__main__":
    main()
