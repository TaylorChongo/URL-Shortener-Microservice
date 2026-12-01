import json
import logging
from datetime import datetime, timezone

# Structured JSON logging: one machine-readable line per event, instead of a
# sentence a human has to parse. Log collectors (Grafana, ELK, ...) can then
# answer questions like "every 500 in the last hour" with a filter, not a read.

# the attributes logging itself puts on every record; anything else came from
# an `extra={...}` call and is worth keeping
_RECORD_DEFAULTS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "taskName", "message", "asctime",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # merge the extra attributes the caller passed, e.g. method/path/status
        for key, value in record.__dict__.items():
            if key not in _RECORD_DEFAULTS and not key.startswith("_"):
                payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


def configure_logging() -> None:
    """Route every log line (app, uvicorn, gunicorn, celery) through the JSON formatter."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())

    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

    # uvicorn/gunicorn install their own handlers; clear them so nothing logs twice
    for noisy in ("uvicorn", "uvicorn.error", "uvicorn.access", "gunicorn", "gunicorn.error", "gunicorn.access"):
        logging.getLogger(noisy).handlers.clear()
