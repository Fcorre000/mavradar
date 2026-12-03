"""JSON log lines for Cloud Logging (backend guide, section 7): one object per line on stdout, with
`severity` and `message`, plus whatever the call passed in `extra` (event_id, node_id, crossing_id
and so on), so those fields are searchable in Cloud Logging."""

import json
import logging
import sys

# Every attribute a plain LogRecord has. Anything else on a record came from `extra`.
_STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        if record.stack_info:
            message += "\n" + self.formatStack(record.stack_info)
        line: dict[str, object] = {"severity": record.levelname, "message": message, "logger": record.name}
        line.update((key, value) for key, value in vars(record).items() if key not in _STANDARD)
        return json.dumps(line, default=str)


def configure_logging() -> None:
    """INFO and up from the app's own loggers, as JSON on stdout. Does nothing if the root logger
    already has a handler, as under pytest. Uvicorn's own loggers keep their own handlers."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
