import os

from structured_logging import production_config


logconfig_dict = production_config("web", os.getenv("LOG_LEVEL", "INFO").upper())
logconfig_dict["loggers"]["gunicorn.error"] = {"handlers": [], "propagate": True}
