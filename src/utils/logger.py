"""Console + file logging. Rich if available, plain stderr otherwise."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

try:
    from rich.logging import RichHandler
    _HAS_RICH = True
except ImportError:
    _HAS_RICH = False

_LOGS_DIR = Path("logs")


def setup_logger(name: str, level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    if _HAS_RICH:
        h = RichHandler(show_time=True, show_path=False, markup=False)
        h.setFormatter(logging.Formatter("%(message)s"))
    else:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s — %(message)s",
            datefmt="%H:%M:%S",
        ))
    logger.addHandler(h)

    try:
        _LOGS_DIR.mkdir(exist_ok=True)
        fh = logging.FileHandler(_LOGS_DIR / "cryptopoly.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
        ))
        logger.addHandler(fh)
    except OSError:
        pass

    return logger
