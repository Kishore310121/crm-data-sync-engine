"""Application logging."""
from __future__ import annotations

import logging


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s - %(message)s")


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
