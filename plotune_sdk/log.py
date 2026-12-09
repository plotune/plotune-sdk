"""Logging for extensions.

Desk reads an extension's stdout and stderr and keeps the last 1 MiB, so log
lines go to stderr.  stdout is reserved for the one start line of method A.
"""

from __future__ import annotations

import logging
import os

_LEVEL = os.environ.get("PLOTUNE_SDK_LOG", "INFO").upper()


def get_logger(name: str = "plotune_sdk") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(_LEVEL)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger
