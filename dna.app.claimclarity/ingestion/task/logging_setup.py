"""JSON logs on stdout, one object per line, for CloudWatch and Splunk. The renderer follows AgentFlow's production
logging (agentflow.logging_setup): structlog over stdlib, `event` renamed to `message`, `level` to an upper-case
`severity`. Every line also says where it was logged (filename, lineno, func_name) and by which process and thread.
boto3/botocore lines go through the same renderer.

    {"message": "slot committed", "severity": "INFO", "logger": "ingestion.task.ingestion_task",
     "filename": "ingestion_task.py", "lineno": 640, "func_name": "exporter_thread", "process_name": "MainProcess",
     "thread_name": "exporter", "timestamp": "2026-11-25T12:00:00.000000Z", "chunk_id": "...", ...}

Pass exc_info=True (or log.exception) to add the full traceback, message included, under "exception". A file the
parser rejects is logged by its reason code, fixed detail, envelope context and error_location (errors.py
rejection_reason) only: its message may hold EDI values.

configure_logging runs once per process: in main and in each spawned parser process.
"""
import logging
import sys
import threading

import structlog
from structlog.types import EventDict, Processor

CALLSITE = structlog.processors.CallsiteParameterAdder([
    structlog.processors.CallsiteParameter.FILENAME,
    structlog.processors.CallsiteParameter.LINENO,
    structlog.processors.CallsiteParameter.FUNC_NAME,
    structlog.processors.CallsiteParameter.PROCESS_NAME,
    structlog.processors.CallsiteParameter.THREAD_NAME,
])
TIMESTAMP = structlog.processors.TimeStamper(fmt="iso", utc=True)


def rename_event_to_message(logger, method_name: str, event_dict: EventDict) -> EventDict:
    """Splunk reads the line's text from "message"; structlog calls it "event"."""
    event_dict["message"] = event_dict.pop("event", "")
    return event_dict


def rename_level_to_severity(logger, method_name: str, event_dict: EventDict) -> EventDict:
    event_dict["severity"] = event_dict.pop("level", method_name).upper()
    return event_dict


def configure_logging(level: int = logging.INFO):
    shared: list[Processor] = [structlog.contextvars.merge_contextvars, structlog.stdlib.add_log_level,
                               structlog.stdlib.add_logger_name, CALLSITE, TIMESTAMP]
    structlog.configure(
        processors=[structlog.stdlib.filter_by_level, *shared, structlog.stdlib.PositionalArgumentsFormatter(),
                    structlog.processors.StackInfoRenderer(), structlog.processors.UnicodeDecoder(),
                    structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,                       # stdlib records: boto3, botocore, urllib3
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.processors.format_exc_info, rename_event_to_message, rename_level_to_severity,
                    structlog.processors.JSONRenderer(default=str)]))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for noisy in ("boto3", "botocore", "s3transfer", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    log = structlog.get_logger(__name__)
    # An exception that ends a thread or the process is logged as JSON too, with its traceback, before it ends it.
    sys.excepthook = lambda kind, error, trace: log.critical("uncaught exception; the process ends",
                                                            exc_info=(kind, error, trace))
    threading.excepthook = lambda hook: log.critical(
        "uncaught exception; the thread ends", dead_thread=hook.thread.name if hook.thread else None,
        exc_info=(hook.exc_type, hook.exc_value, hook.exc_traceback))
