import logging
import time
from uuid import uuid4

from structured_logging import event_log


logger = logging.getLogger("http_access")


class RequestLoggingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.monotonic()
        request_id = str(uuid4())
        request.request_id = request_id
        response = self.get_response(request)
        response["X-Request-ID"] = request_id
        status = response.status_code
        match = request.resolver_match
        route = match.view_name if match is not None and match.url_name else None
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        event_log(
            logger, level, "http_request", request_id=request_id,
            route=route, status=status, duration_ms=round((time.monotonic() - started) * 1000, 3),
        )
        return response
