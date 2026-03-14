from __future__ import annotations

import argparse
import copy
import logging
import os

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from remora.config import Settings


def _log_config_with_remora_logger(remora_level_name: str) -> dict:
    log_config = copy.deepcopy(LOGGING_CONFIG)
    loggers = log_config.setdefault("loggers", {})
    loggers["remora"] = {
        "handlers": ["default"],
        "level": remora_level_name,
        "propagate": False,
    }
    return log_config


def main() -> None:
    parser = argparse.ArgumentParser(description="run remora local daemon/api")
    parser.add_argument("--host", help="api host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, help="api port (default 4477)")
    parser.add_argument("--interval", type=int, help="capture interval in seconds")
    parser.add_argument("--db-path", help="sqlite db path")
    parser.add_argument("--keep-screenshots", action="store_true", help="persist captured png files")
    parser.add_argument("--capture-debug", action="store_true", help="emit detailed capture/OCR debug logs")
    parser.add_argument("--analysis-debug", action="store_true", help="emit inefficiency inference debug logs")
    parser.add_argument("--log-level", default="info", help="uvicorn log level")
    args = parser.parse_args()

    if args.interval is not None:
        os.environ["REMORA_CAPTURE_INTERVAL_SECONDS"] = str(args.interval)
    if args.db_path:
        os.environ["REMORA_DB_PATH"] = args.db_path
    if args.keep_screenshots:
        os.environ["REMORA_KEEP_SCREENSHOTS"] = "true"
    if args.capture_debug:
        os.environ["REMORA_CAPTURE_DEBUG_LOGGING"] = "true"
    if args.analysis_debug:
        os.environ["REMORA_ANALYSIS_DEBUG_LOGGING"] = "true"

    settings = Settings()
    host = args.host or settings.api_host
    port = args.port or settings.api_port

    level_name = str(args.log_level).upper()
    level = getattr(logging, level_name, logging.INFO)
    remora_level = level

    if settings.capture_debug_logging or settings.analysis_debug_logging:
        remora_level = min(level, logging.INFO)

    remora_level_name = logging.getLevelName(remora_level)
    if not isinstance(remora_level_name, str):
        remora_level_name = "INFO"

    log_config = _log_config_with_remora_logger(remora_level_name)

    uvicorn.run(
        "remora.api:create_app",
        factory=True,
        host=host,
        port=port,
        log_level=args.log_level,
        log_config=log_config,
    )
