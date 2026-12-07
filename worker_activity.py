import logging
import os
from pathlib import Path


logger = logging.getLogger(__name__)


def record_success():
    filename = os.getenv("WORKER_ACTIVITY_FILE")
    if filename:
        try:
            Path(filename).touch()
        except OSError:
            logger.warning("Could not update the worker activity marker", exc_info=True)
